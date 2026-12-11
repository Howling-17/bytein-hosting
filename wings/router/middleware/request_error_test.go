package middleware

import (
	"errors"
	"net/http"
	"testing"
)

func TestAsFilesystemErrorTooManyEntries(t *testing.T) {
	re := &RequestError{err: errors.New("filesystem: archive contains too many entries")}

	status, _ := re.asFilesystemError()
	if status != http.StatusRequestEntityTooLarge {
		t.Fatalf("se esperaba 413, se obtuvo %d", status)
	}
}

func TestAsFilesystemErrorTooLarge(t *testing.T) {
	re := &RequestError{err: errors.New("filesystem: archive exceeds the maximum extracted size")}

	status, _ := re.asFilesystemError()
	if status != http.StatusRequestEntityTooLarge {
		t.Fatalf("se esperaba 413, se obtuvo %d", status)
	}
}
