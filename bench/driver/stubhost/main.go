// Command stubhost is a host that costs nothing: it serves the Python
// fixture's manifest through vuka-engine, speaking host protocol v0 the way
// the Python SDK does, and answers mount, event and info with the Python
// pages' semantics, computed inline in Go, one call at a time (as the v0
// Python worker runs them). Against it the bench measures the engine and
// the protocol alone; the Python fixture adds the handlers' execution.
//
//	stubhost -engine vuka-engine -manifest manifest.json -addr 127.0.0.1:18310 -publish 127.0.0.1:18311
//
// -publish serves POST /publish?seq=N, which sends the engine
// publish {"topic": "feed", "data": {"id": N, "text": "~SN~"}} and answers
// once the engine replied: the fixtures' endpoint.
package main

import (
	"bufio"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"sync"
	"syscall"
	"time"
)

type frame struct {
	ID     int64           `json:"id"`
	Method string          `json:"method,omitempty"`
	Params json.RawMessage `json:"params,omitempty"`
	R      any             `json:"r,omitempty"`
	RRaw   json.RawMessage `json:"-"`
	Err    *protoErr       `json:"err,omitempty"`
}

type protoErr struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type conn struct {
	c       net.Conn
	r       *bufio.Reader
	wmu     sync.Mutex
	next    int64
	pmu     sync.Mutex
	pending map[int64]chan frame
}

func (c *conn) write(f frame) error {
	b, err := json.Marshal(f)
	if err != nil {
		return err
	}
	c.wmu.Lock()
	defer c.wmu.Unlock()
	var n [4]byte
	binary.BigEndian.PutUint32(n[:], uint32(len(b)))
	if _, err := c.c.Write(n[:]); err != nil {
		return err
	}
	_, err = c.c.Write(b)
	return err
}

func (c *conn) read() (frame, error) {
	var n [4]byte
	if _, err := io.ReadFull(c.r, n[:]); err != nil {
		return frame{}, err
	}
	b := make([]byte, binary.BigEndian.Uint32(n[:]))
	if _, err := io.ReadFull(c.r, b); err != nil {
		return frame{}, err
	}
	var raw struct {
		ID     int64           `json:"id"`
		Method string          `json:"method"`
		Params json.RawMessage `json:"params"`
		R      json.RawMessage `json:"r"`
		Err    *protoErr       `json:"err"`
	}
	if err := json.Unmarshal(b, &raw); err != nil {
		return frame{}, err
	}
	return frame{ID: raw.ID, Method: raw.Method, Params: raw.Params, RRaw: raw.R, Err: raw.Err}, nil
}

// call sends a request and waits for its reply.
func (c *conn) call(method string, params any, timeout time.Duration) (frame, error) {
	p, err := json.Marshal(params)
	if err != nil {
		return frame{}, err
	}
	ch := make(chan frame, 1)
	c.pmu.Lock()
	c.next++
	id := c.next
	c.pending[id] = ch
	c.pmu.Unlock()
	if err := c.write(frame{ID: id, Method: method, Params: p}); err != nil {
		return frame{}, err
	}
	select {
	case f := <-ch:
		if f.Err != nil {
			return f, fmt.Errorf("%s: %s: %s", method, f.Err.Code, f.Err.Message)
		}
		return f, nil
	case <-time.After(timeout):
		return frame{}, fmt.Errorf("%s: no reply in %s", method, timeout)
	}
}

type req struct {
	Component string         `json:"component"`
	State     map[string]any `json:"state"`
	Event     string         `json:"event"`
	Args      []any          `json:"args"`
	Data      any            `json:"data"`
}

// handle is the Python pages' semantics (bench/fixtures/python/pages).
func handle(method string, p req) (any, *protoErr) {
	st := map[string]any{}
	for k, v := range p.State {
		st[k] = v
	}
	comp := p.Component
	if comp == "CachedCounter" { // the counter, its mount kept by the engine's page cache
		comp = "Counter"
	}
	switch comp + "." + method {
	case "Counter.mount":
		if _, ok := st["count"]; !ok {
			st["count"] = 0
		}
		if _, ok := st["step"]; !ok {
			st["step"] = 5
		}
		return map[string]any{"state": st, "subscribe": []string{}}, nil
	case "Counter.event":
		switch p.Event {
		case "add":
			n, ok1 := num(st["count"])
			d, ok2 := 0.0, len(p.Args) == 1
			if ok2 {
				d, ok2 = num(p.Args[0])
			}
			if !ok1 || !ok2 {
				return nil, &protoErr{"handler_error", "add: bad argument"}
			}
			st["count"] = int64(n + d)
		case "reset":
			st["count"] = 0
		default:
			return nil, &protoErr{"unknown_event", p.Event}
		}
		return map[string]any{"state": st}, nil
	case "Feed.mount":
		if _, ok := st["items"]; !ok {
			st["items"] = []any{}
		}
		return map[string]any{"state": st, "subscribe": []string{"feed"}}, nil
	case "Feed.event":
		return map[string]any{"state": st}, nil
	case "Feed.info", "Counter.info":
		items, _ := st["items"].([]any)
		st["items"] = append([]any{p.Data}, items[:min(len(items), 19)]...)
		return map[string]any{"state": st}, nil
	}
	return nil, &protoErr{"unknown_component", p.Component}
}

func num(v any) (float64, bool) {
	switch n := v.(type) {
	case float64:
		return n, true
	case int:
		return float64(n), true
	case int64:
		return float64(n), true
	}
	return 0, false
}

// counts is the calls the engine made, by method; printed at exit as
// "host calls: {…}", as the Python fixture prints its own.
type counts struct {
	mu sync.Mutex
	n  map[string]int
}

func (c *counts) add(m string) {
	c.mu.Lock()
	c.n[m]++
	c.mu.Unlock()
}

var calls = counts{n: map[string]int{}}

func main() {
	engine := flag.String("engine", os.Getenv("VUKA_ENGINE_BIN"), "the vuka-engine binary")
	manifest := flag.String("manifest", "", "the component manifest (bench/fixtures/python/manifest.py)")
	addr := flag.String("addr", "127.0.0.1:18310", "where the engine serves")
	pubAddr := flag.String("publish", "127.0.0.1:18311", "the publish endpoint's address")
	flag.Parse()
	if *engine == "" || *manifest == "" {
		log.Fatal("stubhost: -engine and -manifest are required")
	}
	dir, err := os.MkdirTemp("", "stubhost")
	if err != nil {
		log.Fatal(err)
	}
	defer os.RemoveAll(dir)
	sock := filepath.Join(dir, "host.sock")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		log.Fatal(err)
	}
	cmd := exec.Command(*engine, "--host-sock", sock, "--manifest", *manifest, "--addr", *addr)
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Start(); err != nil {
		log.Fatal(err)
	}
	exited := make(chan error, 1)
	go func() { exited <- cmd.Wait() }()

	nc, err := ln.Accept()
	if err != nil {
		log.Fatal(err)
	}
	c := &conn{c: nc, r: bufio.NewReaderSize(nc, 1<<16), pending: map[int64]chan frame{}}
	go func() {
		for {
			f, err := c.read()
			if err != nil {
				if !errors.Is(err, io.EOF) {
					log.Printf("stubhost: read: %v", err)
				}
				return
			}
			if f.Method == "" {
				c.pmu.Lock()
				ch := c.pending[f.ID]
				delete(c.pending, f.ID)
				c.pmu.Unlock()
				if ch != nil {
					ch <- f
				}
				continue
			}
			calls.add(f.Method)
			out := frame{ID: f.ID}
			if f.Method == "unmount" {
				out.R = map[string]any{}
			} else {
				var p req
				if err := json.Unmarshal(f.Params, &p); err != nil {
					out.Err = &protoErr{"bad_params", err.Error()}
				} else {
					out.R, out.Err = handle(f.Method, p)
				}
			}
			if err := c.write(out); err != nil {
				log.Printf("stubhost: write: %v", err)
				return
			}
		}
	}()

	m, err := os.ReadFile(*manifest)
	if err != nil {
		log.Fatal(err)
	}
	ready, err := c.call("ready", map[string]json.RawMessage{"manifest": m}, 30*time.Second)
	if err != nil {
		log.Fatal(err)
	}
	var served struct{ Addr string }
	json.Unmarshal(ready.RRaw, &served)
	fmt.Printf("stubhost: serving on http://%s\n", served.Addr)

	mux := http.NewServeMux()
	mux.HandleFunc("POST /publish", func(w http.ResponseWriter, r *http.Request) {
		seq, err := strconv.ParseInt(r.URL.Query().Get("seq"), 10, 64)
		if err != nil {
			http.Error(w, "seq", http.StatusBadRequest)
			return
		}
		data := map[string]any{"id": seq, "text": fmt.Sprintf("~S%d~", seq)}
		if _, err := c.call("publish", map[string]any{"topic": "feed", "data": data}, 10*time.Second); err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		w.WriteHeader(http.StatusNoContent)
	})
	go func() { log.Fatal(http.ListenAndServe(*pubAddr, mux)) }()

	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM)
	select {
	case <-sig:
		calls.mu.Lock()
		b, _ := json.Marshal(calls.n)
		calls.mu.Unlock()
		fmt.Printf("host calls: %s\n", b)
		c.call("stop", map[string]any{}, 15*time.Second)
		select {
		case <-exited:
		case <-time.After(15 * time.Second):
			cmd.Process.Kill()
		}
	case err := <-exited:
		log.Fatalf("stubhost: the engine exited: %v", err)
	}
}
