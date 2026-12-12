package archplantrace

import (
	"strings"
	"testing"
)

func TestParseCreatedBy(t *testing.T) {
	stack := []byte("goroutine 7 [running]:\nmain.f()\n\t/x.go:3 +0x1\ncreated by example.com/m/a.(*T).Run.func1 in goroutine 6\n\t/a.go:9 +0x2\n")
	id, fn := parseCreatedBy(stack)
	if id != 6 || fn != "example.com/m/a.(*T).Run.func1" {
		t.Fatalf("got %d %q", id, fn)
	}
	if id, _ := parseCreatedBy([]byte("goroutine 1 [running]:\nmain.main()\n")); id != 0 {
		t.Fatalf("no creator: got %d", id)
	}
	if id, _ := parseCreatedBy([]byte("\ncreated by f in goroutine x\n")); id != 0 {
		t.Fatalf("bad id: got %d", id)
	}
}

func TestKeyOf(t *testing.T) {
	for in, want := range map[string]string{
		"example.com/m/a.(*T).Run.func1":  "example.com/m/a.T.Run",
		"example.com/m/a.Async.func1":     "example.com/m/a.Async",
		"example.com/m/a.(*Set[...]).Add": "example.com/m/a.Set.Add",
		"example.com/m/a.F.gowrap1":       "example.com/m/a.F",
		"net/http.(*Server).Serve":        "net/http.Server.Serve",
		"main.main":                       "main.main",
		"nodot":                           "",
	} {
		if got := keyOf(in); got != want {
			t.Errorf("keyOf(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestSlug(t *testing.T) {
	for in, want := range map[string]string{
		"server: TestA/sub one": "server-testa-sub-one",
		"../../etc/passwd":      "etc-passwd",
		" \x00":                 "test",
		"":                      "test",
	} {
		if got := slug(in); got != want {
			t.Errorf("slug(%q) = %q, want %q", in, got, want)
		}
	}
	if got := slug(strings.Repeat("a", 1000)); len(got) > maxNameBytes {
		t.Errorf("slug is %d bytes", len(got))
	}
}

func TestFoldAndCut(t *testing.T) {
	call := func(fn string) *Node { return &Node{From: "a", To: "b", Fn: fn} }
	root := &Node{From: TestActor, To: TestActor, Fn: "T", Children: []*Node{call("x"), call("x"), call("x"), call("y")}}
	f := fold(root)
	if len(f.Children) != 2 || f.Children[0].Repeat != 3 || f.Children[0].Children[0].Fn != "x" || f.Children[1].Fn != "y" {
		t.Fatalf("fold: %+v", f.Children)
	}
	if !crosses(f) {
		t.Fatal("a -> b crosses")
	}
	if crosses(&Node{Children: []*Node{{From: TestActor, To: "a"}}}) {
		t.Fatal("a call from the test alone does not cross")
	}
	big := &Node{}
	for i := 0; i < 50; i++ {
		big.Children = append(big.Children, call(strings.Repeat("z", i+1)))
	}
	cut(big, 10)
	if len(big.Children) != 10 {
		t.Fatalf("cut kept %d", len(big.Children))
	}
}

// TestEnterDisabled checks that nothing is recorded without ARCHPLAN_TRACE_DIR.
func TestEnterDisabled(t *testing.T) {
	if enabled {
		t.Skip("ARCHPLAN_TRACE_DIR is set")
	}
	tok := Enter("a", "F")
	if tok.g != nil {
		t.Fatal("disabled Enter returned state")
	}
	Exit(tok)
	Untest(Test("a", t))
}
