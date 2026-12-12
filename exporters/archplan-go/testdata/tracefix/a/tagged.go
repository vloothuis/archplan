//go:build tracetag

package a

import "example.com/tracefix/b"

// Tagged exists only with the tracetag build tag.
func Tagged() string { return b.Upper("tag") }
