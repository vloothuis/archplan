package a

import (
	"sync"

	"example.com/tracefix/b"
)

var (
	once    sync.Once
	jobs    = make(chan string)
	results = make(chan string)
)

// Work hands s to a worker goroutine that outlives the test that started it.
func Work(s string) string {
	once.Do(func() { go Loop() })
	jobs <- s
	return <-results
}

// Loop is the worker; it never returns.
func Loop() {
	for s := range jobs {
		results <- b.Upper(s)
	}
}
