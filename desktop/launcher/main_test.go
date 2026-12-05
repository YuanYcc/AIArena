package main

import (
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func fixture(t *testing.T) *desktop {
	h := hardware{8, 16}
	return &desktop{dir: t.TempDir(), config: newProfile(h), hardware: h, join: "one-use", cookie: "local-session",
		origin: "http://127.0.0.1:5123", stage: "stopped"}
}

func request(d *desktop, method, path, origin string, authenticated bool) *httptest.ResponseRecorder {
	r := httptest.NewRequest(method, d.origin+path, nil)
	r.Header.Set("Origin", origin)
	if authenticated {
		r.AddCookie(&http.Cookie{Name: "arena_desktop", Value: d.cookie})
	}
	w := httptest.NewRecorder()
	d.serveHTTP(w, r)
	return w
}

func TestBridgeCookieHostAndOrigin(t *testing.T) {
	d := fixture(t)
	w := request(d, "GET", "/desktop/join/"+d.join, "", false)
	cookies := w.Result().Cookies()
	if w.Code != http.StatusSeeOther || len(cookies) != 1 || !cookies[0].HttpOnly ||
		cookies[0].SameSite != http.SameSiteStrictMode {
		t.Fatalf("unexpected join result: status %d", w.Code)
	}
	if request(d, "GET", "/desktop/join/one-use", "", false).Code != 403 ||
		request(d, "GET", "/desktop/api/status", "", false).Code != 403 ||
		request(d, "POST", "/desktop/api/start", "https://example.com", true).Code != 403 ||
		request(d, "POST", "/internal/v1/jobs/claim", d.origin, true).Code != 404 {
		t.Fatal("local session or private worker boundary failed")
	}
	r := httptest.NewRequest("GET", "http://evil.example/desktop/api/status", nil)
	r.AddCookie(cookies[0])
	rec := httptest.NewRecorder()
	d.serveHTTP(rec, r)
	if rec.Code != 403 {
		t.Fatal("invalid host was accepted")
	}
}

func TestSettingsNeverReturnCredentials(t *testing.T) {
	d := fixture(t)
	d.config.Providers["mock"] = provider{"openai", "https://example.com/v1", "only-in-config"}
	response := request(d, "GET", "/desktop/api/status", "", true)
	if strings.Contains(response.Body.String(), "only-in-config") || !strings.Contains(response.Body.String(), "mock") {
		t.Fatal("settings response exposed a key or omitted the connection")
	}
	if recommended(hardware{4, 8}).Parallel != 1 || recommended(hardware{16, 32}).Parallel > 4 {
		t.Fatal("desktop recommendations are too high")
	}
	for _, candidate := range []provider{
		{"openai", "http://example.com", "no-http"}, {"openai", "https://key@example.com", "no-inline-key"},
		{"openai", "https://example.com?q=key", "no-query"}, {"unknown", "https://example.com", "no-kind"},
	} {
		if _, err := d.updateSettings("en", d.config.Limits, "mock", &candidate, false); err == nil {
			t.Fatalf("accepted invalid provider %v", candidate.Kind)
		}
	}
	next, err := d.updateSettings("en", d.config.Limits, "mock", &provider{"openrouter", "https://example.com", ""}, false)
	if err != nil || next.Providers["mock"].Key != "only-in-config" {
		t.Fatal("editing metadata did not preserve the existing protected key")
	}
}

func TestAuthorizedProxyAndSignIn(t *testing.T) {
	d := fixture(t)
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-Arena-Desktop") != "guest-token" {
			t.Error("missing bridge authorization in guest")
			w.WriteHeader(403)
			return
		}
		if r.URL.Path == "/__desktop/sign-in" {
			if r.Header.Get("Origin") != d.origin || r.Method != "POST" {
				t.Error("incorrect desktop login request")
			}
			http.SetCookie(w, &http.Cookie{Name: "arena_session", Value: "admin", Path: "/api/admin", HttpOnly: true})
		}
		_, _ = io.WriteString(w, "local data")
	}))
	defer api.Close()
	target, _ := url.Parse(api.URL)
	address, _ := net.ResolveTCPAddr("tcp", target.Host)
	d.guest, d.stage = &guestSession{key: "guest-token", port: address.Port}, "ready"
	w := request(d, "GET", "/api/overview", "", true)
	if w.Code != 200 || w.Body.String() != "local data" {
		t.Fatal("shared API not reachable through the authorized desktop bridge")
	}
	w = request(d, "POST", "/desktop/enter", d.origin, true)
	if w.Code != 303 || w.Header().Get("Location") != "/admin" || len(w.Result().Cookies()) != 1 {
		t.Fatal("desktop workspace did not receive an admin session")
	}
}

func TestRuntimeChecksum(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "rootfs.tar.gz")
	_ = os.WriteFile(p, nil, 0600)
	_ = os.WriteFile(p+".sha256", []byte(strings.Repeat("0", 64)+"  rootfs.tar.gz\n"), 0600)
	if err := checkPayload(p); err == nil {
		t.Fatal("accepted an incorrect checksum")
	}
	_ = os.WriteFile(p, []byte("abc"), 0600)
	_ = os.WriteFile(p+".sha256", []byte("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad  rootfs.tar.gz\n"), 0600)
	if err := checkPayload(p); err != nil {
		t.Fatal(err)
	}
}
