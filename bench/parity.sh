#!/usr/bin/env bash
# The Python twin of vuka's embed/parity_bench_test.go: the same cases (a
# counter click, the 1000-row table's title and cell, the first render, the
# memory of a joined page, a broadcast to 100 pages), played through the real
# engine and socket against full vuka (a Go fixture) and against Python, and
# the ratios Python / full vuka. The bar is every row within 10% (1.10).
#
#   ./parity.sh                 # 5 runs, medians and ratios
#   RUNS=1 ./parity.sh
#
# Environment: RUNS [5], PORT [18320], CLICKS [1000], SESSIONS [100],
# SERVER_PROCS [4], PYTHON [../.venv/bin/python], VUKA_ENGINE_BIN and
# VUKA_BIN (both needed; the engine and the compiler of the build measured).
set -euo pipefail
cd "$(dirname "$0")"
here=$PWD
RUNS=${RUNS:-5}; PORT=${PORT:-18320}; CLICKS=${CLICKS:-1000}; SESSIONS=${SESSIONS:-100}
SERVER_PROCS=${SERVER_PROCS:-4}
ADDR=127.0.0.1:$PORT; PUB=127.0.0.1:$((PORT + 1))
PYTHON=${PYTHON:-$here/../.venv/bin/python}
: "${VUKA_ENGINE_BIN:?set VUKA_ENGINE_BIN}" "${VUKA_BIN:?set VUKA_BIN}"
export VUKA_ENGINE_BIN VUKA_BIN
gomod() { GOWORK=off GOFLAGS=-mod=mod GOPROXY=direct GOSUMDB=off "$@"; }

mkdir -p build out
(cd fixtures/go && gomod "$VUKA_BIN" build -o "$here/build/fixture-go" .)
(cd driver && gomod go build -o "$here/build/driver" .)
stamp=$(date +%Y%m%d-%H%M%S)
results=out/parity-$stamp.jsonl
{
  echo "date: $(date -u +%FT%TZ)"
  echo "machine: $(sysctl -n machdep.cpu.brand_string 2>/dev/null || uname -m), $(getconf _NPROCESSORS_ONLN) cores, load $(sysctl -n vm.loadavg 2>/dev/null)"
  echo "python: $("$PYTHON" --version 2>&1)"
  echo "this repo: $(git rev-parse --short HEAD 2>/dev/null || echo '?')"
  echo "RUNS=$RUNS CLICKS=$CLICKS SESSIONS=$SESSIONS SERVER_PROCS=$SERVER_PROCS"
} | tee "out/parity-$stamp.meta.txt" >&2

pid=
stop_server() {
  [ -n "$pid" ] || return 0
  kill -INT "$pid" 2>/dev/null || true
  for _ in $(seq 100); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
  kill -KILL "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  pid=
  for _ in $(seq 100); do lsof -ti "tcp:$PORT" -sTCP:LISTEN >/dev/null 2>&1 || break; sleep 0.1; done
}
trap stop_server EXIT

start_server() {
  local log=out/parity-$stamp-$1-$2.log
  case $1 in
    full)
      VUKA_ADDR=$ADDR BENCH_PUBLISH=$PUB GOMAXPROCS=$SERVER_PROCS ./build/fixture-go > "$log" 2>&1 & ;;
    python)
      (cd fixtures/python && VUKA_ADDR=$ADDR BENCH_PUBLISH=$PUB GOMAXPROCS=$SERVER_PROCS exec "$PYTHON" app.py) > "$log" 2>&1 & ;;
  esac
  pid=$!
  for _ in $(seq 600); do
    curl -fs -o /dev/null "http://$ADDR/" && return 0
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.1
  done
  cat "$log" >&2; exit 1
}

for run in $(seq "$RUNS"); do
  for t in full python; do
    start_server "$t" "$run"
    GOMAXPROCS=4 ./build/driver parity -name "$t" -run "$run" -base "http://$ADDR" -publish "http://$PUB" \
      -clicks "$CLICKS" -pid "$pid" -sessions "$SESSIONS" >> "$results"
    stop_server
  done
done

python3 - "$results" <<'PY'
import json, sys, statistics as st
rows = {}
for line in open(sys.argv[1]):
    r = json.loads(line)
    for k, v in r["m"].items():
        rows.setdefault((r["row"], k), {}).setdefault(r["target"], []).append(v)
print(f"{'row':<18}{'metric':<12}{'full vuka':>14}{'python':>14}{'python/full':>13}")
for (row, k), t in rows.items():
    if k in ("sessions", "load1"):
        continue
    f, p = st.median(t["full"]), st.median(t["python"])
    print(f"{row:<18}{k:<12}{f:>14.1f}{p:>14.1f}{(p / f if f else float('nan')):>12.2f}x")
PY

python3 - "$results" <<'PY'
import json, sys, statistics as st
loads = [r["m"]["load1"] for r in map(json.loads, open(sys.argv[1])) if "load1" in r["m"]]
print(f"\nload average (1 min) while measuring: median {st.median(loads):.1f}, max {max(loads):.1f}; "
      "timings taken under load are not valid: rerun on a quiet machine")
PY
