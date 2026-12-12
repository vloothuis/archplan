package a

import "runtime"

func line() int {
	_, _, n, _ := runtime.Caller(1)
	return n
}
