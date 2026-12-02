# make bench          every target, 5 runs, the table (BENCH.md)
# make bench RUNS=1   once
# make table          the table of the latest results
.PHONY: bench table

bench:
	RUNS=$(or $(RUNS),5) ./run.sh $(TARGETS)

table:
	./build/driver table $$(ls -t out/results-*.jsonl | head -1)
