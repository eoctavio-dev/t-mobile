PYTHON ?= python

.PHONY: install run run-mcp smoke-remote-mcp test test-v16 coverage lint format-check verify benchmark benchmark-matrix benchmark-scaling real-scale-50k campaign-persistent campaign-exponential tmux-campaigns forensics-report docker-build docker-smoke deploy update destroy demo-client soak-run final-report closeout probe-w3c probe-broken probe-governance probe-armor probe-ui probe-bigquery probe-soak probe-matrix probe-scaling probe-chain probe-compare

IMAGE ?= agent-observability-lab:local
STAGE ?= v0.09
DEMO_CLIENT_ARGS ?=
PROFILE ?= traffic_surge_and_attack
DURATION ?= 5
INTERVAL ?= 15
AGENTS ?= 50000
CONCURRENCY ?= 40
RPS ?= 75
SEED ?= 42
BQ_TABLE ?= t-mobile-geap-sbox:telemetry_lab.real_scale_50k
TRAFFIC_SHAPE ?= uniform_steady
FAULT_MODE ?= none
FAULT_RATE ?= 0.0
FAULT_WINDOW ?= 30:60
BURST_SENSITIVITY ?= 0.65
DATASETS ?= datasets/*.jsonl.gz

install:
	$(PYTHON) -m pip install -r requirements.txt -r requirements-dev.txt

run:
	$(PYTHON) -m uvicorn app.main:app --host 127.0.0.1 --port 8080

run-mcp:
	$(PYTHON) -m uvicorn mcp_server.main:app --host 127.0.0.1 --port 8081

smoke-remote-mcp:
	$(PYTHON) -m unittest discover -s tests -p test_remote_mcp_service.py -v

test:
	$(PYTHON) -m unittest discover -s tests -v

test-v16:
	$(PYTHON) -m pytest -v v16/tests/

coverage:
	$(PYTHON) -m coverage run --branch --source=app,mcp_server -m unittest discover -s tests -v
	$(PYTHON) -m coverage report --fail-under=90

lint:
	$(PYTHON) -m ruff check .

format-check:
	$(PYTHON) -m ruff format --check .

verify: lint format-check test coverage test-v16

benchmark:
	$(PYTHON) scripts/benchmark.py

benchmark-matrix:
	$(PYTHON) scripts/benchmark_matrix.py

benchmark-scaling:
	$(PYTHON) scripts/benchmark_scaling.py

real-scale-50k:
	$(PYTHON) scripts/real_scale_runner.py --agents "$(AGENTS)" --concurrency "$(CONCURRENCY)" --rate-limit-rps "$(RPS)" --seed "$(SEED)" --bq-table "$(BQ_TABLE)" --traffic-shape "$(TRAFFIC_SHAPE)"

campaign-persistent:
	./scripts/run_campaign_persistent.sh "$(SEED)" "$(AGENTS)" "$(CONCURRENCY)" "$(RPS)" "$(BQ_TABLE)" "$(TRAFFIC_SHAPE)" "$(FAULT_MODE)" "$(FAULT_RATE)" "MCP_UPSTREAM_500,MCP_LATENCY_SPIKE" "$(FAULT_WINDOW)" "$(BURST_SENSITIVITY)"

forensics-report:
	$(PYTHON) scripts/analyze_stage_forensics.py $(DATASETS)

campaign-exponential:
	SEED="$(SEED)" CONCURRENCY="$(CONCURRENCY)" RPS="$(RPS)" BQ_TABLE="$(BQ_TABLE)" ./scripts/run_exponential_campaigns.sh

tmux-campaigns:
	SEED="$(SEED)" CONCURRENCY="$(CONCURRENCY)" RPS="$(RPS)" BQ_TABLE="$(BQ_TABLE)" ./scripts/launch_tmux_campaigns.sh

demo-client:
	$(PYTHON) scripts/external_client.py $(DEMO_CLIENT_ARGS)

soak-run:
	$(PYTHON) scripts/soak_campaign.py --profile "$(PROFILE)" --duration-minutes "$(DURATION)" --interval-seconds "$(INTERVAL)"

final-report:
	$(PYTHON) -m app.architecture_report

closeout:
	$(MAKE) verify
	$(MAKE) demo-client
	$(MAKE) soak-run DURATION=2 INTERVAL=15 PROFILE=otel_drift_incident
	$(MAKE) probe-chain STAGE=v0.12.02
	$(MAKE) probe-compare
	$(MAKE) final-report

probe-w3c probe-broken probe-governance probe-armor probe-ui probe-bigquery probe-soak probe-matrix probe-scaling probe-compare:
	$(PYTHON) scripts/e2e_probe.py $(patsubst probe-%,%,$@)

probe-chain:
	$(PYTHON) scripts/e2e_probe.py chain --stage "$(STAGE)"

docker-build:
	docker build -t $(IMAGE) .

docker-smoke: docker-build
	@docker rm -f agent-lab-smoke >/dev/null 2>&1 || true
	docker run -d --rm --name agent-lab-smoke -p 8080:8080 $(IMAGE)
	@for i in 1 2 3 4 5 6 7 8 9 10; do \
		curl -fsS http://127.0.0.1:8080/health && docker stop agent-lab-smoke >/dev/null && exit 0; \
		sleep 1; \
	done; \
	docker logs agent-lab-smoke; docker stop agent-lab-smoke >/dev/null; exit 1

deploy:
	./scripts/gcp_lifecycle.sh deploy

update:
	./scripts/gcp_lifecycle.sh update

destroy:
	./scripts/gcp_lifecycle.sh destroy
