package main

import (
	"bytes"
	"context"
	"encoding/json"
	"go/parser"
	"go/token"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
	"time"
)

func TestInstrumentSourceKeepsLines(t *testing.T) {
	src := []byte(`package a // the package

import (
	"fmt"
	"example.com/m/b"
)

// Exported is instrumented.
func Exported(x, _ int, y string) { fmt.Println(x, y) }

func unexported() {
	f := func() { b.Call() }
	g := func() int { return 1 }
	_, _ = f, g
}

//go:noinline
func Directive() {}

func init() {}

func (s *Set[T]) Add(v T) {}

func NoBody()
`)
	out, err := instrumentSource(src, "example.com/m/a", "example.com/m")
	if err != nil {
		t.Fatal(err)
	}
	if bytes.Count(out, []byte("\n")) != bytes.Count(src, []byte("\n")) {
		t.Fatal("instrumentation added lines")
	}
	if _, err := parser.ParseFile(token.NewFileSet(), "", out, 0); err != nil {
		t.Fatalf("output does not parse: %v\n%s", err, out)
	}
	s := string(out)
	for _, want := range []string{
		`package a; import archplantrace__ "example.com/m/zz_archplantrace" // the package`,
		`Enter("example.com/m/a", "Exported", "x", "y")`,
		`Enter("example.com/m/a", "unexported.func1")`,
		`Enter("example.com/m/a", "Set.Add", "v")`,
	} {
		if !strings.Contains(s, want) {
			t.Errorf("missing %s in\n%s", want, s)
		}
	}
	for _, not := range []string{`"unexported")`, `"unexported.func2"`, `"Directive"`, `"init"`, `"NoBody"`} {
		if strings.Contains(s, not) {
			t.Errorf("unexpected %s in\n%s", not, s)
		}
	}
	if out, _ := instrumentSource([]byte("package a\nfunc f() {}\n"), "a", "m"); out != nil {
		t.Errorf("nothing to instrument, got\n%s", out)
	}
	if out, _ := instrumentSource([]byte("package a\nimport \"C\"\nfunc F() {}\n"), "a", "m"); out != nil {
		t.Error("cgo files are left out")
	}
	if _, err := instrumentSource([]byte("package a\nfunc {"), "a", "m"); err == nil {
		t.Error("a parse error is reported")
	}
}

func TestInstrumentTestMarksEntryPointsOnly(t *testing.T) {
	src := []byte(`package a

import tt "testing"

func helper(t *tt.T) {}

func TestA(t *tt.T) {
	t.Run("sub", func(t *tt.T) {})
	t.Run("blank", func(_ *tt.T) {})
}

func Testlower(t *tt.T) {}

func FuzzB(f *tt.F) { f.Fuzz(func(t *tt.T, s string) {}) }

func ExampleC() {}

func TestMain(m *tt.M) {}
`)
	out, err := instrumentTest(src, "a", "m")
	if err != nil {
		t.Fatal(err)
	}
	s := string(out)
	if n := strings.Count(s, ".Test(\"a\", t)"); n != 3 { // TestA, its sub, the Fuzz literal
		t.Errorf("%d marks for t, want 3:\n%s", n, s)
	}
	if n := strings.Count(s, ".Test(\"a\", f)"); n != 1 {
		t.Errorf("%d marks for f, want 1:\n%s", n, s)
	}
	if !strings.Contains(s, `.Example("a", "ExampleC")`) {
		t.Errorf("example not marked:\n%s", s)
	}
	if strings.Contains(s, "func helper(t *tt.T) {defer") || strings.Contains(s, "func Testlower(t *tt.T) {defer") {
		t.Errorf("helper or Testlower marked:\n%s", s)
	}
}

func TestIsTestName(t *testing.T) {
	for name, want := range map[string]bool{"Test": true, "TestX": true, "Test_x": true, "Testx": false, "Example": true, "ExampleF_suffix": true, "Examplef": false} {
		prefix := "Test"
		if strings.HasPrefix(name, "Example") {
			prefix = "Example"
		}
		if got := isTestName(name, prefix); got != want {
			t.Errorf("isTestName(%q) = %v", name, got)
		}
	}
}

func TestExpandSteps(t *testing.T) {
	d := t.TempDir()
	t.Chdir(d)
	outside := t.TempDir()
	if err := os.WriteFile(filepath.Join(outside, "x.json"), []byte("[]"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(d, "out")); err != nil {
		t.Fatal(err)
	}
	if got, err := expandSteps([]string{filepath.Join("out", "*.json")}); err != nil || len(got) != 0 {
		t.Fatalf("a glob through a symlinked directory outside: %v %v", got, err)
	}
	for _, n := range []string{"b.json", "a.json"} {
		if err := os.WriteFile(filepath.Join(d, n), []byte("[]"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink(filepath.Join(d, "a.json"), filepath.Join(d, "link.json")); err != nil {
		t.Fatal(err)
	}
	got, err := expandSteps([]string{filepath.Join(d, "*.json")})
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 2 || filepath.Base(got[0]) != "a.json" || filepath.Base(got[1]) != "b.json" {
		t.Fatalf("glob: %v (the symlink is left out)", got)
	}
	if got, err := expandSteps([]string{filepath.Join(d, "none", "*.json")}); err != nil || len(got) != 0 {
		t.Fatalf("empty glob: %v %v", got, err)
	}
	if _, err := expandSteps([]string{filepath.Join(d, "missing.json")}); err == nil {
		t.Fatal("a missing plain path is an error")
	}
	if _, err := expandSteps([]string{filepath.Join(d, "link.json")}); err == nil {
		t.Fatal("a plain path that is a symlink is an error")
	}
}

func TestSequenceCaps(t *testing.T) {
	root := Step{From: "test", To: "test", Fn: "T"}
	for i := 0; i < maxSeqMessages+100; i++ {
		root.Children = append(root.Children, Step{From: "a", To: "b", Fn: "F"})
	}
	seq := SequenceFrom(Scenario{Name: "big", Diagram: &Diagram{Root: root}}, func(string) string { return "" })
	if len(seq.Messages) != maxSeqMessages {
		t.Fatalf("%d messages, want %d", len(seq.Messages), maxSeqMessages)
	}
}

// TestTraceFixture runs archplan-go trace on testdata/tracefix end to end.
func TestTraceFixture(t *testing.T) {
	if testing.Short() {
		t.Skip("runs go test on a fixture module")
	}
	out := filepath.Join(t.TempDir(), "seq")
	if err := os.MkdirAll(out, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(out, "stale.json"), []byte("[]"), 0o600); err != nil {
		t.Fatal(err)
	}
	code, err := trace(context.Background(), traceOptions{Root: "testdata/tracefix", Out: out, Tags: "tracetag", Patterns: []string{"./..."}})
	if err != nil || code != 0 {
		t.Fatalf("trace: %d %v", code, err)
	}
	entries, err := os.ReadDir(out)
	if err != nil {
		t.Fatal(err)
	}
	titles := map[string]Scenario{}
	for _, e := range entries {
		data, err := os.ReadFile(filepath.Join(out, e.Name()))
		if err != nil {
			t.Fatal(err)
		}
		scs, err := ParseSteps(data)
		if err != nil || len(scs) != 1 {
			t.Fatalf("%s: %v %d", e.Name(), err, len(scs))
		}
		titles[scs[0].Name] = scs[0]
	}
	var names []string
	for n := range titles {
		names = append(names, n)
	}
	sort.Strings(names)
	want := []string{"a: ExampleShout", "a: TestShout", "a: TestSub/one", "a: TestSub/two", "a: TestWorkerA", "a: TestWorkerB", "web: TestServe"}
	if strings.Join(names, ",") != strings.Join(want, ",") {
		t.Fatalf("scenarios %v, want %v (stale files removed, TestNothingCrosses and TestLine write none)", names, want)
	}
	dump := func(name string) string {
		b, _ := json.Marshal(titles[name].Diagram)
		return string(b)
	}
	for name, parts := range map[string][]string{
		"a: TestShout":    {`"to":"example.com/tracefix/a","fn":"Shout"`, `"from":"example.com/tracefix/b","to":"example.com/tracefix/a","fn":"Shout.func1"`, `"repeat":2`, `"fn":"Set.Add"`},
		"a: TestSub/two":  {`"fn":"Upper","via":"go"`},
		"web: TestServe":  {`"fn":"Handler.func1","via":"http"`},
		"a: ExampleShout": {`"fn":"Shout"`},
		"a: TestWorkerA":  {`"from":"example.com/tracefix/a","to":"example.com/tracefix/b","fn":"Upper"`},
		"a: TestWorkerB":  {`"from":"example.com/tracefix/a","to":"example.com/tracefix/b","fn":"Upper"`},
	} {
		d := dump(name)
		for _, p := range parts {
			if !strings.Contains(d, p) {
				t.Errorf("%s: missing %s in %s", name, p, d)
			}
		}
	}
	// The export reads the files through a glob and maps packages to components.
	m, err := Export(context.Background(), Options{Root: "testdata/tracefix", Patterns: []string{"./..."}, Steps: []string{filepath.Join(out, "*.json")}, NoVocab: true})
	if err != nil {
		t.Fatal(err)
	}
	if len(m.Sequences) != 7 {
		t.Fatalf("%d sequences", len(m.Sequences))
	}
}

func TestCheckOut(t *testing.T) {
	mod := t.TempDir()
	pkg := filepath.Join(mod, "a")
	if err := os.MkdirAll(pkg, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(pkg, "a.go"), []byte("package a"), 0o600); err != nil {
		t.Fatal(err)
	}
	traces := filepath.Join(mod, "traces")
	if err := os.MkdirAll(traces, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(traces, "x.json"), []byte("[]"), 0o600); err != nil {
		t.Fatal(err)
	}
	for out, ok := range map[string]bool{
		mod: false, filepath.Dir(mod): false, pkg: false,
		traces: true, filepath.Join(mod, "new"): true,
	} {
		if err := checkOut(out, mod); (err == nil) != ok {
			t.Errorf("checkOut(%s) = %v, want ok %v", out, err, ok)
		}
	}
}

// TestStepsWorstCase reads the largest steps file -steps accepts, in its
// flattest and its deepest form, and bounds the time and the output.
func TestStepsWorstCase(t *testing.T) {
	step := `{"from":"a ","to":"b","fn":"F","args":["x="]}`
	flat := `[{"name":"n","diagram":{"participants":["a","b"],"root":{"from":"test","to":"test","fn":"T","children":[` +
		strings.TrimSuffix(strings.Repeat(step+",", (maxStepFileBytes-200)/(len(step)+1)), ",") + `]}}}]`
	nest := func(n int) string {
		return `[{"name":"n","diagram":{"root":` + strings.Repeat(`{"from":"a","to":"b","fn":"F","children":[`, n) +
			`{}` + strings.Repeat(`]}`, n) + `}}]`
	}
	if _, err := ParseSteps([]byte(nest(9000))); err == nil {
		t.Error("nesting past the JSON decoder's depth limit is an error")
	}
	for name, data := range map[string]string{"flat": flat, "deep": nest(4990)} {
		if len(data) > maxStepFileBytes {
			t.Fatalf("%s: %d bytes", name, len(data))
		}
		start := time.Now()
		scs, err := ParseSteps([]byte(data))
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		seq := SequenceFrom(scs[0], func(string) string { return "" })
		if d := time.Since(start); d > 10*time.Second {
			t.Errorf("%s: took %v", name, d)
		}
		if len(seq.Messages) > maxSeqMessages {
			t.Errorf("%s: %d messages", name, len(seq.Messages))
		}
		t.Logf("%s: %d bytes, %v, %d messages", name, len(data), time.Since(start), len(seq.Messages))
	}
}
