// Package archplantrace records call trees while a Go module's tests run.
//
// archplan-go trace adds this package to the module under test through a
// go test -overlay, and inserts calls to Enter, Exit, Test and Example into
// the module's functions. Nothing here runs unless ARCHPLAN_TRACE_DIR is set.
//
// Each test writes one file to ARCHPLAN_TRACE_DIR: a seqtrace steps.json
// array with one scenario. A call is recorded when it goes from one package
// to another; calls within a package only deepen the stack. Argument values
// are never recorded, only parameter names from the source.
//
// The file must import only the standard library: it is compiled into the
// module under test.
package archplantrace

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
)

// Limits per test and for the whole process. The export caps again when it
// reads the files.
const (
	maxCalls      = 20000  // recorded calls per test; later calls are dropped
	maxSteps      = 100000 // traced calls per test, recorded or not; then the test is no longer traced
	maxDepth      = 12     // nesting of recorded calls
	maxMessages   = 400    // calls written per test, after folding loops
	maxFileBytes  = 8 << 20
	maxGoroutines = 100000 // goroutines with state at one time
	maxNameBytes  = 120
)

// TestActor is the participant that stands for the test code itself.
const TestActor = "test"

var (
	dir     = os.Getenv("ARCHPLAN_TRACE_DIR")
	enabled = dir != ""

	mu      sync.Mutex
	gs      = map[uint64]*gstate{} // per goroutine; guarded by mu
	parents = map[uint64]uint64{}  // goroutine -> creator, from stack dumps; guarded by mu
	via     = map[uint64]string{}  // goroutine -> "http" when net/http created it; guarded by mu
	active  = map[*testRec]bool{}  // tests that run now; guarded by mu
	// dumped is the highest goroutine id in the last full stack dump; a
	// creator at or below it that is not in parents has no known creator.
	dumped  uint64 // guarded by mu
	dropped atomic.Int64
	// open counts the tests that are still traced. While it is 0, Enter
	// returns at once: reading the goroutine id walks the whole stack.
	open atomic.Int64
	// started counts the tests that have started, so a goroutine knows
	// when to look up its owner again.
	started atomic.Int64
)

// Node is one recorded call.
type Node struct {
	From     string   `json:"from,omitempty"`
	To       string   `json:"to,omitempty"`
	Fn       string   `json:"fn,omitempty"`
	Via      string   `json:"via,omitempty"`
	Args     []string `json:"args,omitempty"`
	Repeat   int      `json:"repeat,omitempty"`
	Children []*Node  `json:"children,omitempty"`

	key string // pkg + "." + fn, to find the frame a goroutine was started from
}

type frame struct {
	pkg  string
	node *Node // nil when the call was not recorded
}

type gstate struct {
	mu      sync.Mutex // guards stack and last, which a goroutine it starts reads
	id      uint64
	pinned  bool  // runs a test or example: keep the state while the stack is empty
	started int64 // the started count when the owner was looked up
	test    *testRec
	base    string // the caller's package when the stack is empty
	attach  *Node  // where the goroutine's first calls go
	via     string
	stack   []frame
	last    map[string]*Node // recent node per function key, for goroutines it starts
}

type testRec struct {
	name    string
	handler string
	root    *Node
	calls   int
	trunc   bool
	steps   int
	stopped bool // no longer traced: over maxSteps, or finished
	failed  func() bool
	mu      sync.Mutex
}

// Token is returned by Enter and passed to Exit.
type Token struct {
	g     *gstate
	depth int
	rec   *testRec // for Unexample
}

// Enter records the start of a call of fn in pkg (an import path). params
// are the parameter names, for the label. Use it as
// defer Exit(Enter(pkg, fn, params...)).
func Enter(pkg, fn string, params ...string) Token {
	if !enabled || open.Load() == 0 {
		return Token{}
	}
	g := current()
	if g == nil {
		return Token{}
	}
	if !g.pinned && g.started != started.Load() {
		// A goroutine that outlives a test, such as a pooled worker, belongs
		// to whichever test runs now: look its owner up again when a test
		// has started since the last lookup and its own test is over.
		g.mu.Lock()
		stale := g.test == nil || g.test.done()
		g.started = started.Load()
		busy, at := len(g.stack) > 0, g.pkgAt()
		g.mu.Unlock()
		if stale {
			mu.Lock()
			delete(gs, g.id)
			mu.Unlock()
			if g = current(); g == nil {
				return Token{}
			}
			if busy && g.test != nil {
				g.mu.Lock()
				g.base = at // the call comes from the frame the goroutine is in
				g.mu.Unlock()
			}
		}
	}
	if t := g.test; t != nil {
		t.mu.Lock()
		t.steps++
		if t.steps > maxSteps {
			t.trunc = true
			t.stop()
		}
		stopped := t.stopped
		t.mu.Unlock()
		if stopped {
			return Token{}
		}
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	caller := g.base
	var parent *Node
	for i := len(g.stack) - 1; i >= 0; i-- {
		if i == len(g.stack)-1 {
			caller = g.stack[i].pkg
		}
		if g.stack[i].node != nil {
			parent = g.stack[i].node
			break
		}
	}
	if parent == nil {
		parent = g.attach
	}
	f := frame{pkg: pkg}
	if t := g.test; t != nil && pkg != caller && parent != nil && depthOf(g) < maxDepth {
		n := &Node{From: caller, To: pkg, Fn: fn, key: pkg + "." + fn}
		for _, p := range params {
			n.Args = append(n.Args, p+"=")
		}
		if parent == g.attach && g.via != "" {
			n.Via = g.via // the goroutine's first recorded call
		}
		t.mu.Lock()
		if t.calls < maxCalls {
			t.calls++
			parent.Children = append(parent.Children, n)
			f.node = n
		} else {
			t.trunc = true
		}
		t.mu.Unlock()
		if f.node != nil {
			if g.last == nil {
				g.last = map[string]*Node{}
			}
			g.last[n.key] = n
		}
	}
	g.stack = append(g.stack, f)
	return Token{g: g, depth: len(g.stack)}
}

// Exit ends the call that Enter started.
func Exit(t Token) {
	if t.g == nil {
		return
	}
	g := t.g
	g.mu.Lock()
	if len(g.stack) >= t.depth {
		g.stack = g.stack[:t.depth-1]
	}
	empty := len(g.stack) == 0 && !g.pinned
	g.mu.Unlock()
	if empty {
		mu.Lock()
		delete(gs, g.id)
		mu.Unlock()
	}
}

func depthOf(g *gstate) int {
	n := 0
	for _, f := range g.stack {
		if f.node != nil {
			n++
		}
	}
	return n
}

// TB is the part of testing.TB that Test needs. *testing.T, *testing.B and
// *testing.F have these methods.
type TB interface {
	Name() string
	Failed() bool
	Cleanup(func())
}

// Test marks the calling goroutine as running t, in package pkg. The test's
// file is written when t's cleanups run. A second Test on the same goroutine
// for the same name does nothing. Use it as defer Untest(Test(pkg, t)).
func Test(pkg string, t TB) Token {
	if !enabled {
		return Token{}
	}
	g := current()
	if g == nil || (g.test != nil && g.test.handler == t.Name()) {
		return Token{}
	}
	rec := start(pkg, t.Name(), t.Failed)
	g.mu.Lock()
	saved := &gstate{id: g.id, pinned: g.pinned, test: g.test, base: g.base, attach: g.attach, via: g.via, stack: g.stack, last: g.last}
	g.test, g.base, g.attach, g.via, g.stack, g.pinned = rec, TestActor, rec.root, "", nil, true
	g.mu.Unlock()
	t.Cleanup(func() { finish(rec) })
	return Token{g: saved, depth: -1}
}

// Untest restores the goroutine's state from before Test.
func Untest(t Token) {
	if t.g == nil || t.depth != -1 {
		return
	}
	mu.Lock()
	g := gs[t.g.id]
	mu.Unlock()
	if g == nil {
		return
	}
	g.mu.Lock()
	g.test, g.base, g.attach, g.via, g.stack, g.last, g.pinned = t.g.test, t.g.base, t.g.attach, t.g.via, t.g.stack, t.g.last, t.g.pinned
	idle := len(g.stack) == 0 && !g.pinned
	g.mu.Unlock()
	if idle { // the test's goroutine ends now
		mu.Lock()
		delete(gs, g.id)
		mu.Unlock()
	}
}

// Example marks the calling goroutine as running example name in pkg until
// the returned token is passed to Unexample.
func Example(pkg, name string) Token {
	if !enabled {
		return Token{}
	}
	g := current()
	if g == nil {
		return Token{}
	}
	rec := start(pkg, name, func() bool { return false })
	g.mu.Lock()
	saved := &gstate{id: g.id, pinned: g.pinned, test: g.test, base: g.base, attach: g.attach, via: g.via, stack: g.stack, last: g.last}
	g.test, g.base, g.attach, g.via, g.stack, g.pinned = rec, TestActor, rec.root, "", nil, true
	g.mu.Unlock()
	return Token{g: saved, depth: -1, rec: rec}
}

// Unexample writes the example's file and restores the goroutine.
func Unexample(t Token) {
	if t.g == nil || t.rec == nil {
		return
	}
	finish(t.rec)
	Untest(t)
}

func start(pkg, name string, failed func() bool) *testRec {
	rec := &testRec{name: pkg + ": " + name, handler: name, failed: failed}
	rec.root = &Node{From: TestActor, To: TestActor, Fn: name}
	mu.Lock()
	active[rec] = true
	open.Add(1)
	started.Add(1)
	mu.Unlock()
	return rec
}

// current returns the calling goroutine's state, creating it on first use.
func current() *gstate {
	id := goid()
	if id == 0 {
		return nil
	}
	mu.Lock()
	g := gs[id]
	mu.Unlock()
	if g != nil {
		return g
	}
	g = &gstate{id: id, base: "?", started: started.Load()}
	owner, attach, how, base := ownerOf(id)
	if owner != nil {
		g.test, g.attach, g.via, g.base = owner.test, attach, how, base
	}
	mu.Lock()
	if len(gs) < maxGoroutines {
		gs[id] = g
	} else {
		dropped.Add(1)
	}
	mu.Unlock()
	return g
}

// pkgAt is the package of the innermost open call, or the base.
func (g *gstate) pkgAt() string { // caller holds g.mu
	if len(g.stack) > 0 {
		return g.stack[len(g.stack)-1].pkg
	}
	return g.base
}

// ownerOf finds the goroutine with state that (transitively) created id,
// the node to attach id's calls to, and how the call got there: "go", or
// "http" when net/http's server started a goroutine on the way.
func ownerOf(id uint64) (*gstate, *Node, string, string) {
	creator, fn := createdBy(id)
	how := "go"
	for hops := 0; creator != 0 && hops < 64; hops++ {
		mu.Lock()
		g := gs[creator]
		if h := via[creator]; h != "" {
			how = h
		}
		mu.Unlock()
		if strings.HasPrefix(fn, "net/http.(*Server).Serve") || strings.HasPrefix(fn, "net/http.(*conn)") {
			how = "http"
		}
		if g != nil {
			g.mu.Lock()
			if g.test != nil {
				at, base := g.attach, g.pkgAt()
				if n := g.last[keyOf(fn)]; n != nil {
					at, base = n, n.To
				} else if p := g.topNode(); p != nil {
					at = p
				}
				t := g.test
				g.mu.Unlock()
				return &gstate{test: t}, at, how, base
			}
			g.mu.Unlock()
		}
		mu.Lock()
		next, ok := parents[creator]
		mu.Unlock()
		if !ok {
			mu.Lock()
			stale := creator > dumped
			mu.Unlock()
			if !stale {
				break
			}
			dumpAll()
			mu.Lock()
			next, ok = parents[creator]
			mu.Unlock()
			if !ok {
				break
			}
		}
		creator = next
		fn = ""
	}
	// No owner found: with exactly one test running, it is that test's.
	mu.Lock()
	defer mu.Unlock()
	if len(active) == 1 {
		for r := range active {
			return &gstate{test: r}, r.root, how, TestActor
		}
	}
	return nil, nil, "", ""
}

func (g *gstate) topNode() *Node { // caller holds g.mu
	for i := len(g.stack) - 1; i >= 0; i-- {
		if g.stack[i].node != nil {
			return g.stack[i].node
		}
	}
	return nil
}

// keyOf turns a "created by" function such as
// "example.com/m/a.(*T).Run.func1" into the key Enter uses: "example.com/m/a.T.Run".
func keyOf(fn string) string {
	slash := strings.LastIndex(fn, "/")
	dot := strings.Index(fn[slash+1:], ".")
	if dot < 0 {
		return ""
	}
	pkg, rest := fn[:slash+1+dot], fn[slash+1+dot+1:]
	rest = strings.NewReplacer("(*", "", ")", "").Replace(stripBrackets(rest))
	parts := strings.Split(rest, ".")
	keep := parts[:0]
	for _, p := range parts {
		if strings.HasPrefix(p, "func") || strings.HasPrefix(p, "gowrap") {
			break
		}
		keep = append(keep, p)
	}
	return pkg + "." + strings.Join(keep, ".")
}

// stripBrackets removes type arguments such as [...] from a function name.
func stripBrackets(s string) string {
	var b strings.Builder
	depth := 0
	for _, r := range s {
		switch {
		case r == '[':
			depth++
		case r == ']' && depth > 0:
			depth--
		case depth == 0:
			b.WriteRune(r)
		}
	}
	return b.String()
}

// goid reads the calling goroutine's id from the first stack line.
func goid() uint64 {
	var buf [64]byte
	b := buf[:runtime.Stack(buf[:], false)]
	b = bytes.TrimPrefix(b, []byte("goroutine "))
	i := bytes.IndexByte(b, ' ')
	if i < 0 {
		return 0
	}
	id, _ := strconv.ParseUint(string(b[:i]), 10, 64)
	return id
}

// createdBy reads the "created by F in goroutine N" line of the calling
// goroutine's stack (id).
func createdBy(id uint64) (uint64, string) {
	buf := make([]byte, 8<<10)
	for {
		n := runtime.Stack(buf, false)
		if n < len(buf) {
			buf = buf[:n]
			break
		}
		if len(buf) >= 4<<20 {
			break
		}
		buf = make([]byte, 2*len(buf))
	}
	return parseCreatedBy(buf)
}

func parseCreatedBy(stack []byte) (uint64, string) {
	i := bytes.LastIndex(stack, []byte("\ncreated by "))
	if i < 0 {
		return 0, ""
	}
	line := stack[i+len("\ncreated by "):]
	if j := bytes.IndexByte(line, '\n'); j >= 0 {
		line = line[:j]
	}
	fn, rest, ok := bytes.Cut(line, []byte(" in goroutine "))
	if !ok {
		return 0, string(fn)
	}
	id, err := strconv.ParseUint(string(bytes.TrimSpace(rest)), 10, 64)
	if err != nil {
		return 0, string(fn)
	}
	return id, string(fn)
}

// dumpAll reads every goroutine's creator from one full stack dump.
func dumpAll() {
	buf := make([]byte, 1<<20)
	for {
		n := runtime.Stack(buf, true)
		if n < len(buf) {
			buf = buf[:n]
			break
		}
		if len(buf) >= 64<<20 {
			break
		}
		buf = make([]byte, 2*len(buf))
	}
	ps := map[uint64]uint64{}
	vs := map[uint64]string{}
	var top uint64
	for _, block := range bytes.Split(buf, []byte("\n\n")) {
		if !bytes.HasPrefix(block, []byte("goroutine ")) {
			continue
		}
		rest := block[len("goroutine "):]
		sp := bytes.IndexByte(rest, ' ')
		if sp < 0 {
			continue
		}
		id, err := strconv.ParseUint(string(rest[:sp]), 10, 64)
		if err != nil {
			continue
		}
		if id > top { // no max: the runtime compiles under the module's go version
			top = id
		}
		if p, fn := parseCreatedBy(block); p != 0 {
			ps[id] = p
			if strings.HasPrefix(fn, "net/http.") {
				vs[id] = "http"
			}
		}
	}
	mu.Lock()
	if top > dumped {
		dumped = top
	}
	if len(parents)+len(ps) > maxGoroutines {
		parents, via = map[uint64]uint64{}, map[uint64]string{}
	}
	for k, v := range ps {
		parents[k] = v
	}
	for k, v := range vs {
		via[k] = v
	}
	mu.Unlock()
}

// done reports whether t is over or no longer traced.
func (t *testRec) done() bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.stopped
}

// stop ends tracing of t; the caller holds t.mu.
func (t *testRec) stop() {
	if !t.stopped {
		t.stopped = true
		open.Add(-1)
	}
}

// finish writes rec's file once its test is done.
func finish(rec *testRec) {
	mu.Lock()
	if !active[rec] {
		mu.Unlock()
		return
	}
	delete(active, rec)
	mu.Unlock()
	rec.mu.Lock()
	defer rec.mu.Unlock()
	rec.stop()
	if !crosses(rec.root) {
		return
	}
	root := fold(rec.root)
	title := rec.name
	if rec.failed() {
		title += " (failed)"
	}
	if n := count(root) - 1; n > maxMessages || rec.trunc {
		cut(root, maxMessages)
		title += " (truncated)"
	}
	participants := []string{}
	seen := map[string]bool{}
	walk(root, func(n *Node) {
		for _, p := range []string{n.From, n.To} {
			if p != "" && !seen[p] {
				seen[p] = true
				participants = append(participants, p)
			}
		}
	})
	sc := []any{map[string]any{
		"name": title, "handler": rec.handler,
		"diagram": map[string]any{"participants": participants, "root": root},
	}}
	data, err := json.Marshal(sc)
	if err != nil || len(data) > maxFileBytes {
		return
	}
	write(rec.name, data)
}

// crosses reports whether a call under n goes from one package to another,
// not counting the test's own calls into the package.
func crosses(n *Node) bool {
	for _, c := range n.Children {
		if c.From != TestActor && c.From != c.To {
			return true
		}
		if crosses(c) {
			return true
		}
	}
	return false
}

// fold replaces runs of identical sibling subtrees with one loop step.
func fold(n *Node) *Node {
	out := &Node{From: n.From, To: n.To, Fn: n.Fn, Via: n.Via, Args: n.Args, Repeat: n.Repeat}
	var prev string
	for _, c := range n.Children {
		fc := fold(c)
		sig := signature(fc)
		if k := len(out.Children); k > 0 && sig == prev {
			last := out.Children[k-1]
			if last.Repeat == 0 {
				out.Children[k-1] = &Node{Repeat: 2, Children: []*Node{last}}
			} else {
				last.Repeat++
			}
			continue
		}
		out.Children = append(out.Children, fc)
		prev = sig
	}
	return out
}

func signature(n *Node) string {
	var b strings.Builder
	var rec func(*Node)
	rec = func(n *Node) {
		b.WriteString(n.From + ">" + n.To + ":" + n.Fn + "(" + strings.Join(n.Args, ",") + ")" + n.Via + "[")
		for _, c := range n.Children {
			rec(c)
		}
		b.WriteString("]")
	}
	rec(n)
	return b.String()
}

func count(n *Node) int {
	k := 1
	for _, c := range n.Children {
		k += count(c)
	}
	return k
}

// cut keeps the first max calls in depth-first order.
func cut(root *Node, max int) {
	left := max
	var rec func(*Node)
	rec = func(n *Node) {
		kept := n.Children[:0]
		for _, c := range n.Children {
			if left <= 0 {
				break
			}
			if c.Repeat == 0 {
				left--
			}
			kept = append(kept, c)
			rec(c)
		}
		n.Children = kept
	}
	rec(root)
}

func walk(n *Node, f func(*Node)) {
	if n.Repeat == 0 {
		f(n)
	}
	for _, c := range n.Children {
		walk(c, f)
	}
}

// write stores data as <dir>/<slug>-<hash>.json through a temporary file.
func write(name string, data []byte) {
	sum := sha256.Sum256([]byte(name))
	file := slug(name) + "-" + hex.EncodeToString(sum[:4]) + ".json"
	tmp, err := os.CreateTemp(dir, ".tmp-*")
	if err != nil {
		return
	}
	w := bufio.NewWriter(tmp)
	_, err = w.Write(data)
	if err == nil {
		err = w.Flush()
	}
	if cerr := tmp.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		os.Remove(tmp.Name())
		return
	}
	if err := os.Rename(tmp.Name(), filepath.Join(dir, file)); err != nil {
		os.Remove(tmp.Name())
	}
}

// slug keeps a-z, 0-9 and dashes, at most maxNameBytes bytes.
func slug(s string) string {
	var b strings.Builder
	dash := false
	for _, r := range strings.ToLower(s) {
		if (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') {
			b.WriteRune(r)
			dash = false
		} else if !dash && b.Len() > 0 {
			b.WriteByte('-')
			dash = true
		}
		if b.Len() >= maxNameBytes {
			break
		}
	}
	out := strings.TrimRight(b.String(), "-")
	if out == "" {
		out = "test"
	}
	return out
}
