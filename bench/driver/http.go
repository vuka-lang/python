package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
)

// cmdHTTP measures the HTTP render of the paths it is given, one row each,
// in order (BENCH.md, "Engine-run reads"):
//
//	driver http -name python -run 1 -base http://127.0.0.1:18310 /orders-host /orders-read >> results.jsonl
func cmdHTTP(args []string) error {
	fs := flag.NewFlagSet("http", flag.ExitOnError)
	var o opts
	fs.StringVar(&o.name, "name", "", "the target's name in the results")
	fs.StringVar(&o.base, "base", "http://127.0.0.1:18310", "the fixture's origin")
	fs.IntVar(&o.run, "run", 1, "the run's number, recorded")
	fs.IntVar(&o.httpC, "c", 32, "HTTP concurrency")
	fs.DurationVar(&o.httpWarm, "http-warmup", defaultHTTPWarm, "HTTP warm-up")
	fs.DurationVar(&o.httpDur, "http-for", defaultHTTPFor, "HTTP measured time")
	fs.Parse(args)
	if o.name == "" || fs.NArg() == 0 {
		return fmt.Errorf("http: -name and at least one path are required")
	}
	for i, path := range fs.Args() {
		m, err := httpRow(context.Background(), o, path)
		if err != nil {
			return fmt.Errorf("http %s: %w", path, err)
		}
		row := fmt.Sprintf("http %s c=%d", path, o.httpC)
		b, _ := json.Marshal(Row{Target: o.name, Run: o.run, Row: row, Order: i + 1, M: m})
		fmt.Println(string(b))
		fmt.Fprintf(os.Stderr, "  %-12s %-28s %s\n", o.name, row, fmtM(m))
	}
	return nil
}
