package main

import (
	"bytes"
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"
)

// runtimeSource is the package that archplan-go trace adds to the module
// under test. It lives in tracert/ so it has its own tests.
//
//go:embed tracert/runtime.go
var runtimeSource []byte

const (
	traceAlias   = "archplantrace__"
	traceDirName = "zz_archplantrace"
	maxSrcBytes  = 4 << 20
)

// traceMain runs `archplan-go trace`: it instruments the module's packages
// through a go test -overlay and runs their tests, so that each test writes
// one steps.json file to the output directory.
func traceMain(args []string) int {
	fs := flag.NewFlagSet("archplan-go trace", flag.ContinueOnError)
	dir := fs.String("C", ".", "module root")
	out := fs.String("o", "", "output directory for the trace files (replaced as a whole)")
	tags := fs.String("tags", "", "build tags for go list and go test")
	fs.Usage = func() {
		fmt.Fprintln(fs.Output(), "usage: archplan-go trace -o dir [-C dir] [-tags tags] [packages] [-- go test flags]\n\n"+
			"Runs the module's tests with call tracing and writes one steps.json file per test\n"+
			"to the output directory. Packages default to ./... in the module root.\n\nFlags:")
		fs.PrintDefaults()
	}
	var testArgs []string
	for i, a := range args {
		if a == "--" {
			args, testArgs = args[:i], args[i+1:]
			break
		}
	}
	if err := fs.Parse(args); err != nil {
		return 2
	}
	if *out == "" {
		fs.Usage()
		return 2
	}
	patterns := fs.Args()
	if len(patterns) == 0 {
		patterns = []string{"./..."}
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	code, err := trace(ctx, traceOptions{Root: *dir, Out: *out, Tags: *tags, Patterns: patterns, TestArgs: testArgs})
	if err != nil {
		warn("%v", err)
		if code == 0 {
			code = 1
		}
	}
	return code
}

type traceOptions struct {
	Root, Out, Tags    string
	Patterns, TestArgs []string
}

type listedPackage struct {
	ImportPath   string
	Dir          string
	Name         string
	GoFiles      []string
	CgoFiles     []string
	TestGoFiles  []string
	XTestGoFiles []string
	Module       *struct {
		Path, Dir string
		Main      bool
	}
}

// trace instruments, runs go test, and replaces opt.Out with the new trace
// files. It returns go test's exit code.
func trace(ctx context.Context, opt traceOptions) (int, error) {
	root, err := filepath.Abs(opt.Root)
	if err != nil {
		return 0, err
	}
	pkgs, err := listForTrace(ctx, root, opt.Tags, opt.Patterns)
	if err != nil {
		return 0, err
	}
	if len(pkgs) == 0 {
		return 0, errors.New("no packages of the main module match")
	}
	module, modDir := pkgs[0].Module.Path, pkgs[0].Module.Dir
	// Instrument every package of the module, so that calls from the tested
	// packages into the others are seen; run the tests of pkgs only.
	all, err := listForTrace(ctx, modDir, opt.Tags, []string{"./..."})
	if err != nil {
		return 0, err
	}
	tested := map[string]bool{}
	for _, p := range pkgs {
		tested[p.ImportPath] = true
	}

	work, err := os.MkdirTemp("", "archplan-gotrace-")
	if err != nil {
		return 0, err
	}
	defer os.RemoveAll(work)
	replace := map[string]string{}
	rt := filepath.Join(work, "runtime.go")
	if err := os.WriteFile(rt, runtimeSource, 0o600); err != nil {
		return 0, err
	}
	replace[filepath.Join(modDir, traceDirName, "runtime.go")] = rt
	files := 0
	for _, p := range all {
		label := pkgLabel(module, p.ImportPath)
		for _, f := range p.GoFiles {
			if n, err := overlayFile(work, replace, filepath.Join(p.Dir, f), func(src []byte) ([]byte, error) {
				return instrumentSource(src, p.ImportPath, module)
			}); err != nil {
				warn("%s: %v", filepath.Join(p.Dir, f), err)
			} else {
				files += n
			}
		}
		if !tested[p.ImportPath] {
			continue
		}
		for _, f := range append(append([]string{}, p.TestGoFiles...), p.XTestGoFiles...) {
			if n, err := overlayFile(work, replace, filepath.Join(p.Dir, f), func(src []byte) ([]byte, error) {
				return instrumentTest(src, label, module)
			}); err != nil {
				warn("%s: %v", filepath.Join(p.Dir, f), err)
			} else {
				files += n
			}
		}
	}
	overlay := filepath.Join(work, "overlay.json")
	data, err := json.Marshal(map[string]any{"Replace": replace})
	if err != nil {
		return 0, err
	}
	if err := os.WriteFile(overlay, data, 0o600); err != nil {
		return 0, err
	}

	outAbs, err := filepath.Abs(opt.Out)
	if err != nil {
		return 0, err
	}
	if err := checkOut(outAbs, modDir); err != nil {
		return 0, err
	}
	if err := os.MkdirAll(filepath.Dir(outAbs), 0o755); err != nil {
		return 0, err
	}
	fresh, err := os.MkdirTemp(filepath.Dir(outAbs), "."+filepath.Base(outAbs)+"-")
	if err != nil {
		return 0, err
	}
	defer os.RemoveAll(fresh)

	args := []string{"test", "-overlay=" + overlay, "-vet=off", "-count=1"}
	if opt.Tags != "" {
		args = append(args, "-tags="+opt.Tags)
	}
	args = append(args, opt.TestArgs...)
	for _, p := range pkgs {
		args = append(args, p.ImportPath)
	}
	warn("tracing %d packages (%d files instrumented)", len(pkgs), files)
	cmd := exec.CommandContext(ctx, "go", args...)
	cmd.Dir = root
	cmd.Env = append(os.Environ(), "ARCHPLAN_TRACE_DIR="+fresh)
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	runErr := cmd.Run()
	code := 0
	if runErr != nil {
		var ee *exec.ExitError
		if !errors.As(runErr, &ee) {
			return 0, fmt.Errorf("go test: %w", runErr)
		}
		code = ee.ExitCode()
	}
	if ctx.Err() != nil {
		return 130, errors.New("interrupted; the old trace files are kept")
	}
	if code != 0 && countTraces(fresh) == 0 {
		return code, errors.New("go test wrote no trace files; the old ones are kept")
	}
	n, err := replaceDir(fresh, outAbs)
	if err != nil {
		return code, err
	}
	warn("wrote %d trace files to %s", n, outAbs)
	return code, nil
}

// listForTrace lists the main module's packages that match patterns.
func listForTrace(ctx context.Context, dir, tags string, patterns []string) ([]listedPackage, error) {
	args := []string{"list", "-e", "-json=ImportPath,Dir,Name,GoFiles,CgoFiles,TestGoFiles,XTestGoFiles,Module"}
	if tags != "" {
		args = append(args, "-tags="+tags)
	}
	cmd := exec.CommandContext(ctx, "go", append(args, patterns...)...)
	cmd.Dir = dir
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		return nil, fmt.Errorf("go list: %w: %s", err, stderr.String())
	}
	var out []listedPackage
	dec := json.NewDecoder(bytes.NewReader(raw))
	for {
		var p listedPackage
		if err := dec.Decode(&p); errors.Is(err, io.EOF) {
			break
		} else if err != nil {
			return nil, fmt.Errorf("decode go list output: %w", err)
		}
		if p.Module != nil && p.Module.Main && !strings.HasSuffix(p.ImportPath, "/"+traceDirName) {
			out = append(out, p)
		}
	}
	return out, nil
}

// pkgLabel is the package's path inside the module, for scenario titles.
func pkgLabel(module, importPath string) string {
	if importPath == module {
		return filepath.Base(module)
	}
	return strings.TrimPrefix(importPath, module+"/")
}

// overlayFile writes the instrumented copy of path to work and records it in
// replace. It returns 1 when the file changed.
func overlayFile(work string, replace map[string]string, path string, fn func([]byte) ([]byte, error)) (int, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return 0, err
	}
	if !info.Mode().IsRegular() || info.Size() > maxSrcBytes {
		return 0, nil
	}
	src, err := os.ReadFile(path)
	if err != nil {
		return 0, err
	}
	dst, err := fn(src)
	if err != nil || dst == nil {
		return 0, err
	}
	name := filepath.Join(work, strconv.Itoa(len(replace))+"_"+filepath.Base(path))
	if err := os.WriteFile(name, dst, 0o600); err != nil {
		return 0, err
	}
	replace[path] = name
	return 1, nil
}

// insertion is text to put at a byte offset of the source.
type insertion struct {
	at   int
	text string
}

// apply inserts the texts and the import of the runtime after the package
// clause, all without adding lines, so positions in errors stay the same.
func apply(src []byte, f *ast.File, fset *token.FileSet, module string, ins []insertion) []byte {
	if len(ins) == 0 {
		return nil
	}
	ins = append(ins, insertion{at: fset.Position(f.Name.End()).Offset,
		text: "; import " + traceAlias + " " + strconv.Quote(module+"/"+traceDirName)})
	sort.SliceStable(ins, func(i, j int) bool { return ins[i].at < ins[j].at })
	var b bytes.Buffer
	last := 0
	for _, in := range ins {
		b.Write(src[last:in.at])
		b.WriteString(in.text)
		last = in.at
	}
	b.Write(src[last:])
	return b.Bytes()
}

// instrumentSource adds Enter/Exit to the exported functions and methods of
// a non-test file, and to function literals that call another package. It
// returns nil when nothing changed or the file is left out.
func instrumentSource(src []byte, importPath, module string) ([]byte, error) {
	fset := token.NewFileSet()
	f, err := parser.ParseFile(fset, "", src, parser.ParseComments|parser.SkipObjectResolution)
	if err != nil {
		return nil, err
	}
	imports := map[string]bool{}
	for _, im := range f.Imports {
		path, _ := strconv.Unquote(im.Path.Value)
		if path == "C" {
			return nil, nil
		}
		name := filepath.Base(path)
		if im.Name != nil {
			name = im.Name.Name
		}
		if name != "_" && name != "." {
			imports[name] = true
		}
	}
	var ins []insertion
	for _, d := range f.Decls {
		fd, ok := d.(*ast.FuncDecl)
		if !ok || fd.Body == nil || fd.Name.Name == "init" || hasDirective(fd.Doc) {
			continue
		}
		label := fd.Name.Name
		if fd.Recv != nil && len(fd.Recv.List) > 0 {
			label = recvName(fd.Recv.List[0].Type) + "." + label
		}
		if fd.Name.IsExported() {
			ins = append(ins, enterAt(fset, fd.Body, importPath, label, fd.Type))
		}
		n := 0
		ast.Inspect(fd.Body, func(x ast.Node) bool {
			lit, ok := x.(*ast.FuncLit)
			if !ok {
				return true
			}
			n++
			if callsPackage(lit.Body, imports) {
				ins = append(ins, enterAt(fset, lit.Body, importPath, label+".func"+strconv.Itoa(n), lit.Type))
			}
			return true
		})
	}
	return apply(src, f, fset, module, ins), nil
}

func enterAt(fset *token.FileSet, body *ast.BlockStmt, importPath, label string, ft *ast.FuncType) insertion {
	args := []string{strconv.Quote(importPath), strconv.Quote(label)}
	if ft.Params != nil {
		for _, p := range ft.Params.List {
			for _, n := range p.Names {
				if n.Name != "_" {
					args = append(args, strconv.Quote(n.Name))
				}
			}
		}
	}
	return insertion{at: fset.Position(body.Lbrace).Offset + 1,
		text: "defer " + traceAlias + ".Exit(" + traceAlias + ".Enter(" + strings.Join(args, ", ") + ")); "}
}

// hasDirective reports a //go: directive (nosplit, linkname, noinline...).
func hasDirective(doc *ast.CommentGroup) bool {
	if doc == nil {
		return false
	}
	for _, c := range doc.List {
		if strings.HasPrefix(c.Text, "//go:") {
			return true
		}
	}
	return false
}

// recvName is the receiver's type name without pointer or type parameters.
func recvName(e ast.Expr) string {
	for {
		switch t := e.(type) {
		case *ast.StarExpr:
			e = t.X
		case *ast.IndexExpr:
			e = t.X
		case *ast.IndexListExpr:
			e = t.X
		case *ast.ParenExpr:
			e = t.X
		case *ast.Ident:
			return t.Name
		default:
			return "?"
		}
	}
}

// callsPackage reports whether body calls a function of an imported package.
func callsPackage(body *ast.BlockStmt, imports map[string]bool) bool {
	found := false
	ast.Inspect(body, func(x ast.Node) bool {
		if found {
			return false
		}
		if _, ok := x.(*ast.FuncLit); ok && x != ast.Node(body) {
			return true
		}
		if c, ok := x.(*ast.CallExpr); ok {
			if s, ok := c.Fun.(*ast.SelectorExpr); ok {
				if id, ok := s.X.(*ast.Ident); ok && imports[id.Name] {
					found = true
				}
			}
		}
		return true
	})
	return found
}

// instrumentTest marks test entry points in a _test.go file: TestX and FuzzX
// functions, function literals passed to Run or Fuzz, and ExampleX functions.
// Helpers that take a *testing.T are left alone.
func instrumentTest(src []byte, label, module string) ([]byte, error) {
	fset := token.NewFileSet()
	f, err := parser.ParseFile(fset, "", src, parser.ParseComments|parser.SkipObjectResolution)
	if err != nil {
		return nil, err
	}
	testing := ""
	for _, im := range f.Imports {
		if im.Path.Value == `"testing"` {
			testing = "testing"
			if im.Name != nil {
				testing = im.Name.Name
			}
		}
	}
	var ins []insertion
	mark := func(body *ast.BlockStmt, t string) {
		ins = append(ins, insertion{at: fset.Position(body.Lbrace).Offset + 1,
			text: "defer " + traceAlias + ".Untest(" + traceAlias + ".Test(" + strconv.Quote(label) + ", " + t + ")); "})
	}
	for _, d := range f.Decls {
		fd, ok := d.(*ast.FuncDecl)
		if !ok || fd.Body == nil || fd.Recv != nil {
			continue
		}
		name := fd.Name.Name
		switch {
		case testing != "" && (isTestName(name, "Test") || isTestName(name, "Fuzz")):
			if t := tbParam(fd.Type, testing); t != "" {
				mark(fd.Body, t)
			}
		case isTestName(name, "Example") && fd.Type.Params.NumFields() == 0:
			ins = append(ins, insertion{at: fset.Position(fd.Body.Lbrace).Offset + 1,
				text: "defer " + traceAlias + ".Unexample(" + traceAlias + ".Example(" + strconv.Quote(label) + ", " + strconv.Quote(name) + ")); "})
		}
		if testing == "" {
			continue
		}
		ast.Inspect(fd.Body, func(x ast.Node) bool {
			c, ok := x.(*ast.CallExpr)
			if !ok || len(c.Args) == 0 {
				return true
			}
			s, ok := c.Fun.(*ast.SelectorExpr)
			if !ok || (s.Sel.Name != "Run" && s.Sel.Name != "Fuzz") {
				return true
			}
			if lit, ok := c.Args[len(c.Args)-1].(*ast.FuncLit); ok {
				if t := tbParam(lit.Type, testing); t != "" {
					mark(lit.Body, t)
				}
			}
			return true
		})
	}
	return apply(src, f, fset, module, ins), nil
}

// isTestName reports whether name is prefix followed by nothing or by a
// character that is not a lower-case letter, as go test requires.
func isTestName(name, prefix string) bool {
	rest, ok := strings.CutPrefix(name, prefix)
	if !ok {
		return false
	}
	return rest == "" || !(rest[0] >= 'a' && rest[0] <= 'z')
}

// tbParam returns the name of the first parameter when it is a named
// *testing.T or *testing.F; else "".
func tbParam(ft *ast.FuncType, testing string) string {
	if ft.Params == nil || len(ft.Params.List) == 0 || len(ft.Params.List[0].Names) == 0 {
		return ""
	}
	p := ft.Params.List[0]
	star, ok := p.Type.(*ast.StarExpr)
	if !ok {
		return ""
	}
	sel, ok := star.X.(*ast.SelectorExpr)
	if !ok {
		return ""
	}
	if id, ok := sel.X.(*ast.Ident); !ok || id.Name != testing || (sel.Sel.Name != "T" && sel.Sel.Name != "F") {
		return ""
	}
	if name := p.Names[0].Name; name != "_" {
		return name
	}
	return ""
}

// checkOut refuses an output directory that trace would harm by replacing
// it: the module root or a directory above it, a symbolic link, and an
// existing directory that holds anything but .json files.
func checkOut(out, modDir string) error {
	if rel, err := filepath.Rel(out, modDir); err == nil && (rel == "." || !strings.HasPrefix(rel, "..")) {
		return fmt.Errorf("-o %s: holds the module; give a directory for trace files only", out)
	}
	info, err := os.Lstat(out)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !info.IsDir() {
		return fmt.Errorf("-o %s: not a directory", out)
	}
	entries, err := os.ReadDir(out)
	if err != nil {
		return err
	}
	for _, e := range entries {
		if !e.Type().IsRegular() || filepath.Ext(e.Name()) != ".json" {
			return fmt.Errorf("-o %s: holds %s, which is not a trace file; give a directory for trace files only", out, e.Name())
		}
	}
	return nil
}

func countTraces(dir string) int {
	entries, _ := os.ReadDir(dir)
	n := 0
	for _, e := range entries {
		if !strings.HasPrefix(e.Name(), ".tmp-") {
			n++
		}
	}
	return n
}

// replaceDir moves fresh to out, replacing out, and returns the number of
// files in it.
func replaceDir(fresh, out string) (int, error) {
	entries, err := os.ReadDir(fresh)
	if err != nil {
		return 0, err
	}
	n := 0
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), ".tmp-") {
			os.Remove(filepath.Join(fresh, e.Name()))
			continue
		}
		n++
	}
	old := ""
	if _, err := os.Lstat(out); err == nil {
		old = fresh + ".old"
		if err := os.Rename(out, old); err != nil {
			return 0, err
		}
	}
	if err := os.Rename(fresh, out); err != nil {
		if old != "" {
			os.Rename(old, out)
		}
		return 0, err
	}
	if old != "" {
		os.RemoveAll(old)
	}
	return n, nil
}
