package ipnlocal

import (
	"bytes"
	"context"
	"crypto/tls"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"net/url"
	"strings"
	"sync"
	"testing"
	"time"

	"tailscale.com/ipn"
)

const dummyKey = "not-a-real-kavita-key"

type capture struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (c *capture) Write(p []byte) (int, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.buf.Write(p)
}

func (c *capture) String() string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.buf.String()
}

func TestKavitaKeyNotLogged(t *testing.T) {
	logs := &capture{}
	log.SetOutput(logs)
	defer log.SetOutput(nil)

	kavita := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/slow") {
			time.Sleep(2 * time.Second)
		}
		http.Error(w, "Unauthorized", http.StatusUnauthorized)
	}))
	defer kavita.Close()

	closed, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	down := "http://" + closed.Addr().String()
	closed.Close()

	cases := []struct {
		name, method, target, path string
		cancel                     bool
		want                       int
	}{
		{"opds up", "GET", kavita.URL, "/api/opds/" + dummyKey, false, 401},
		{"koreader auth up", "GET", kavita.URL, "/api/koreader/" + dummyKey + "/users/auth", false, 401},
		{"koreader push up", "PUT", kavita.URL, "/api/koreader/" + dummyKey + "/syncs/progress", false, 401},
		{"opds down", "GET", down, "/api/opds/" + dummyKey, false, 502},
		{"koreader pull down", "GET", down, "/api/koreader/" + dummyKey + "/syncs/progress/abc", false, 502},
		{"query key down", "GET", down, "/api/series?apiKey=" + dummyKey, false, 502},
		{"client gone", "GET", kavita.URL, "/api/opds/" + dummyKey + "/slow", true, 0},
	}
	for _, tt := range cases {
		t.Run(tt.name, func(t *testing.T) {
			b := newTestBackend(t)
			b.logf = func(format string, args ...any) { fmt.Fprintf(logs, format+"\n", args...) }
			conf := &ipn.ServeConfig{Web: map[ipn.HostPort]*ipn.WebServerConfig{
				"kavita.example.ts.net:443": {Handlers: map[string]*ipn.HTTPHandler{"/": {Proxy: tt.target}}},
			}}
			if err := b.SetServeConfig(conf, ""); err != nil {
				t.Fatal(err)
			}
			u, err := url.ParseRequestURI(tt.path)
			if err != nil {
				t.Fatal(err)
			}
			req := &http.Request{Method: tt.method, URL: u, RequestURI: tt.path, Header: http.Header{},
				Body: http.NoBody, TLS: &tls.ConnectionState{ServerName: "kavita.example.ts.net"}}
			ctx := context.Background()
			if tt.cancel {
				var cancel context.CancelFunc
				ctx, cancel = context.WithTimeout(ctx, 200*time.Millisecond)
				defer cancel()
			}
			req = req.WithContext(serveHTTPContextKey.WithValue(ctx, &serveHTTPContext{
				DestPort: 443, SrcAddr: netip.MustParseAddrPort("100.64.0.9:1234")}))
			w := httptest.NewRecorder()
			b.serveWebHandler(w, req)
			if tt.want != 0 && w.Code != tt.want {
				t.Fatalf("status %d, want %d", w.Code, tt.want)
			}
		})
	}

	got := logs.String()
	t.Logf("captured %d bytes of tailscaled and std logs:\n%s", len(got), got)
	if !strings.Contains(got, "proxy error") {
		t.Fatal("the failed requests logged nothing, so this test did not see the error path")
	}
	if strings.Contains(got, dummyKey) {
		t.Fatal("the key reached a log")
	}
}
