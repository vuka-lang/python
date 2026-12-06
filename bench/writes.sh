#!/usr/bin/env bash
# The engine-run writes benchmark (BENCH.md, "Engine-run writes"): one
# archive-a-row event over SQLite, written by the app's handler
# (/orders-host) and by the engine (/orders-write), both served by one
# Python app per run, RUNS runs, the two rows' order alternating; then the
# table of medians. The driver clicks each page's `.one` button from N
# live pages at RATE clicks a second each (an open loop: latency shows a
# server falling behind).
#
#   ./writes.sh                # 5 runs
#   RUNS=1 ./writes.sh
#
# Environment as reads.sh's: RUNS [5], SERVER_PROCS [4], DRIVER_PROCS [4],
# PORT [18330], N [32], RATE [20], VUKA_ENGINE_BIN and VUKA_BIN (unset:
# go install'ed @main), PYTHON [../.venv/bin/python], MAX_LOAD.
set -euo pipefail
cd "$(dirname "$0")"
here=$PWD

RUNS=${RUNS:-5}
SERVER_PROCS=${SERVER_PROCS:-4}
DRIVER_PROCS=${DRIVER_PROCS:-4}
PORT=${PORT:-18330}
N=${N:-32}
RATE=${RATE:-20}
ADDR=127.0.0.1:$PORT
PYTHON=${PYTHON:-$here/../.venv/bin/python}

gomod() { GOWORK=off GOFLAGS=-mod=mod GOPROXY=direct GOSUMDB=off "$@"; }

mkdir -p build out
if [ -z "${VUKA_ENGINE_BIN:-}" ] || [ -z "${VUKA_BIN:-}" ]; then
  GOBIN=$here/build/gobin gomod go install github.com/vuka-lang/web/v2/cmd/vuka-engine@main
  GOBIN=$here/build/gobin gomod go install github.com/vuka-lang/vuka/cmd/vuka/v2@main
  export VUKA_ENGINE_BIN=$here/build/gobin/vuka-engine VUKA_BIN=$here/build/gobin/vuka
fi
export VUKA_ENGINE_BIN VUKA_BIN
(cd driver && gomod go build -o "$here/build/driver" .)

stamp=$(date +%Y%m%d-%H%M%S)
results=out/writes-$stamp.jsonl
calls=out/writes-hostcalls-$stamp.txt
{
  echo "date: $(date -u +%FT%TZ)"
  echo "machine: $(sysctl -n machdep.cpu.brand_string 2>/dev/null || uname -m), $(getconf _NPROCESSORS_ONLN) cores, $(uname -sr)"
  echo "python: $("$PYTHON" --version 2>&1)"
  echo "vuka-engine: $(go version -m "$VUKA_ENGINE_BIN" | awk '$1=="mod"||$1=="dep"{print $2, $3}' | grep -E 'vuka-lang/(web|ui)/' | tr '\n' ' ')"
  echo "SERVER_PROCS=$SERVER_PROCS DRIVER_PROCS=$DRIVER_PROCS RUNS=$RUNS N=$N RATE=$RATE"
} > "out/writes-meta-$stamp.txt"
cat "out/writes-meta-$stamp.txt" >&2

pid=
stop_server() {
  [ -n "$pid" ] || return 0
  kill -INT "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  pid=
}
trap stop_server EXIT

for run in $(seq "$RUNS"); do
  if [ -n "${MAX_LOAD:-}" ]; then
    for _ in $(seq 120); do
      awk -v l="$(sysctl -n vm.loadavg | awk '{print $2}')" -v m="$MAX_LOAD" 'BEGIN{exit !(l < m)}' && break
      sleep 5
    done
  fi
  log=out/writes-server-$stamp-$run.log
  (cd fixtures/python-writes && VUKA_ADDR=$ADDR GOMAXPROCS=$SERVER_PROCS exec "$PYTHON" app.py) > "$log" 2>&1 &
  pid=$!
  for _ in $(seq 600); do curl -fs -o /dev/null "http://$ADDR/orders-write" && break; sleep 0.1; done
  paths=(/orders-host /orders-write)
  [ $((run % 2)) = 0 ] && paths=(/orders-write /orders-host)
  echo "bench: run $run/$RUNS (load $(sysctl -n vm.loadavg | awk '{print $2, $3, $4}'))" >&2
  GOMAXPROCS=$DRIVER_PROCS ./build/driver event -name python -run "$run" -base "http://$ADDR" -n "$N" -rate "$RATE" "${paths[@]}" >> "$results"
  stop_server
  grep -E '^(host calls|handler seconds):' "$log" | sed "s/^/run $run: /" >> "$calls" || true
done

cat "$calls" >&2
"$PYTHON" - "$results" <<'PY'
import json, statistics, sys
rows = {}
for line in open(sys.argv[1]):
    r = json.loads(line)
    rows.setdefault(r["row"], []).append(r["m"])
print("| row | events/s | p50 ms | p99 ms | spread |")
print("|---|---:|---:|---:|---:|")
for row in sorted(rows):
    ms = rows[row]
    med = {k: statistics.median(m[k] for m in ms) for k in ("events_s", "p50_ms", "p99_ms")}
    es = sorted(m["events_s"] for m in ms)
    mid = es[1:-1] if len(es) >= 3 else es
    spread = (max(mid) - min(mid)) / med["events_s"] * 100
    print(f"| {row} | {med['events_s']:,.0f} | {med['p50_ms']:.2f} | {med['p99_ms']:.2f} | {spread:.0f}% |")
PY
