#!/usr/bin/env bash
# The Go-vs-Python fixture benchmark (BENCH.md). Builds what it needs, then
# runs every target RUNS times, the targets interleaved within each run so a
# change in the machine's load reaches all of them alike, and prints the
# table of medians.
#
#   ./run.sh                      # go, engine-stub, python; 5 runs
#   RUNS=1 ./run.sh python        # one target, once
#
# Environment (defaults in brackets):
#   RUNS [5]  SERVER_PROCS [4] (GOMAXPROCS of the Go fixture and the engine)
#   DRIVER_PROCS [4]  PORT [18310] (the app; PORT+1 the publish endpoint)
#   VUKA_ENGINE_BIN, VUKA_BIN: the engine and the compiler; unset, both are
#     go install'ed @main into build/gobin
#   PYTHON [../.venv/bin/python]  MAX_LOAD: wait (up to 10 min) for the
#     1-minute load average to fall below it before each run
#   DRIVER_ARGS: extra flags for `driver run` (./build/driver run -h)
set -euo pipefail
cd "$(dirname "$0")"
here=$PWD

RUNS=${RUNS:-5}
SERVER_PROCS=${SERVER_PROCS:-4}
DRIVER_PROCS=${DRIVER_PROCS:-4}
PORT=${PORT:-18310}
ADDR=127.0.0.1:$PORT
PUB=127.0.0.1:$((PORT + 1))
PYTHON=${PYTHON:-$here/../.venv/bin/python}
targets=("$@")
[ ${#targets[@]} -gt 0 ] || targets=(go engine-stub python)

gomod() { GOWORK=off GOFLAGS=-mod=mod GOPROXY=direct GOSUMDB=off "$@"; }

mkdir -p build out
if [ -z "${VUKA_ENGINE_BIN:-}" ] || [ -z "${VUKA_BIN:-}" ]; then
  echo "bench: installing vuka-engine and vuka @main into build/gobin" >&2
  GOBIN=$here/build/gobin gomod go install github.com/vuka-lang/web/v2/cmd/vuka-engine@main
  GOBIN=$here/build/gobin gomod go install github.com/vuka-lang/vuka/cmd/vuka/v2@main
  export VUKA_ENGINE_BIN=$here/build/gobin/vuka-engine VUKA_BIN=$here/build/gobin/vuka
fi
export VUKA_ENGINE_BIN VUKA_BIN

echo "bench: building the Go fixture, the driver and the stub host" >&2
(cd fixtures/go && gomod "$VUKA_BIN" build -o "$here/build/fixture-go" .)
(cd driver && gomod go build -o "$here/build/driver" . && gomod go build -o "$here/build/stubhost" ./stubhost)
"$PYTHON" fixtures/python/manifest.py > build/manifest.json

stamp=$(date +%Y%m%d-%H%M%S)
results=out/results-$stamp.jsonl
meta=out/meta-$stamp.txt
{
  echo "date: $(date -u +%FT%TZ)"
  echo "machine: $(sysctl -n machdep.cpu.brand_string 2>/dev/null || uname -m), $(getconf _NPROCESSORS_ONLN) cores, $(uname -sr)"
  echo "go: $(go version)"
  echo "python: $("$PYTHON" --version 2>&1)"
  echo "vuka: $("$VUKA_BIN" version 2>&1 | head -1)"
  echo "vuka-engine: $(go version -m "$VUKA_ENGINE_BIN" | awk '$1=="mod"||$1=="dep"{print $2, $3}' | grep -E 'vuka-lang/(web|ui)/' | tr '\n' ' ')"
  echo "fixture-go: $(go version -m build/fixture-go | awk '$1=="dep"{print $2, $3}' | grep -E 'vuka-lang/(web|ui)/' | tr '\n' ' ')"
  echo "this repo: $(git rev-parse --short HEAD 2>/dev/null || echo '?')"
  echo "SERVER_PROCS=$SERVER_PROCS DRIVER_PROCS=$DRIVER_PROCS RUNS=$RUNS DRIVER_ARGS=${DRIVER_ARGS:-}"
} > "$meta"
cat "$meta" >&2

for port in $PORT $((PORT + 1)); do
  if lsof -ti "tcp:$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "bench: port $port is in use; set PORT" >&2
    exit 1
  fi
done

pid=
stop_server() {
  [ -n "$pid" ] || return 0
  kill -INT "$pid" 2>/dev/null || true
  for _ in $(seq 100); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
  kill -KILL "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  pid=
  # the listener must be gone before the next target binds it
  for _ in $(seq 100); do lsof -ti "tcp:$PORT" -sTCP:LISTEN >/dev/null 2>&1 || break; sleep 0.1; done
}
trap stop_server EXIT

start_server() {
  local log=out/server-$stamp-$1-$2.log
  case $1 in
    go)
      VUKA_ADDR=$ADDR BENCH_PUBLISH=$PUB GOMAXPROCS=$SERVER_PROCS ./build/fixture-go > "$log" 2>&1 &
      ;;
    engine-stub)
      GOMAXPROCS=$SERVER_PROCS ./build/stubhost -engine "$VUKA_ENGINE_BIN" -manifest build/manifest.json \
        -addr "$ADDR" -publish "$PUB" > "$log" 2>&1 &
      ;;
    python)
      (cd fixtures/python && VUKA_ADDR=$ADDR BENCH_PUBLISH=$PUB GOMAXPROCS=$SERVER_PROCS \
        exec "$PYTHON" app.py) > "$log" 2>&1 &
      ;;
    *) echo "bench: unknown target $1" >&2; exit 2 ;;
  esac
  pid=$!
  for _ in $(seq 600); do
    if curl -fs -o /dev/null "http://$ADDR/"; then return 0; fi
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.1
  done
  echo "bench: $1 didn't start; its log:" >&2
  cat "$log" >&2
  exit 1
}

wait_load() {
  [ -n "${MAX_LOAD:-}" ] || return 0
  for _ in $(seq 120); do
    load=$(sysctl -n vm.loadavg 2>/dev/null | awk '{print $2}' || cut -d' ' -f1 /proc/loadavg)
    awk -v l="$load" -v m="$MAX_LOAD" 'BEGIN{exit !(l < m)}' && return 0
    sleep 5
  done
}

max_conns() { [ "$1" = go ] && echo 1000 || echo 100; }

for run in $(seq "$RUNS"); do
  for t in "${targets[@]}"; do
    wait_load
    echo "bench: run $run/$RUNS $t (load $(sysctl -n vm.loadavg 2>/dev/null | awk '{print $2, $3, $4}'))" >&2
    start_server "$t" "$run"
    # shellcheck disable=SC2086
    GOMAXPROCS=$DRIVER_PROCS ./build/driver run -name "$t" -run "$run" -base "http://$ADDR" \
      -publish "http://$PUB" -max-conns "$(max_conns "$t")" ${DRIVER_ARGS:-} >> "$results"
    stop_server
    grep -E '^(host calls|handler seconds):' "out/server-$stamp-$t-$run.log" | sed "s/^/$t run $run: /" >> "out/hostcalls-$stamp.txt" || true
  done
done

echo >&2
echo "bench: $results" >&2
[ -f "out/hostcalls-$stamp.txt" ] && cat "out/hostcalls-$stamp.txt" >&2
./build/driver table "$results"
