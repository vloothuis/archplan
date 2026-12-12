// Package web serves b over HTTP.
package web

import (
	"net/http"

	"example.com/tracefix/b"
)

// Handler answers with the upper-case query.
func Handler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(b.Upper(r.URL.Query().Get("q"))))
	})
}
