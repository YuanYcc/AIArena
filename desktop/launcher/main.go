// AI Arena Desktop: a user-local bridge to the isolated Linux runtime.
package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"embed"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"time"
)

//go:embed ui/*
var assets embed.FS

const distro = "AI-Arena-Desktop"
const guestRoot = "/opt/ai-arena"
const guestPython = guestRoot + "/.venv/bin/python"

var serviceName = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$`)
var loopbackTransport = &http.Transport{Proxy: nil, DisableCompression: true,
	DialContext: (&net.Dialer{Timeout: 2 * time.Second}).DialContext}

type provider struct {
	Kind string `json:"kind"`
	URL  string `json:"url"`
	Key  string `json:"key,omitempty"`
}

type limits struct {
	Parallel int `json:"parallel"`
	Builds   int `json:"builds"`
	Matches  int `json:"matches"`
	Bots     int `json:"bots"`
}

type profile struct {
	Language  string              `json:"language"`
	Providers map[string]provider `json:"providers"`
	Limits    limits              `json:"limits"`
}

type hardware struct {
	CPUs   int `json:"cpus"`
	Memory int `json:"memoryGiB"`
}

type guestSession struct {
	key     string
	port    int
	process *exec.Cmd
	input   io.WriteCloser
	done    chan struct{}
}

type desktop struct {
	mu           sync.Mutex
	dir, install string
	origin, join string
	cookie       string
	hardware     hardware
	config       profile
	guest        *guestSession
	stage        string
	epoch        uint64
	quit         chan struct{}
	closeOnce    sync.Once
	stopping     bool
}

func token() (string, error) {
	b := make([]byte, 32)
	_, err := rand.Read(b)
	return base64.RawURLEncoding.EncodeToString(b), err
}

func recommended(h hardware) limits {
	cpu := max(1, h.CPUs)
	memory := max(4, h.Memory)
	parallel := min(4, max(1, cpu/4), max(1, (memory-4)/3))
	return limits{parallel, min(2, parallel), parallel, min(24, max(2, (memory-4)*2))}
}

func limitsValid(x limits, h hardware) bool {
	return x.Parallel >= 1 && x.Parallel <= min(8, max(1, h.CPUs/2)) &&
		x.Builds >= 1 && x.Builds <= min(4, x.Parallel) &&
		x.Matches >= 1 && x.Matches <= x.Parallel &&
		x.Bots >= 2 && x.Bots <= min(24, max(2, (h.Memory-4)*2))
}

func newProfile(h hardware) profile {
	return profile{"en", make(map[string]provider), recommended(h)}
}

func (d *desktop) load() error {
	encrypted, err := os.ReadFile(filepath.Join(d.dir, "settings.dpapi"))
	if errors.Is(err, os.ErrNotExist) {
		d.config = newProfile(d.hardware)
		return nil
	}
	if err != nil {
		return err
	}
	raw, err := unseal(encrypted)
	if err != nil {
		return errors.New("Windows could not unlock this user's settings")
	}
	if err := json.Unmarshal(raw, &d.config); err != nil {
		return errors.New("Desktop settings could not be read")
	}
	if !limitsValid(d.config.Limits, d.hardware) {
		d.config.Limits = recommended(d.hardware)
	}
	return nil
}

func (d *desktop) save(next profile) error {
	raw, err := json.Marshal(next)
	if err != nil {
		return err
	}
	cipher, err := seal(raw)
	if err != nil {
		return err
	}
	file, err := os.CreateTemp(d.dir, "settings-*.dpapi")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	_, writeErr := file.Write(cipher)
	if err = errors.Join(writeErr, file.Sync(), file.Close()); err != nil {
		return err
	}
	return replaceFile(file.Name(), filepath.Join(d.dir, "settings.dpapi"))
}

func message(w http.ResponseWriter, status int, detail string) {
	writeJSON(w, status, map[string]string{"detail": detail})
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func parseJSON(w http.ResponseWriter, r *http.Request, dst any) bool {
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 160*1024))
	decoder.DisallowUnknownFields()
	if decoder.Decode(dst) != nil || decoder.Decode(new(any)) != io.EOF {
		message(w, http.StatusBadRequest, "Invalid request")
		return false
	}
	return true
}

func (d *desktop) session(r *http.Request) bool {
	cookie, err := r.Cookie("arena_desktop")
	return err == nil && subtle.ConstantTimeCompare([]byte(cookie.Value), []byte(d.cookie)) == 1
}

func (d *desktop) serveHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Referrer-Policy", "no-referrer")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
	if r.Host != strings.TrimPrefix(d.origin, "http://") {
		message(w, http.StatusForbidden, "Invalid local origin")
		return
	}
	if r.Method == http.MethodGet && strings.HasPrefix(r.URL.Path, "/desktop/join/") {
		d.mu.Lock()
		defer d.mu.Unlock()
		if d.join == "" || subtle.ConstantTimeCompare([]byte(strings.TrimPrefix(r.URL.Path, "/desktop/join/")), []byte(d.join)) != 1 {
			message(w, http.StatusForbidden, "Open the application from its desktop shortcut")
			return
		}
		d.join = ""
		http.SetCookie(w, &http.Cookie{Name: "arena_desktop", Value: d.cookie, Path: "/", HttpOnly: true,
			SameSite: http.SameSiteStrictMode})
		http.Redirect(w, r, "/desktop/", http.StatusSeeOther)
		return
	}
	if !d.session(r) {
		message(w, http.StatusForbidden, "Open the application from its desktop shortcut")
		return
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead && r.Header.Get("Origin") != d.origin {
		message(w, http.StatusForbidden, "Invalid request origin")
		return
	}
	switch {
	case r.Method == http.MethodGet && r.URL.Path == "/desktop/":
		d.asset(w, "index.html", "text/html; charset=utf-8")
	case r.Method == http.MethodGet && r.URL.Path == "/desktop/app.js":
		d.asset(w, "app.js", "text/javascript; charset=utf-8")
	case r.Method == http.MethodGet && r.URL.Path == "/desktop/style.css":
		d.asset(w, "style.css", "text/css; charset=utf-8")
	case r.Method == http.MethodGet && r.URL.Path == "/desktop/api/status":
		d.status(w)
	case r.Method == http.MethodPost && r.URL.Path == "/desktop/api/settings":
		d.settings(w, r)
	case r.Method == http.MethodPost && r.URL.Path == "/desktop/api/start":
		d.restart()
		w.WriteHeader(http.StatusAccepted)
	case r.Method == http.MethodPost && r.URL.Path == "/desktop/api/install-runtime":
		if err := installRuntime(); err != nil {
			message(w, 503, "Windows could not open WSL installation")
			return
		}
		w.WriteHeader(http.StatusAccepted)
	case r.Method == http.MethodPost && r.URL.Path == "/desktop/api/restore":
		d.restore(w, r)
	case r.Method == http.MethodPost && r.URL.Path == "/desktop/api/exit":
		w.WriteHeader(http.StatusAccepted)
		d.closeOnce.Do(func() { close(d.quit) })
	case r.Method == http.MethodPost && r.URL.Path == "/desktop/enter":
		d.signIn(w)
	case strings.HasPrefix(r.URL.Path, "/desktop/"), strings.HasPrefix(r.URL.Path, "/internal/"),
		strings.HasPrefix(r.URL.Path, "/__desktop/") && r.URL.Path != "/__desktop/backup":
		message(w, http.StatusNotFound, "Route not found")
	default:
		d.proxy(w, r)
	}
}

func (d *desktop) asset(w http.ResponseWriter, name, contentType string) {
	content, _ := assets.ReadFile("ui/" + name)
	w.Header().Set("Content-Type", contentType)
	_, _ = w.Write(content)
}

func (d *desktop) status(w http.ResponseWriter) {
	d.mu.Lock()
	defer d.mu.Unlock()
	type connection struct {
		Service string `json:"service"`
		Kind    string `json:"kind"`
		URL     string `json:"url"`
	}
	configured := make([]connection, 0, len(d.config.Providers))
	for id, provider := range d.config.Providers {
		configured = append(configured, connection{id, provider.Kind, provider.URL})
	}
	writeJSON(w, 200, map[string]any{"stage": d.stage, "language": d.config.Language,
		"hardware": d.hardware, "limits": d.config.Limits, "recommended": recommended(d.hardware),
		"providers": configured})
}

func (d *desktop) updateSettings(language string, chosen limits, service string, p *provider, remove bool) (profile, error) {
	next := profile{Language: language, Limits: chosen, Providers: make(map[string]provider)}
	if (language != "en" && language != "zh") || !limitsValid(chosen, d.hardware) {
		return profile{}, errors.New("Invalid language or resource settings")
	}
	for k, v := range d.config.Providers {
		next.Providers[k] = v
	}
	if service == "" && p == nil && !remove {
		return next, nil
	}
	if !serviceName.MatchString(service) || service == "codex_chatgpt" {
		return profile{}, errors.New("Invalid connection ID")
	}
	if remove && p == nil {
		delete(next.Providers, service)
		return next, nil
	}
	if p == nil || p.Kind != "openai" && p.Kind != "openrouter" && p.Kind != "anthropic" {
		return profile{}, errors.New("Unsupported provider protocol")
	}
	endpoint, err := url.Parse(p.URL)
	if err != nil || endpoint.Scheme != "https" || endpoint.Hostname() == "" || endpoint.User != nil ||
		endpoint.Fragment != "" || endpoint.RawQuery != "" || len(p.URL) > 2048 {
		return profile{}, errors.New("Enter an HTTPS API base URL without credentials or query parameters")
	}
	if p.Key == "" {
		p.Key = next.Providers[service].Key
	}
	if len(p.Key) == 0 || len(p.Key) > 4096 || strings.ContainsAny(p.Key, "\r\n") {
		return profile{}, errors.New("Enter a valid API key")
	}
	next.Providers[service] = *p
	if len(next.Providers) > 32 {
		return profile{}, errors.New("At most 32 provider connections are supported")
	}
	return next, nil
}

func (d *desktop) settings(w http.ResponseWriter, r *http.Request) {
	var input struct {
		Language string    `json:"language"`
		Limits   limits    `json:"limits"`
		Service  string    `json:"service"`
		Provider *provider `json:"provider"`
		Remove   bool      `json:"remove"`
	}
	if !parseJSON(w, r, &input) {
		return
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.stopping || d.stage == "starting" || d.stage == "restoring" {
		message(w, http.StatusConflict, "Wait for the current runtime operation")
		return
	}
	next, err := d.updateSettings(input.Language, input.Limits, input.Service, input.Provider, input.Remove)
	if err != nil {
		message(w, 422, err.Error())
		return
	}
	if err := d.save(next); err != nil {
		message(w, 500, "Windows could not protect and save the settings")
		return
	}
	d.config = next
	w.WriteHeader(http.StatusNoContent)
}

func (d *desktop) active() (*guestSession, bool) {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.guest, d.stage == "ready" && d.guest != nil
}

func bridgeURL(guest *guestSession) *url.URL {
	return &url.URL{Scheme: "http", Host: fmt.Sprintf("127.0.0.1:%d", guest.port)}
}

func (d *desktop) signIn(w http.ResponseWriter) {
	guest, ready := d.active()
	if !ready {
		message(w, 503, "The competition runtime is not ready")
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	req, _ := http.NewRequestWithContext(ctx, http.MethodPost, bridgeURL(guest).String()+"/__desktop/sign-in", nil)
	req.Header.Set("Origin", d.origin)
	req.Header.Set("X-Arena-Desktop", guest.key)
	resp, err := loopbackTransport.RoundTrip(req)
	if err != nil {
		message(w, 503, "Could not open the local administration session")
		return
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		message(w, resp.StatusCode, "Could not open the local administration session")
		return
	}
	for _, cookie := range resp.Header.Values("Set-Cookie") {
		w.Header().Add("Set-Cookie", cookie)
	}
	w.Header().Set("Location", "/admin")
	w.WriteHeader(http.StatusSeeOther)
}

func (d *desktop) proxy(w http.ResponseWriter, r *http.Request) {
	guest, ready := d.active()
	if !ready {
		message(w, 503, "Start the local competition runtime first")
		return
	}
	dest := bridgeURL(guest)
	w.Header().Del("Content-Security-Policy")
	proxy := &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(dest)
			pr.Out.Host = r.Host
			pr.Out.Header.Set("X-Arena-Desktop", guest.key)
		},
		Transport: loopbackTransport,
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			message(w, 503, "Local competition runtime is unavailable")
		},
	}
	proxy.ServeHTTP(w, r)
}

func (d *desktop) transition(next string) {
	d.mu.Lock()
	d.stage = next
	d.mu.Unlock()
}

func (d *desktop) restart() {
	d.mu.Lock()
	if d.stage == "starting" || d.stage == "restoring" || d.stopping {
		d.mu.Unlock()
		return
	}
	d.stage = "starting"
	d.epoch++
	generation := d.epoch
	old := d.guest
	d.guest = nil
	config := d.config
	d.mu.Unlock()
	go func() {
		stopGuest(old)
		if err := d.ensureDistro(); err != nil {
			d.finishStart(generation, nil, err.Error())
			return
		}
		guest, err := d.startGuest(config, generation)
		if err != nil {
			d.finishStart(generation, nil, "guest-failed")
			return
		}
		d.finishStart(generation, guest, "ready")
	}()
}

func (d *desktop) finishStart(epoch uint64, guest *guestSession, stage string) {
	d.mu.Lock()
	stale := epoch != d.epoch || d.stopping
	if !stale {
		d.guest, d.stage = guest, stage
	}
	d.mu.Unlock()
	if stale {
		stopGuest(guest)
	}
}

func (d *desktop) ensureDistro() error {
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	if err := wsl(ctx, "--version").Run(); err != nil {
		return errors.New("wsl-required")
	}
	out, _ := wsl(ctx, "--list", "--quiet").Output()
	marker := filepath.Join(d.dir, "distro-managed")
	names := strings.Split(strings.ReplaceAll(decodeWSL(out), "\r", ""), "\n")
	for _, name := range names {
		if strings.TrimSpace(name) == distro {
			if _, err := os.Stat(marker); err != nil {
				return errors.New("distro-conflict")
			}
			return nil
		}
	}
	payload := filepath.Join(d.install, "runtime", "rootfs.tar.gz")
	if err := checkPayload(payload); err != nil {
		return errors.New("payload-invalid")
	}
	dir := filepath.Join(d.dir, "distro")
	if err := os.MkdirAll(dir, 0700); err != nil {
		return errors.New("import-failed")
	}
	importCtx, done := context.WithTimeout(context.Background(), 20*time.Minute)
	defer done()
	if err := wsl(importCtx, "--import", distro, dir, payload, "--version", "2").Run(); err != nil {
		return errors.New("import-failed")
	}
	if err := os.WriteFile(marker, []byte("AI Arena Desktop\n"), 0600); err != nil {
		return errors.New("import-failed")
	}
	return nil
}

func checkPayload(path string) error {
	sum, err := os.ReadFile(path + ".sha256")
	if err != nil {
		return err
	}
	fields := strings.Fields(string(sum))
	if len(fields) < 1 || len(fields[0]) != 64 {
		return errors.New("invalid checksum")
	}
	file, err := os.Open(path)
	if err != nil {
		return err
	}
	defer file.Close()
	h := sha256.New()
	if _, err := io.Copy(h, file); err != nil {
		return err
	}
	if hex.EncodeToString(h.Sum(nil)) != strings.ToLower(fields[0]) {
		return errors.New("payload checksum mismatch")
	}
	return nil
}

func (d *desktop) startGuest(config profile, generation uint64) (*guestSession, error) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return nil, err
	}
	port := listener.Addr().(*net.TCPAddr).Port
	_ = listener.Close()
	key, err := token()
	if err != nil {
		return nil, err
	}
	process := wsl(context.Background(), "-d", distro, "-u", "root", "--cd", guestRoot, "--exec",
		guestPython, "-m", "desktop.guest.supervisor")
	trace, err := os.OpenFile(filepath.Join(d.dir, "runtime.log"), os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0600)
	if err != nil {
		return nil, err
	}
	process.Stdout, process.Stderr = trace, trace
	stdin, err := process.StdinPipe()
	if err != nil {
		_ = trace.Close()
		return nil, err
	}
	if err := process.Start(); err != nil {
		_ = stdin.Close()
		_ = trace.Close()
		return nil, err
	}
	guest := &guestSession{key, port, process, stdin, make(chan struct{})}
	go func() {
		_ = process.Wait()
		_ = trace.Close()
		close(guest.done)
		d.mu.Lock()
		if d.guest == guest && d.epoch == generation && !d.stopping {
			d.stage, d.guest = "guest-failed", nil
		}
		d.mu.Unlock()
	}()
	boot := struct {
		limits
		Key       string              `json:"key"`
		Origin    string              `json:"origin"`
		Port      int                 `json:"port"`
		Providers map[string]provider `json:"providers"`
	}{config.Limits, key, d.origin, port, config.Providers}
	if err := json.NewEncoder(stdin).Encode(boot); err != nil {
		stopGuest(guest)
		return nil, err
	}
	deadline := time.Now().Add(4 * time.Minute)
	for time.Now().Before(deadline) {
		select {
		case <-guest.done:
			return nil, errors.New("guest exited during startup")
		default:
		}
		d.mu.Lock()
		cancelled := d.stopping || generation != d.epoch
		d.mu.Unlock()
		if cancelled {
			stopGuest(guest)
			return nil, errors.New("startup cancelled")
		}
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		req, _ := http.NewRequestWithContext(ctx, http.MethodGet, bridgeURL(guest).String()+"/healthz", nil)
		req.Header.Set("X-Arena-Desktop", key)
		resp, err := loopbackTransport.RoundTrip(req)
		if err == nil {
			raw, _ := io.ReadAll(io.LimitReader(resp.Body, 100))
			_ = resp.Body.Close()
			if resp.StatusCode == 200 && bytes.Contains(raw, []byte(`"status":"ok"`)) {
				cancel()
				return guest, nil
			}
		}
		cancel()
		time.Sleep(700 * time.Millisecond)
	}
	stopGuest(guest)
	return nil, errors.New("guest startup timed out")
}

func stopGuest(guest *guestSession) {
	if guest == nil {
		return
	}
	_ = guest.input.Close()
	select {
	case <-guest.done:
	case <-time.After(35 * time.Second):
		_ = guest.process.Process.Kill()
		ctx, done := context.WithTimeout(context.Background(), 15*time.Second)
		defer done()
		_ = wsl(ctx, "--terminate", distro).Run()
	}
}

func (d *desktop) restore(w http.ResponseWriter, r *http.Request) {
	guest, ready := d.active()
	if !ready {
		message(w, 503, "Start the competition runtime before restoring a backup")
		return
	}
	stream := bufio.NewReader(http.MaxBytesReader(w, r.Body, 1024*1024*1024))
	header, err := stream.Peek(5)
	if err != nil || !bytes.Equal(header, []byte("PGDMP")) {
		message(w, 422, "Choose a trusted PostgreSQL custom-format Arena backup")
		return
	}
	file, err := os.CreateTemp(d.dir, "restore-*.dump")
	if err != nil {
		message(w, 500, "Could not store the backup")
		return
	}
	defer os.Remove(file.Name())
	_, err = io.Copy(file, stream)
	if err = errors.Join(err, file.Close()); err != nil {
		message(w, 422, "Could not read the backup")
		return
	}
	d.mu.Lock()
	if d.stage != "ready" || d.guest != guest || d.stopping {
		d.mu.Unlock()
		message(w, 409, "Another runtime operation is active")
		return
	}
	d.stage, d.guest = "restoring", nil
	d.mu.Unlock()
	stopGuest(guest)
	input, err := os.Open(file.Name())
	if err != nil {
		d.transition("restore-failed")
		message(w, 500, "Could not open the backup")
		return
	}
	defer input.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Minute)
	defer cancel()
	cmd := wsl(ctx, "-d", distro, "-u", "root", "--cd", guestRoot, "--exec", guestPython, "-m", "desktop.guest.restore")
	cmd.Stdin = input
	if err = cmd.Run(); err != nil {
		d.transition("restore-failed")
		message(w, 422, "Restore failed. The original database was preserved unless the restore had already committed.")
		return
	}
	d.transition("restore-complete")
	w.WriteHeader(http.StatusNoContent)
}

func run() error {
	path, err := os.Executable()
	if err != nil {
		return err
	}
	dir := filepath.Join(platformDataDirectory(), "AI Arena Desktop")
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	lock, err := singleInstance()
	if err != nil {
		return err
	}
	defer lock()
	join, err := token()
	if err != nil {
		return err
	}
	cookie, err := token()
	if err != nil {
		return err
	}
	h := hardware{runtime.NumCPU(), memoryGiB()}
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	defer listener.Close()
	d := &desktop{dir: dir, install: filepath.Dir(path), origin: "http://" + listener.Addr().String(),
		join: join, cookie: cookie, hardware: h, stage: "stopped", quit: make(chan struct{})}
	if err := d.load(); err != nil {
		return err
	}
	server := &http.Server{Handler: http.HandlerFunc(d.serveHTTP), ReadHeaderTimeout: 5 * time.Second,
		IdleTimeout: 2 * time.Minute}
	serveErr := make(chan error, 1)
	go func() { serveErr <- server.Serve(listener) }()
	window, err := openWindow(d.origin + "/desktop/join/" + join)
	if err != nil {
		return err
	}
	if window != nil {
		go func() {
			_ = window.Wait()
			d.closeOnce.Do(func() { close(d.quit) })
		}()
	}
	if _, err := os.Stat(filepath.Join(d.dir, "settings.dpapi")); err == nil {
		d.restart()
	}
	select {
	case <-d.quit:
	case err := <-serveErr:
		if !errors.Is(err, http.ErrServerClosed) {
			log.Print("Local desktop HTTP server stopped")
		}
	}
	d.mu.Lock()
	d.stopping, d.epoch = true, d.epoch+1
	guest := d.guest
	d.guest = nil
	d.mu.Unlock()
	stopGuest(guest)
	return server.Close()
}

func selfTest() error {
	sample := []byte("AI Arena Desktop DPAPI test")
	encrypted, err := seal(sample)
	if err != nil || bytes.Equal(encrypted, sample) {
		return errors.New("DPAPI encryption failed")
	}
	plain, err := unseal(encrypted)
	if err != nil || !bytes.Equal(plain, sample) {
		return errors.New("DPAPI round-trip failed")
	}
	path, err := os.Executable()
	if err != nil {
		return err
	}
	return checkPayload(filepath.Join(filepath.Dir(path), "runtime", "rootfs.tar.gz"))
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "--self-test" {
		if selfTest() != nil {
			os.Exit(1)
		}
		return
	}
	if err := run(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		displayError(err.Error())
	}
}
