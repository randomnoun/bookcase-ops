package requestid

import (
	"context"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
)

var hex32 = regexp.MustCompile(`^[0-9a-f]{32}$`)

// serve runs one request through the middleware and returns what the backend saw, and the response.
func serve(t *testing.T, cfg *Config, reqHeaders map[string][]string) (http.Header, *httptest.ResponseRecorder) {
	t.Helper()

	var seen http.Header
	next := http.HandlerFunc(func(rw http.ResponseWriter, req *http.Request) {
		seen = req.Header.Clone()
		rw.WriteHeader(http.StatusOK)
	})

	handler, err := New(context.Background(), next, cfg, "test")
	if err != nil {
		t.Fatalf("New: %v", err)
	}

	req := httptest.NewRequest(http.MethodGet, "http://example.test/", nil)
	for k, vs := range reqHeaders {
		for _, v := range vs {
			req.Header.Add(k, v)
		}
	}
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, req)
	return seen, rec
}

func TestDefaultsGenerateA32CharHexID(t *testing.T) {
	seen, rec := serve(t, CreateConfig(), nil)

	id := seen.Get("X-Request-Id")
	if !hex32.MatchString(id) {
		t.Fatalf("backend got %q, want 32 hex characters ( so it fits a 32 character column )", id)
	}
	if got := rec.Header().Get("X-Request-Id"); got != id {
		t.Fatalf("response header %q, want the same ID as the request header %q", got, id)
	}
}

func TestEveryRequestGetsADifferentID(t *testing.T) {
	seen := map[string]bool{}
	for i := 0; i < 200; i++ {
		h, _ := serve(t, CreateConfig(), nil)
		id := h.Get("X-Request-Id")
		if seen[id] {
			t.Fatalf("duplicate ID %q", id)
		}
		seen[id] = true
	}
}

func TestSeveralHeadersGetTheSameID(t *testing.T) {
	cfg := CreateConfig()
	cfg.Headers = []string{"x-correlation-id", "X-Request-Id"}
	cfg.ResponseHeader = "X-Request-Id"

	seen, rec := serve(t, cfg, nil)

	id := seen.Get("X-Correlation-Id")
	if !hex32.MatchString(id) {
		t.Fatalf("X-Correlation-Id = %q, want 32 hex characters", id)
	}
	if seen.Get("X-Request-Id") != id {
		t.Fatalf("headers differ: X-Correlation-Id %q, X-Request-Id %q", id, seen.Get("X-Request-Id"))
	}
	if rec.Header().Get("X-Request-Id") != id {
		t.Fatalf("response X-Request-Id = %q, want %q", rec.Header().Get("X-Request-Id"), id)
	}
	if rec.Header().Get("X-Correlation-Id") != "" {
		t.Fatalf("X-Correlation-Id should not be returned to the caller, got %q", rec.Header().Get("X-Correlation-Id"))
	}
}

func TestResponseHeaderDefaultsToTheFirstRequestHeader(t *testing.T) {
	cfg := CreateConfig()
	cfg.Headers = []string{"X-Correlation-Id", "X-Request-Id"}

	seen, rec := serve(t, cfg, nil)
	if rec.Header().Get("X-Correlation-Id") != seen.Get("X-Correlation-Id") {
		t.Fatalf("response X-Correlation-Id = %q, want %q", rec.Header().Get("X-Correlation-Id"), seen.Get("X-Correlation-Id"))
	}
}

func TestNoResponseHeader(t *testing.T) {
	cfg := CreateConfig()
	cfg.NoResponseHeader = true

	_, rec := serve(t, cfg, nil)
	if len(rec.Header()) != 0 {
		t.Fatalf("expected no response headers, got %v", rec.Header())
	}
}

func TestClientSuppliedIDIsOverwrittenByDefault(t *testing.T) {
	seen, rec := serve(t, CreateConfig(), map[string][]string{"X-Request-Id": {"forged-by-the-client"}})

	id := seen.Get("X-Request-Id")
	if id == "forged-by-the-client" || !hex32.MatchString(id) {
		t.Fatalf("backend got %q, want a freshly generated ID", id)
	}
	if rec.Header().Get("X-Request-Id") != id {
		t.Fatalf("response header %q, want %q", rec.Header().Get("X-Request-Id"), id)
	}
}

func TestSeveralClientSuppliedValuesAreReplacedNotAppended(t *testing.T) {
	seen, _ := serve(t, CreateConfig(), map[string][]string{"X-Request-Id": {"a", "b", "c"}})

	if got := seen.Values("X-Request-Id"); len(got) != 1 {
		t.Fatalf("backend saw %d values %v, want exactly 1", len(got), got)
	}
}

func TestKeepExistingIDWhenOverwriteIsOff(t *testing.T) {
	cfg := CreateConfig()
	cfg.Overwrite = false

	good := "0123456789abcdef0123456789abcdef"
	seen, rec := serve(t, cfg, map[string][]string{"X-Request-Id": {good}})
	if seen.Get("X-Request-Id") != good || rec.Header().Get("X-Request-Id") != good {
		t.Fatalf("a well-formed ID should be kept: backend %q, response %q", seen.Get("X-Request-Id"), rec.Header().Get("X-Request-Id"))
	}
}

func TestMalformedExistingIDIsReplacedEvenWhenOverwriteIsOff(t *testing.T) {
	cfg := CreateConfig()
	cfg.Overwrite = false

	bad := map[string]string{
		"too long":      strings.Repeat("a", 33),
		"has a space":   "abc def",
		"has a quote":   `abc"def`,
		"has a newline": "abc\ndef", // can't actually be sent in a header, but must not be trusted if it got here
		"empty":         "",
	}
	for name, v := range bad {
		seen, _ := serve(t, cfg, map[string][]string{"X-Request-Id": {v}})
		got := seen.Get("X-Request-Id")
		if got == v || !hex32.MatchString(got) {
			t.Errorf("%s: backend got %q, want a freshly generated ID", name, got)
		}
	}
}

func TestBytesControlsTheLength(t *testing.T) {
	cfg := CreateConfig()
	cfg.Bytes = 8

	seen, _ := serve(t, cfg, nil)
	if got := seen.Get("X-Request-Id"); len(got) != 16 {
		t.Fatalf("got %q ( %d characters ), want 16", got, len(got))
	}
}

func TestNewRejectsBadConfig(t *testing.T) {
	next := http.HandlerFunc(func(http.ResponseWriter, *http.Request) {})

	cases := map[string]func(*Config){
		"header with a space":       func(c *Config) { c.Headers = []string{"X Request Id"} },
		"header with an underscore": func(c *Config) { c.Headers = []string{"X_Request_Id"} },
		"header with a colon":       func(c *Config) { c.Headers = []string{"X-Request-Id:"} },
		"empty header name":         func(c *Config) { c.Headers = []string{""} },
		"bad response header":       func(c *Config) { c.ResponseHeader = "Bad Header" },
		"too few bytes":             func(c *Config) { c.Bytes = 1 },
		"zero bytes":                func(c *Config) { c.Bytes = 0 },
		"too many bytes":            func(c *Config) { c.Bytes = 1000 },
	}
	for name, mutate := range cases {
		cfg := CreateConfig()
		mutate(cfg)
		if _, err := New(context.Background(), next, cfg, "test"); err == nil {
			t.Errorf("%s: expected an error", name)
		}
	}
}

// Regression: under Traefik's Yaegi interpreter an earlier version rejected "X-Correlation-Id" ( a valid name ) as invalid.
func TestValidHeaderNamesAreAccepted(t *testing.T) {
	next := http.HandlerFunc(func(http.ResponseWriter, *http.Request) {})

	for _, h := range []string{"X-Correlation-Id", "x-correlation-id", "X-Request-Id", "A", "Z", "a", "z", "0", "9", "A-0-z-9"} {
		cfg := CreateConfig()
		cfg.Headers = []string{h}
		cfg.ResponseHeader = h
		if _, err := New(context.Background(), next, cfg, "test"); err != nil {
			t.Errorf("%q should be a valid header name: %v", h, err)
		}
	}
}

func TestEveryAllowedCharacterIsAccepted(t *testing.T) {
	if !validHeaderName(headerChars) {
		t.Errorf("headerChars %q should be a valid header name", headerChars)
	}
	if !validID(idChars) {
		t.Errorf("idChars %q should be a valid ID", idChars)
	}
	for _, bad := range []string{" ", "\"", ":", "/", "\n", "\t", "\x00", "é", "_"} {
		if validHeaderName("a" + bad + "b") {
			t.Errorf("a%sb should not be a valid header name", bad)
		}
	}
	for _, bad := range []string{" ", "\"", ":", "/", "\n", "\t", "\x00", "é"} {
		if validID("a" + bad + "b") {
			t.Errorf("a%sb should not be a valid ID", bad)
		}
	}
}

func TestErrorSaysWhatIsWrong(t *testing.T) {
	next := http.HandlerFunc(func(http.ResponseWriter, *http.Request) {})

	cfg := CreateConfig()
	cfg.Headers = []string{"X-Good", "X Bad"}
	_, err := New(context.Background(), next, cfg, "test")
	if err == nil {
		t.Fatal("expected an error")
	}
	for _, want := range []string{`"X Bad"`, "position 1"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error %q should mention %s", err.Error(), want)
		}
	}
}
