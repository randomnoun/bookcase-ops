// Package requestid is a Traefik middleware plugin that gives every request a unique, server-generated ID.
//
// The ID is set on one or more request headers ( for the backend ) and on a response header ( for the caller ), so that a
// request can be followed through the proxy's, the application's and the database's logs. It does what nginx's
// "proxy_set_header X-Request-Id $request_id" did: 16 random bytes as 32 hex characters.
//
// By default any ID the client sent is overwritten, so IDs can't be forged. With Overwrite: false an ID the client sent
// is kept if it's well-formed ( see validID ), and replaced if it isn't.
package requestid

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"net/http"
)

const (
	defaultHeader = "X-Request-Id"
	defaultBytes  = 16 // 32 hex characters
	minBytes      = 8
	maxBytes      = 32
)

// Config is the plugin configuration.
type Config struct {
	// Headers are the request headers ( sent to the backend ) that are set to the ID. Default: X-Request-Id.
	Headers []string
	// ResponseHeader is the header the ID is returned to the caller in. Default: the first of Headers.
	ResponseHeader string
	// NoResponseHeader turns the response header off.
	NoResponseHeader bool
	// Overwrite replaces any ID the client sent. Default true. If false, a well-formed client-supplied ID in the
	// first of Headers is kept.
	Overwrite bool
	// Bytes is the number of random bytes; the ID is that many bytes in hex, so twice as many characters.
	// Default 16 ( 32 characters ).
	Bytes int
}

// CreateConfig creates the default plugin configuration.
func CreateConfig() *Config {
	return &Config{
		Overwrite: true,
		Bytes:     defaultBytes,
	}
}

type requestID struct {
	next           http.Handler
	headers        []string
	responseHeader string
	overwrite      bool
	bytes          int
}

// New creates the middleware.
func New(_ context.Context, next http.Handler, config *Config, name string) (http.Handler, error) {
	headers := config.Headers
	if len(headers) == 0 {
		headers = []string{defaultHeader}
	}

	canonical := make([]string, 0, len(headers))
	for _, h := range headers {
		if !validHeaderName(h) {
			return nil, fmt.Errorf("requestid %s: invalid header name %q", name, h)
		}
		canonical = append(canonical, http.CanonicalHeaderKey(h))
	}

	responseHeader := ""
	if !config.NoResponseHeader {
		responseHeader = canonical[0]
		if config.ResponseHeader != "" {
			if !validHeaderName(config.ResponseHeader) {
				return nil, fmt.Errorf("requestid %s: invalid response header name %q", name, config.ResponseHeader)
			}
			responseHeader = http.CanonicalHeaderKey(config.ResponseHeader)
		}
	}

	if config.Bytes < minBytes || config.Bytes > maxBytes {
		return nil, fmt.Errorf("requestid %s: bytes must be between %d and %d, not %d", name, minBytes, maxBytes, config.Bytes)
	}

	return &requestID{
		next:           next,
		headers:        canonical,
		responseHeader: responseHeader,
		overwrite:      config.Overwrite,
		bytes:          config.Bytes,
	}, nil
}

func (r *requestID) ServeHTTP(rw http.ResponseWriter, req *http.Request) {
	id := ""
	if !r.overwrite {
		id = existingID(req.Header.Get(r.headers[0]), 2*r.bytes)
	}

	if id == "" {
		var err error
		id, err = newID(r.bytes)
		if err != nil {
			http.Error(rw, "unable to generate a request id", http.StatusInternalServerError)
			return
		}
	}

	for _, h := range r.headers {
		req.Header.Set(h, id) // Set, not Add: replaces any values the client sent
	}
	if r.responseHeader != "" {
		rw.Header().Set(r.responseHeader, id)
	}

	r.next.ServeHTTP(rw, req)
}

// newID returns n random bytes as hex.
func newID(n int) (string, error) {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}

// existingID returns s if it's a well-formed ID of at most maxLen characters, otherwise "".
func existingID(s string, maxLen int) string {
	if s == "" || len(s) > maxLen || !validID(s) {
		return ""
	}
	return s
}

// validID allows letters, digits and . _ - only, so a client can't smuggle anything odd into the logs.
func validID(s string) bool {
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch {
		case c >= 'a' && c <= 'z', c >= 'A' && c <= 'Z', c >= '0' && c <= '9', c == '.', c == '_', c == '-':
		default:
			return false
		}
	}
	return true
}

// validHeaderName allows letters, digits and - only ( a plain HTTP header name; no underscores, which some backends alias to - ).
func validHeaderName(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch {
		case c >= 'a' && c <= 'z', c >= 'A' && c <= 'Z', c >= '0' && c <= '9', c == '-':
		default:
			return false
		}
	}
	return true
}
