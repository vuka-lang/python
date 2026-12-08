// Command driver is the benchmark's load driver: it speaks to a fixture as
// the browser's runtime does (GET the page for its join token, dial
// /_vuka/live, join v2, send events matched by ref) and to the fixture's
// publish endpoint. See ../BENCH.md.
//
//	driver run -name go -base http://127.0.0.1:18310 -publish http://127.0.0.1:18311 >> results.jsonl
//	driver table results.jsonl
//
// run measures one fixture once and prints one JSON object per row. Nothing
// in it is random: clients start at fixed offsets, rates and durations are
// fixed, and the scenarios run in a fixed order.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"html"
	"io"
	"net/http"
	"os"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/coder/websocket"
)

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: driver run|table …")
		os.Exit(2)
	}
	var err error
	switch os.Args[1] {
	case "run":
		err = cmdRun(os.Args[2:])
	case "table":
		err = cmdTable(os.Args[2:])
	case "http":
		err = cmdHTTP(os.Args[2:]) // http.go
	case "event":
		err = cmdEvent(os.Args[2:])
	case "parity":
		err = cmdParity(os.Args[2:]) // parity.go
	default:
		err = fmt.Errorf("unknown command %q", os.Args[1])
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "driver:", err)
		os.Exit(1)
	}
}

// Row is one measured row of one run.
type Row struct {
	Target string             `json:"target"`
	Run    int                `json:"run"`
	Row    string             `json:"row"`
	Order  int                `json:"order"`
	M      map[string]float64 `json:"m"`
}

const defaultHTTPWarm, defaultHTTPFor = time.Second, 5 * time.Second

// cmdEvent plays one event row per path: n pages of the path, each
// clicking its `.one` button rate times a second (eventRow's open loop),
// measured as "event <path> n=… @…/s". The writes bench (writes.sh) runs
// it against a host-handled and an engine-run page of the same event.
func cmdEvent(args []string) error {
	fs := flag.NewFlagSet("event", flag.ExitOnError)
	var o opts
	var n, rate int
	fs.StringVar(&o.name, "name", "", "the target's name in the results")
	fs.StringVar(&o.base, "base", "http://127.0.0.1:18310", "the fixture's origin")
	fs.IntVar(&o.run, "run", 1, "the run's number, recorded")
	fs.IntVar(&n, "n", 32, "live pages")
	fs.IntVar(&rate, "rate", 20, "clicks a second per page")
	fs.DurationVar(&o.evWarm, "event-warmup", 2*time.Second, "event warm-up")
	fs.DurationVar(&o.evDur, "event-for", 8*time.Second, "event measured time")
	fs.Parse(args)
	if o.name == "" {
		return errors.New("event: -name is required")
	}
	if fs.NArg() == 0 {
		return errors.New("event: paths to play, in order")
	}
	ctx := context.Background()
	order := 0
	for _, path := range fs.Args() {
		m, err := eventRowAt(ctx, o, n, rate, path)
		if err != nil {
			return fmt.Errorf("event %s: %w", path, err)
		}
		order++
		row := fmt.Sprintf("event %s n=%d @%d/s", path, n, rate)
		b, _ := json.Marshal(Row{Target: o.name, Run: o.run, Row: row, Order: order, M: m})
		fmt.Println(string(b))
		fmt.Fprintf(os.Stderr, "  %-12s %-34s %s\n", o.name, row, fmtM(m))
	}
	return nil
}

type opts struct {
	name, base, publish string
	run                 int
	maxConns            int
	httpC               int
	httpWarm, httpDur   time.Duration
	evWarm, evDur       time.Duration
	fanK                int
	pubN                int
	httpPath            string
}

func cmdRun(args []string) error {
	fs := flag.NewFlagSet("run", flag.ExitOnError)
	var o opts
	fs.StringVar(&o.name, "name", "", "the target's name in the results (go, engine-stub, python)")
	fs.StringVar(&o.base, "base", "http://127.0.0.1:18310", "the fixture's origin")
	fs.StringVar(&o.publish, "publish", "http://127.0.0.1:18311", "the fixture's publish endpoint's origin")
	fs.IntVar(&o.run, "run", 1, "the run's number, recorded")
	fs.IntVar(&o.maxConns, "max-conns", 100, "rows needing more live sockets than this are skipped (vuka-engine keeps web's 100-per-address cap)")
	fs.IntVar(&o.httpC, "c", 32, "HTTP concurrency")
	fs.DurationVar(&o.httpWarm, "http-warmup", defaultHTTPWarm, "HTTP warm-up")
	fs.DurationVar(&o.httpDur, "http-for", defaultHTTPFor, "HTTP measured time")
	fs.DurationVar(&o.evWarm, "event-warmup", 2*time.Second, "event warm-up")
	fs.DurationVar(&o.evDur, "event-for", 8*time.Second, "event measured time")
	fs.IntVar(&o.fanK, "fanout-publishes", 30, "publishes per fan-out row, one at a time")
	fs.IntVar(&o.pubN, "pubrate-publishes", 500, "publishes per publish-rate row, back to back")
	fs.StringVar(&o.httpPath, "http-path", "", "run only the HTTP row, GETting this path (the processes row: /work)")
	fs.Parse(args)
	if o.name == "" {
		return errors.New("run: -name is required")
	}
	ctx := context.Background()
	order := 0
	emit := func(row string, m map[string]float64) {
		order++
		b, _ := json.Marshal(Row{Target: o.name, Run: o.run, Row: row, Order: order, M: m})
		fmt.Println(string(b))
		fmt.Fprintf(os.Stderr, "  %-12s %-28s %s\n", o.name, row, fmtM(m))
	}
	if o.httpPath != "" {
		m, err := httpRow(ctx, o, o.httpPath)
		if err != nil {
			return fmt.Errorf("http %s: %w", o.httpPath, err)
		}
		emit(fmt.Sprintf("http %s c=%d", o.httpPath, o.httpC), m)
		return nil
	}

	for _, ev := range []struct{ n, rate int }{{50, 10}, {100, 20}, {100, 100}} {
		if ev.n > o.maxConns {
			continue
		}
		m, err := eventRow(ctx, o, ev.n, ev.rate)
		if err != nil {
			return fmt.Errorf("events n=%d: %w", ev.n, err)
		}
		emit(fmt.Sprintf("event n=%d @%d/s", ev.n, ev.rate), m)
	}
	for _, subs := range []int{10, 100, 1000} {
		if subs > o.maxConns {
			continue
		}
		fan, rate, err := broadcastRows(ctx, o, subs)
		if err != nil {
			return fmt.Errorf("fanout m=%d: %w", subs, err)
		}
		emit(fmt.Sprintf("fanout m=%d", subs), fan)
		emit(fmt.Sprintf("pubrate m=%d", subs), rate)
	}
	// HTTP last: every GET parks a session until its join times out, and
	// on the engine expiring ones reach the host as unmounts. The cached
	// counter (/cached: the same page, its mount kept by the engine's page
	// cache, vuka-lang/web#202; a Go page renders it as it renders /) goes
	// first, so the uncached row's conditions are what they were.
	m, err := httpRow(ctx, o, "/cached?step=5")
	if err != nil {
		return fmt.Errorf("http cached: %w", err)
	}
	emit(fmt.Sprintf("http cached c=%d", o.httpC), m)
	m, err = httpRow(ctx, o, "/?step=5")
	if err != nil {
		return fmt.Errorf("http: %w", err)
	}
	emit(fmt.Sprintf("http c=%d", o.httpC), m)
	return nil
}

func fmtM(m map[string]float64) string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var b strings.Builder
	for _, k := range keys {
		fmt.Fprintf(&b, "%s=%.4g ", k, m[k])
	}
	return b.String()
}

var httpc = &http.Client{
	Transport: &http.Transport{MaxIdleConns: 1024, MaxIdleConnsPerHost: 1024, DisableCompression: true},
	Timeout:   30 * time.Second,
}

// ---- 1. HTTP render ----

func httpRow(ctx context.Context, o opts, path string) (map[string]float64, error) {
	url := o.base + path
	var errs, bytes atomic.Int64
	measuring := atomic.Bool{}
	lats := make([][]time.Duration, o.httpC)
	stop := time.Now().Add(o.httpWarm + o.httpDur)
	go func() { time.Sleep(o.httpWarm); measuring.Store(true) }()
	var start time.Time
	var startOnce sync.Once
	var wg sync.WaitGroup
	for i := range o.httpC {
		wg.Go(func() {
			for time.Now().Before(stop) {
				t := time.Now()
				resp, err := httpc.Get(url)
				var n int64
				if err == nil {
					n, err = io.Copy(io.Discard, resp.Body)
					resp.Body.Close()
					if err == nil && resp.StatusCode != 200 {
						err = fmt.Errorf("status %d", resp.StatusCode)
					}
				}
				if !measuring.Load() {
					continue
				}
				startOnce.Do(func() { start = t })
				if err != nil {
					errs.Add(1)
					continue
				}
				bytes.Store(n)
				lats[i] = append(lats[i], time.Since(t))
			}
		})
	}
	wg.Wait()
	elapsed := time.Since(start)
	all := slices.Concat(lats...)
	if len(all) == 0 {
		return nil, fmt.Errorf("no response (%d errors)", errs.Load())
	}
	return map[string]float64{
		"req_s":  float64(len(all)) / elapsed.Seconds(),
		"p50_ms": ms(pct(all, .50)),
		"p99_ms": ms(pct(all, .99)),
		"errors": float64(errs.Load()),
		"bytes":  float64(bytes.Load()),
	}, nil
}

// ---- live sockets ----

var (
	tokenRe = regexp.MustCompile(`data-vk-token="([^"]+)"`)
	oneRe   = regexp.MustCompile(`<button class="one" data-vk-js-click="([^"]+)"`)
	seqRe   = regexp.MustCompile(`~S(\d+)~`)
)

type live struct {
	ws     *websocket.Conn
	target string
	args   json.RawMessage
}

// join loads path and joins its page, as the runtime does.
func join(ctx context.Context, base, path string, button bool) (*live, error) {
	resp, err := httpc.Get(base + path)
	if err != nil {
		return nil, err
	}
	body, err := io.ReadAll(resp.Body)
	resp.Body.Close()
	if err != nil {
		return nil, err
	}
	if resp.StatusCode != 200 {
		return nil, fmt.Errorf("GET %s: %d", path, resp.StatusCode)
	}
	tok := tokenRe.FindSubmatch(body)
	if tok == nil {
		return nil, fmt.Errorf("GET %s: no data-vk-token", path)
	}
	l := &live{}
	if button {
		// [["push",{"h":"c1:…","args":[1]}]]: the +1 button's push command
		m := oneRe.FindSubmatch(body)
		if m == nil {
			return nil, fmt.Errorf("GET %s: no +1 button", path)
		}
		var cmds [][]json.RawMessage
		if err := json.Unmarshal([]byte(html.UnescapeString(string(m[1]))), &cmds); err != nil || len(cmds) != 1 || len(cmds[0]) != 2 {
			return nil, fmt.Errorf("the +1 button's command: %s", m[1])
		}
		var push struct {
			H    string          `json:"h"`
			Args json.RawMessage `json:"args"`
		}
		if err := json.Unmarshal(cmds[0][1], &push); err != nil {
			return nil, err
		}
		l.target, l.args = push.H, push.Args
	}
	ws := "ws" + strings.TrimPrefix(base, "http") + "/_vuka/live?t=" + string(tok[1])
	dctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	c, _, err := websocket.Dial(dctx, ws, &websocket.DialOptions{HTTPClient: httpc, HTTPHeader: http.Header{"Origin": {base}}})
	if err != nil {
		return nil, fmt.Errorf("dial: %w", err)
	}
	c.SetReadLimit(1 << 24)
	if err := c.Write(dctx, websocket.MessageText, []byte(`{"type":"join","ref":1,"v":2}`)); err != nil {
		c.CloseNow()
		return nil, err
	}
	_, b, err := c.Read(dctx)
	if err != nil {
		c.CloseNow()
		return nil, fmt.Errorf("join: %w", err)
	}
	var rep reply
	json.Unmarshal(b, &rep)
	if rep.Type != "render" {
		c.CloseNow()
		return nil, fmt.Errorf("join answered %s", b)
	}
	l.ws = c
	return l, nil
}

type reply struct {
	Type  string `json:"type"`
	Ref   int    `json:"ref"`
	Error string `json:"error"`
}

func joinAll(ctx context.Context, o opts, n int, path string, button bool) ([]*live, error) {
	ls := make([]*live, n)
	errs := make([]error, n)
	var wg sync.WaitGroup
	sem := make(chan struct{}, 16)
	for i := range n {
		wg.Go(func() {
			sem <- struct{}{}
			defer func() { <-sem }()
			ls[i], errs[i] = join(ctx, o.base, path, button)
		})
	}
	wg.Wait()
	if err := errors.Join(errs...); err != nil {
		closeAll(ls)
		return nil, err
	}
	return ls, nil
}

func closeAll(ls []*live) {
	for _, l := range ls {
		if l != nil {
			l.ws.Close(websocket.StatusNormalClosure, "")
		}
	}
}

// ---- 2. event round trip ----

// eventRow: n counter pages, each clicking +1 rate times a second, client
// i first at i/n of the period. Open loop: a click goes at its time whether
// or not the last one was answered, so a server falling behind shows as
// latency. Latency is send → the reply carrying the same ref.
func eventRow(ctx context.Context, o opts, n, rate int) (map[string]float64, error) {
	return eventRowAt(ctx, o, n, rate, "/?step=5")
}

func eventRowAt(ctx context.Context, o opts, n, rate int, path string) (map[string]float64, error) {
	ls, err := joinAll(ctx, o, n, path, true)
	if err != nil {
		return nil, err
	}
	defer closeAll(ls)
	period := time.Second / time.Duration(rate)
	begin := time.Now().Add(100 * time.Millisecond)
	measureFrom := begin.Add(o.evWarm)
	end := measureFrom.Add(o.evDur)
	lats := make([][]time.Duration, n)
	var errs, lost atomic.Int64
	var wg sync.WaitGroup
	for i, l := range ls {
		wg.Go(func() {
			var mu sync.Mutex
			sent := map[int]time.Time{}
			done := make(chan struct{})
			go func() {
				defer close(done)
				for {
					_, b, err := l.ws.Read(ctx)
					if err != nil {
						return
					}
					got := time.Now()
					var r reply
					if json.Unmarshal(b, &r) != nil || r.Ref == 0 {
						continue
					}
					mu.Lock()
					t, ok := sent[r.Ref]
					delete(sent, r.Ref)
					mu.Unlock()
					if !ok {
						continue
					}
					if r.Error != "" || r.Type == "error" {
						errs.Add(1)
					} else if !t.Before(measureFrom) && t.Before(end) {
						lats[i] = append(lats[i], got.Sub(t))
					}
				}
			}()
			ref := 1
			at := begin.Add(period * time.Duration(i) / time.Duration(n))
			for at.Before(end) {
				time.Sleep(time.Until(at))
				ref++
				msg := fmt.Sprintf(`{"type":"event","ref":%d,"target":%q,"event":"click","args":%s}`, ref, l.target, l.args)
				mu.Lock()
				sent[ref] = time.Now()
				mu.Unlock()
				if err := l.ws.Write(ctx, websocket.MessageText, []byte(msg)); err != nil {
					errs.Add(1)
					return
				}
				at = at.Add(period)
			}
			// the replies still due, for up to 10s
			for wait := time.Now().Add(10 * time.Second); time.Now().Before(wait); time.Sleep(5 * time.Millisecond) {
				mu.Lock()
				left := len(sent)
				mu.Unlock()
				if left == 0 {
					break
				}
			}
			mu.Lock()
			lost.Add(int64(len(sent)))
			mu.Unlock()
			l.ws.CloseNow()
			<-done
		})
	}
	wg.Wait()
	all := slices.Concat(lats...)
	if len(all) == 0 {
		return nil, fmt.Errorf("no replies (%d errors, %d lost)", errs.Load(), lost.Load())
	}
	return map[string]float64{
		"events_s": float64(len(all)) / o.evDur.Seconds(),
		"p50_ms":   ms(pct(all, .50)),
		"p99_ms":   ms(pct(all, .99)),
		"errors":   float64(errs.Load()),
		"lost":     float64(lost.Load()),
	}, nil
}

// ---- 3. broadcast fan-out ----

// tracker records when each subscriber first shows each sequence number.
type tracker struct {
	mu    sync.Mutex
	subs  int
	seen  map[int64]int
	first map[int64]time.Time
	last  map[int64]time.Time
	all   map[int64]chan struct{}
}

func newTracker(subs int) *tracker {
	return &tracker{subs: subs, seen: map[int64]int{}, first: map[int64]time.Time{}, last: map[int64]time.Time{}, all: map[int64]chan struct{}{}}
}

func (t *tracker) wait(seq int64) chan struct{} {
	t.mu.Lock()
	defer t.mu.Unlock()
	ch := t.all[seq]
	if ch == nil {
		ch = make(chan struct{})
		t.all[seq] = ch
	}
	return ch
}

// arrived: a subscriber's highest shown sequence moved from old to now.
func (t *tracker) arrived(old, now int64, at time.Time) {
	t.mu.Lock()
	defer t.mu.Unlock()
	for s := old + 1; s <= now; s++ {
		t.seen[s]++
		if t.seen[s] == 1 {
			t.first[s] = at
		}
		if t.seen[s] == t.subs {
			t.last[s] = at
			if ch := t.all[s]; ch != nil {
				close(ch)
			} else {
				ch = make(chan struct{})
				close(ch)
				t.all[s] = ch
			}
		}
	}
}

// broadcastRows: m feed pages; fanK publishes one at a time (each waiting
// for every page to show it, then 50ms apart), timed from the publish
// request to the first and the last page showing it; then pubN publishes
// back to back, timed from the first request to the last page showing the
// last one.
func broadcastRows(ctx context.Context, o opts, m int) (fan, rate map[string]float64, err error) {
	ls, err := joinAll(ctx, o, m, "/feed", false)
	if err != nil {
		return nil, nil, err
	}
	defer closeAll(ls)
	tr := newTracker(m)
	rctx, cancel := context.WithCancel(ctx)
	defer cancel()
	var frames, frameBytes atomic.Int64
	for _, l := range ls {
		go func() {
			var high int64
			for {
				_, b, err := l.ws.Read(rctx)
				if err != nil {
					return
				}
				at := time.Now()
				frames.Add(1)
				frameBytes.Add(int64(len(b)))
				top := high
				for _, mm := range seqRe.FindAllSubmatch(b, -1) {
					if s, _ := strconv.ParseInt(string(mm[1]), 10, 64); s > top {
						top = s
					}
				}
				if top > high {
					tr.arrived(high, top, at)
					high = top
				}
			}
		}()
	}
	publish := func(seq int64) error {
		resp, err := httpc.Post(o.publish+"/publish?seq="+strconv.FormatInt(seq, 10), "", nil)
		if err != nil {
			return err
		}
		io.Copy(io.Discard, resp.Body)
		resp.Body.Close()
		if resp.StatusCode/100 != 2 {
			return fmt.Errorf("publish: %d", resp.StatusCode)
		}
		return nil
	}

	var seq int64
	var toFirst, toLast []time.Duration
	f0 := frames.Load()
	for range o.fanK {
		seq++
		ch := tr.wait(seq)
		t0 := time.Now()
		if err := publish(seq); err != nil {
			return nil, nil, err
		}
		select {
		case <-ch:
		case <-time.After(30 * time.Second):
			return nil, nil, fmt.Errorf("publish %d: not every page showed it in 30s", seq)
		}
		tr.mu.Lock()
		toFirst = append(toFirst, tr.first[seq].Sub(t0))
		toLast = append(toLast, tr.last[seq].Sub(t0))
		tr.mu.Unlock()
		time.Sleep(50 * time.Millisecond)
	}
	fan = map[string]float64{
		"to_last_p50_ms":  ms(pct(toLast, .5)),
		"to_last_max_ms":  ms(pct(toLast, 1)),
		"to_first_p50_ms": ms(pct(toFirst, .5)),
		"frames_per_sub":  float64(frames.Load()-f0) / float64(o.fanK*m),
	}

	time.Sleep(200 * time.Millisecond)
	f1, b1 := frames.Load(), frameBytes.Load()
	lastSeq := seq + int64(o.pubN)
	ch := tr.wait(lastSeq)
	t0 := time.Now()
	for range o.pubN {
		seq++
		if err := publish(seq); err != nil {
			return nil, nil, err
		}
	}
	sent := time.Since(t0)
	select {
	case <-ch:
	case <-time.After(120 * time.Second):
		return nil, nil, fmt.Errorf("pubrate: the last publish didn't reach every page in 120s")
	}
	tr.mu.Lock()
	all := tr.last[lastSeq].Sub(t0)
	tr.mu.Unlock()
	rate = map[string]float64{
		"pubs_s":         float64(o.pubN) / all.Seconds(),
		"accepted_s":     float64(o.pubN) / sent.Seconds(),
		"frames_per_sub": float64(frames.Load()-f1) / float64(m),
		"kb_per_sub":     float64(frameBytes.Load()-b1) / float64(m) / 1024,
	}
	return fan, rate, nil
}

// ---- stats ----

func pct(d []time.Duration, p float64) time.Duration {
	if len(d) == 0 {
		return 0
	}
	s := slices.Clone(d)
	slices.Sort(s)
	i := int(p*float64(len(s))+0.5) - 1
	return s[max(0, min(i, len(s)-1))]
}

func ms(d time.Duration) float64 { return float64(d) / 1e6 }

// ---- table ----

// cmdTable reads run's rows and prints, per row and target, the median of
// each measure over the runs and its spread: the range of the middle three
// runs over the median (RENDER_BENCH.md's), for the row's headline measure.
func cmdTable(args []string) error {
	var rows []Row
	for _, p := range args {
		f, err := os.Open(p)
		if err != nil {
			return err
		}
		sc := bufio.NewScanner(f)
		for sc.Scan() {
			var r Row
			if json.Unmarshal(sc.Bytes(), &r) == nil && r.Target != "" {
				rows = append(rows, r)
			}
		}
		f.Close()
	}
	type key struct{ row, target string }
	byKey := map[key][]Row{}
	var rowNames, targets []string
	order := map[string]int{}
	for _, r := range rows {
		k := key{r.Row, r.Target}
		if _, ok := order[r.Row]; !ok {
			order[r.Row] = r.Order
			rowNames = append(rowNames, r.Row)
		}
		if !slices.Contains(targets, r.Target) {
			targets = append(targets, r.Target)
		}
		byKey[k] = append(byKey[k], r)
	}
	sort.SliceStable(rowNames, func(i, j int) bool { return order[rowNames[i]] < order[rowNames[j]] })

	cols := map[string][]string{
		"http":    {"req_s", "p50_ms", "p99_ms"},
		"event":   {"p50_ms", "p99_ms", "events_s"},
		"fanout":  {"to_last_p50_ms", "to_last_max_ms", "to_first_p50_ms"},
		"pubrate": {"pubs_s", "accepted_s", "frames_per_sub"},
	}
	fmt.Println("| row | target | runs | measures (median of runs) | spread |")
	fmt.Println("|---|---|---:|---|---:|")
	for _, rn := range rowNames {
		kind := strings.Fields(rn)[0]
		for _, t := range targets {
			rs := byKey[key{rn, t}]
			if len(rs) == 0 {
				continue
			}
			var parts []string
			for _, c := range cols[kind] {
				parts = append(parts, fmt.Sprintf("%s %s", c, num(median(rs, c))))
			}
			fmt.Printf("| %s | %s | %d | %s | %s |\n", rn, t, len(rs), strings.Join(parts, " · "), spread(rs, cols[kind][0]))
		}
	}
	return nil
}

func values(rs []Row, c string) []float64 {
	v := make([]float64, 0, len(rs))
	for _, r := range rs {
		v = append(v, r.M[c])
	}
	slices.Sort(v)
	return v
}

func median(rs []Row, c string) float64 {
	v := values(rs, c)
	if len(v)%2 == 1 {
		return v[len(v)/2]
	}
	return (v[len(v)/2-1] + v[len(v)/2]) / 2
}

func spread(rs []Row, c string) string {
	v := values(rs, c)
	if len(v) < 3 {
		return "—"
	}
	lo := (len(v) - 3) / 2
	med := median(rs, c)
	if med == 0 {
		return "—"
	}
	return fmt.Sprintf("%.1f%%", 100*(v[lo+2]-v[lo])/med)
}

func num(f float64) string {
	switch {
	case f >= 1000:
		return strconv.FormatFloat(f, 'f', 0, 64)
	case f >= 10:
		return strconv.FormatFloat(f, 'f', 1, 64)
	}
	return strconv.FormatFloat(f, 'f', 2, 64)
}
