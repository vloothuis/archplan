// Package b is called by a.
package b

import "strings"

// Upper is a plain call.
func Upper(s string) string { return strings.ToUpper(s) }

// Each calls fn for every item; a passes a closure that calls b.Upper.
func Each(items []string, fn func(string)) {
	for _, s := range items {
		fn(s)
	}
}

// Set is a generic type with a method.
type Set[T comparable] struct{ m map[T]bool }

// Add adds v.
func (s *Set[T]) Add(v T) {
	if s.m == nil {
		s.m = map[T]bool{}
	}
	s.m[v] = true
}

// Len is the size.
func (s *Set[T]) Len() int { return len(s.m) }
