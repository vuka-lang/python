// Command fixture is the benchmark's Go fixture: the Python fixture's two
// pages as a vuka-lang/web app. VUKA_ADDR is where it serves (default
// 127.0.0.1:18100); BENCH_PUBLISH (default 127.0.0.1:18101) serves
// POST /publish?seq=N, which broadcasts {"id": N, "text": "~SN~"} on "feed"
// and answers once app.Broadcast returned — the Python fixture's endpoint.
package main

import (
	"context"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"github.com/vuka-lang/web/v2"

	"github.com/vuka-lang/python/bench/fixtures/go/feed"
	"github.com/vuka-lang/python/bench/fixtures/go/pages"
)

func env(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	// The engine keeps web's default caps (100 sockets per address); lifting
	// them here only matters to the Go-only rows above 100 subscribers.
	app := web.New(pages.Routes(), web.LiveMaxConns(0), web.LiveMaxConnsPerIP(0))
	if err := app.Start(ctx); err != nil {
		log.Fatal(err)
	}
	ln, err := net.Listen("tcp", env("VUKA_ADDR", "127.0.0.1:18100"))
	if err != nil {
		log.Fatal(err)
	}
	pub := http.NewServeMux()
	pub.HandleFunc("POST /publish", func(w http.ResponseWriter, r *http.Request) {
		seq, err := strconv.ParseInt(r.URL.Query().Get("seq"), 10, 64)
		if err != nil {
			http.Error(w, "seq", http.StatusBadRequest)
			return
		}
		if err := app.Broadcast(r.Context(), feed.Topic, feed.Item{ID: seq, Text: fmt.Sprintf("~S%d~", seq)}); err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		w.WriteHeader(http.StatusNoContent)
	})
	go func() { log.Fatal(http.ListenAndServe(env("BENCH_PUBLISH", "127.0.0.1:18101"), pub)) }()
	srv := &http.Server{Handler: app.Handler(), ReadHeaderTimeout: 10 * time.Second}
	go srv.Serve(ln)
	fmt.Printf("fixture: serving on http://%s\n", ln.Addr())
	<-ctx.Done()
	sctx, done := context.WithTimeout(context.Background(), 5*time.Second)
	defer done()
	srv.Shutdown(sctx)
	app.Stop(sctx)
}
