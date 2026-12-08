package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"html"
	"io"
	"net/http"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/coder/websocket"
)

// cmdParity is the twin of vuka's embed/parity_bench_test.go: the same
// cases, played through the real engine and socket, one client at a time,
// so a row is what one page costs. Counter and table pages as the fixtures
// serve them (/ and /table); rows:
//
//	counter click   p50/p95 of click → reply, the patch's bytes
//	table title     the 1000-row table's title changing (guarded in full vuka)
//	table cell      one cell changing
//	table join      the page's HTML bytes, the join's render bytes and time
//	memory counter  resident bytes a joined counter page adds, over every process of -pid's tree
//	memory table    the same for the 1000-row page
//	memory shared   the same for a page whose nav and props are the same on every page
//	fanout m=100    a broadcast to 100 pages: first and last page
func cmdParity(args []string) error {
	fs := flag.NewFlagSet("parity", flag.ExitOnError)
	var o opts
	fs.StringVar(&o.name, "name", "", "the target's name in the results")
	fs.StringVar(&o.base, "base", "http://127.0.0.1:18310", "the fixture's origin")
	fs.StringVar(&o.publish, "publish", "http://127.0.0.1:18311", "the fixture's publish endpoint's origin")
	fs.IntVar(&o.run, "run", 1, "the run's number, recorded")
	clicks := fs.Int("clicks", 1000, "measured clicks per latency row")
	pid := fs.Int("pid", 0, "the server's process: its tree's resident memory is the memory rows' (0: skip them)")
	sessions := fs.Int("sessions", 100, "pages joined for the memory rows")
	fs.IntVar(&o.fanK, "fanout-publishes", 30, "publishes per fan-out row")
	fs.Parse(args)
	if o.name == "" {
		return errors.New("parity: -name is required")
	}
	ctx := context.Background()
	order := 0
	emit := func(row string, m map[string]float64) {
		order++
		m["load1"] = load1() // timings taken under load aren't valid: every row records it
		b, _ := json.Marshal(Row{Target: o.name, Run: o.run, Row: row, Order: order, M: m})
		fmt.Println(string(b))
		fmt.Fprintf(os.Stderr, "  %-12s %-20s %s\n", o.name, row, fmtM(m))
	}

	for _, c := range []struct {
		row, path string
		pick      func(p *parityPage) (string, json.RawMessage)
	}{
		{"counter click", "/", func(p *parityPage) (string, json.RawMessage) { return p.oneButton() }},
		{"table title", "/table", func(p *parityPage) (string, json.RawMessage) { return p.title() }},
		{"table cell", "/table", nil},
	} {
		pg, err := openParity(ctx, o.base, c.path)
		if err != nil {
			return fmt.Errorf("%s: %w", c.row, err)
		}
		next := func(i int) (string, json.RawMessage) { return c.pick(pg) }
		if c.pick == nil {
			next = func(i int) (string, json.RawMessage) { return pg.cell(i * 37 % 1000) }
		}
		m, err := pg.clicks(ctx, *clicks, next)
		pg.ws.CloseNow()
		if err != nil {
			return fmt.Errorf("%s: %w", c.row, err)
		}
		emit(c.row, m)
	}

	pg, err := openParity(ctx, o.base, "/table")
	if err != nil {
		return err
	}
	pg.ws.CloseNow()
	emit("table join", map[string]float64{"html_bytes": float64(pg.htmlBytes), "join_bytes": float64(pg.joinBytes), "join_ms": ms(pg.joinTime)})

	if *pid != 0 {
		for _, c := range []struct{ row, path string }{{"memory counter", "/"}, {"memory table", "/table"}, {"memory shared", "/shared"}} {
			m, err := memoryRow(ctx, o, *pid, *sessions, c.path)
			if err != nil {
				return fmt.Errorf("%s: %w", c.row, err)
			}
			emit(c.row, m)
		}
	}

	fan, _, err := broadcastRows(ctx, o, 100)
	if err != nil {
		return fmt.Errorf("fanout: %w", err)
	}
	emit("fanout m=100", fan)
	return nil
}

type parityPage struct {
	ws        *websocket.Conn
	html      string
	htmlBytes int
	joinBytes int
	joinTime  time.Duration
	ref       int
}

var (
	buttonRe = regexp.MustCompile(`<button[^>]*>`)
	h1Re     = regexp.MustCompile(`<h1[^>]*>`)
	onRe     = regexp.MustCompile(`data-vk-on-click="([^"]+)"`)
	jsRe     = regexp.MustCompile(`data-vk-js-click="([^"]+)"`)
)

func openParity(ctx context.Context, base, path string) (*parityPage, error) {
	resp, err := httpc.Get(base + path)
	if err != nil {
		return nil, err
	}
	body, err := io.ReadAll(resp.Body)
	resp.Body.Close()
	if err != nil || resp.StatusCode != 200 {
		return nil, fmt.Errorf("GET %s: %d %v", path, resp.StatusCode, err)
	}
	tok := tokenRe.FindSubmatch(body)
	if tok == nil {
		return nil, fmt.Errorf("GET %s: no data-vk-token", path)
	}
	ws := "ws" + strings.TrimPrefix(base, "http") + "/_vuka/live?t=" + string(tok[1])
	dctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	c, _, err := websocket.Dial(dctx, ws, &websocket.DialOptions{HTTPClient: httpc, HTTPHeader: http.Header{"Origin": {base}}})
	if err != nil {
		return nil, err
	}
	c.SetReadLimit(1 << 26)
	t := time.Now()
	if err := c.Write(dctx, websocket.MessageText, []byte(`{"type":"join","ref":1,"v":2}`)); err != nil {
		return nil, err
	}
	_, b, err := c.Read(dctx)
	if err != nil {
		return nil, err
	}
	took := time.Since(t)
	var rep reply
	json.Unmarshal(b, &rep)
	if rep.Type != "render" {
		return nil, fmt.Errorf("join answered %.200s", b)
	}
	return &parityPage{ws: c, html: string(body), htmlBytes: len(body), joinBytes: len(b), joinTime: took, ref: 1}, nil
}

// handler reads the event a click on the element with this start tag sends:
// a native handler id, or a push command's id and arguments.
func handler(tag string) (string, json.RawMessage) {
	if m := onRe.FindStringSubmatch(tag); m != nil {
		return html.UnescapeString(m[1]), json.RawMessage("[]")
	}
	if m := jsRe.FindStringSubmatch(tag); m != nil {
		var cmds [][]json.RawMessage
		if json.Unmarshal([]byte(html.UnescapeString(m[1])), &cmds) == nil && len(cmds) > 0 && len(cmds[0]) == 2 {
			var p struct {
				H    string          `json:"h"`
				Args json.RawMessage `json:"args"`
			}
			if json.Unmarshal(cmds[0][1], &p) == nil && p.H != "" {
				if p.Args == nil {
					p.Args = json.RawMessage("[]")
				}
				return p.H, p.Args
			}
		}
	}
	panic("no click handler in " + tag)
}

func (p *parityPage) oneButton() (string, json.RawMessage) {
	m := oneRe.FindStringSubmatch(p.html)
	if m == nil {
		panic("no +1 button")
	}
	return handler(`<button data-vk-js-click="` + m[1] + `">`)
}

func (p *parityPage) title() (string, json.RawMessage) { return handler(h1Re.FindString(p.html)) }

func (p *parityPage) cell(i int) (string, json.RawMessage) {
	return handler(buttonRe.FindAllString(p.html, -1)[i])
}

// clicks sends n clicks one at a time after a warm-up, each answered before
// the next: the click → reply time and the reply's bytes.
func (p *parityPage) clicks(ctx context.Context, n int, next func(i int) (string, json.RawMessage)) (map[string]float64, error) {
	warm := min(100, n)
	var lats []time.Duration
	var sizes []int
	for i := 0; i < warm+n; i++ {
		target, args := next(i)
		p.ref++
		msg := fmt.Sprintf(`{"type":"event","ref":%d,"target":%q,"event":"click","args":%s}`, p.ref, target, args)
		t := time.Now()
		if err := p.ws.Write(ctx, websocket.MessageText, []byte(msg)); err != nil {
			return nil, err
		}
		for {
			rctx, cancel := context.WithTimeout(ctx, 30*time.Second)
			_, b, err := p.ws.Read(rctx)
			cancel()
			if err != nil {
				return nil, err
			}
			var r reply
			if json.Unmarshal(b, &r) != nil || r.Ref != p.ref {
				continue
			}
			if r.Error != "" || r.Type == "error" {
				return nil, fmt.Errorf("event %s: %.200s", target, b)
			}
			if i >= warm {
				lats = append(lats, time.Since(t))
				sizes = append(sizes, len(b))
			}
			break
		}
	}
	slices.Sort(sizes)
	return map[string]float64{
		"p50_us":  float64(pct(lats, .50)) / 1e3,
		"p95_us":  float64(pct(lats, .95)) / 1e3,
		"patch_b": float64(sizes[len(sizes)/2]),
	}, nil
}

// rssTree is the resident bytes of pid and its descendants.
func rssTree(pid int) (int64, error) {
	out, err := exec.Command("ps", "-axo", "pid=,ppid=,rss=").Output()
	if err != nil {
		return 0, err
	}
	kids := map[int][]int{}
	rss := map[int]int64{}
	for _, line := range strings.Split(string(out), "\n") {
		f := strings.Fields(line)
		if len(f) != 3 {
			continue
		}
		p, _ := strconv.Atoi(f[0])
		pp, _ := strconv.Atoi(f[1])
		r, _ := strconv.ParseInt(f[2], 10, 64)
		kids[pp] = append(kids[pp], p)
		rss[p] = r
	}
	var sum int64
	var walk func(int)
	walk = func(p int) {
		sum += rss[p]
		for _, k := range kids[p] {
			walk(k)
		}
	}
	walk(pid)
	return sum * 1024, nil
}

func memoryRow(ctx context.Context, o opts, pid, n int, path string) (map[string]float64, error) {
	settle := func() (int64, error) {
		time.Sleep(1500 * time.Millisecond)
		return rssTree(pid)
	}
	if p, err := openParity(ctx, o.base, path); err == nil { // warm the paths the first page takes
		p.ws.CloseNow()
	}
	before, err := settle()
	if err != nil {
		return nil, err
	}
	var pages []*parityPage
	defer func() {
		for _, p := range pages {
			p.ws.CloseNow()
		}
	}()
	for range n {
		p, err := openParity(ctx, o.base, path)
		if err != nil {
			return nil, err
		}
		pages = append(pages, p)
	}
	after, err := settle()
	if err != nil {
		return nil, err
	}
	return map[string]float64{"b_session": float64(after-before) / float64(n), "sessions": float64(n)}, nil
}

// load1 is the machine's one-minute load average: sysctl's "{ 1.2 1.1 1.0 }".
func load1() float64 {
	out, err := exec.Command("sysctl", "-n", "vm.loadavg").Output()
	if err != nil {
		b, err := os.ReadFile("/proc/loadavg")
		if err != nil {
			return -1
		}
		out = b
	}
	f := strings.Fields(strings.Trim(string(out), "{} \n"))
	if len(f) == 0 {
		return -1
	}
	v, _ := strconv.ParseFloat(f[0], 64)
	return v
}
