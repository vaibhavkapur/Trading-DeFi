.PHONY: build test vet demo benchmark oracle verify clean

BIN := bin/indexer

build:
	mkdir -p bin
	go build -o $(BIN) ./src/cmd/indexer

test:
	go test -v -race -count=1 ./tests/... ./src/...

vet:
	go vet ./...

demo:
	go run ./src/cmd/indexer demo --out-dir reports

benchmark:
	go run ./src/cmd/indexer benchmark --blocks 1000 --events-per-block 10 --seed 42 --out reports/benchmark_results.json

oracle:
	python3 scripts/reference_oracle.py --fixture data/fixtures/reference_chain.json --actual reports/reference_run.json --expected data/fixtures/expected_reference.json --out reports/oracle_comparison.json

verify: vet test demo benchmark oracle

clean:
	rm -rf bin /tmp/ocmdp-state-*
