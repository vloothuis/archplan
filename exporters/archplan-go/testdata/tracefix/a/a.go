// Package a calls b.
package a

import (
	"example.com/tracefix/b"
)

// Shout calls b directly and through a closure.
func Shout(items []string) []string {
	var out []string
	b.Each(items, func(s string) {
		out = append(out, b.Upper(s))
	})
	return out
}

// Count uses a generic type of b.
func Count(items []string) int {
	var s b.Set[string]
	for _, v := range items {
		s.Add(v)
	}
	return s.Len()
}

// Async calls b on another goroutine and waits.
func Async(s string) string {
	ch := make(chan string)
	go func() { ch <- b.Upper(s) }()
	return <-ch
}

// Line reports its own line, to check that instrumentation keeps lines.
func Line() int { return line() }
