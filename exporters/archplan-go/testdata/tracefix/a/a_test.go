package a

import (
	"fmt"
	"testing"
)

func helper(t *testing.T, items []string) []string {
	t.Helper()
	return Shout(items)
}

func TestShout(t *testing.T) {
	got := helper(t, []string{"x", "y"})
	if len(got) != 2 || got[0] != "X" {
		t.Fatalf("got %v", got)
	}
	if Count([]string{"x", "x", "y"}) != 2 {
		t.Fatal("count")
	}
}

func TestSub(t *testing.T) {
	t.Run("one", func(t *testing.T) { Shout([]string{"a"}) })
	t.Run("two", func(t *testing.T) {
		t.Parallel()
		Async("b")
	})
}

func TestLine(t *testing.T) {
	if n := Line(); n != 34 {
		t.Fatalf("Line() = %d, want 34", n)
	}
}

func TestNothingCrosses(t *testing.T) {
	if line() == 0 {
		t.Fatal()
	}
}

func ExampleShout() {
	fmt.Println(Shout([]string{"e"}))
	// Output: [E]
}

func TestWorkerA(t *testing.T) { Work("a") }

func TestWorkerB(t *testing.T) { Work("b") }
