# BSK-Cloud developer tasks. `make help` lists them.

PYTHON   ?= python
WORKERS  ?= 2
API_URL  ?= http://localhost:8000
API_KEY  ?= demo-key
RUNS     ?= 48
SCALE    ?= 1,2,4
SWEEP    ?= examples/sweep_mc_attitude.json

export BSK_API_URL = $(API_URL)
export BSK_API_KEY = $(API_KEY)

.DEFAULT_GOAL := help
.PHONY: help install proto vendor test test-unit test-correctness test-integration build up down logs ps \
        demo baseline scaling latency faults load overhead analyze experiments report slides k8s-local gke-setup \
        gke-deploy

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# --------------------------------------------------------------------------- development

install: ## Install the package with worker and dev extras (editable)
	$(PYTHON) -m pip install -e '.[dev]'

proto: ## Compile proto/bskcloud/v1/simjob.proto to the shipped descriptor
	$(PYTHON) -m grpc_tools.protoc -I proto/bskcloud/v1 \
		--descriptor_set_out=bskcloud/proto/simjob.desc proto/bskcloud/v1/simjob.proto

vendor: ## Fetch plotly.js into web/vendor for serving the UI from a checkout (the API image bundles it)
	$(PYTHON) docker/vendor_plotly.py web/vendor

test: ## Unit + physics correctness tests (no services needed)
	$(PYTHON) -m pytest -q tests/unit tests/correctness

test-unit: ## Unit tests only
	$(PYTHON) -m pytest -q tests/unit

test-correctness: ## Compare the templates against Basilisk's own example scenarios
	$(PYTHON) -m pytest -q tests/correctness

test-integration: ## End-to-end tests against a running stack (make up first)
	$(PYTHON) -m pytest -q -m integration tests/integration

# --------------------------------------------------------------------------- local stack

build: ## Build the API and worker images
	docker compose build

up: ## Start the full stack (WORKERS=n workers)
	docker compose up -d --scale worker=$(WORKERS)
	@echo "web UI: $(API_URL)  (API key: $(API_KEY))   RabbitMQ: http://localhost:15672 (bsk/bsk)"

down: ## Stop the stack (keeps volumes; `docker compose down -v` wipes data)
	docker compose down

logs: ## Follow API, worker and reconciler logs
	docker compose logs -f api worker reconciler

ps: ## Show stack containers
	docker compose ps

demo: ## Submit an example scenario and a small sweep with the CLI
	bskcloud submit examples/attitude_nadir.json --wait --download results/demo
	bskcloud sweep examples/sweep_grid_inclination.json --wait

# --------------------------------------------------------------------------- experiments

baseline: ## Serial in-process baseline for the scaling sweep
	cd experiments && $(PYTHON) serial_baseline.py ../$(SWEEP) --runs $(RUNS)

scaling: ## Makespan vs worker count (SCALE=1,2,4 RUNS=48)
	cd experiments && $(PYTHON) run_scaling.py ../$(SWEEP) --runs $(RUNS) --workers $(SCALE) \
		--baseline results/serial_baseline-latest.json

latency: ## Submit 20 single runs and break down where their time goes
	cd experiments && $(PYTHON) latency_report.py --submit 20 --scenario ../examples/attitude_nadir.json

faults: ## Kill workers mid-sweep and check exactly-once results
	cd experiments && $(PYTHON) fault_injection.py --runs 60 --work 3 --interval 6 --kills 5

load: ## 30 s Locust run against the API
	cd experiments && locust -f locustfile.py --host $(API_URL) --headless -u 20 -r 5 -t 30s \
		--csv results/locust --only-summary

overhead: ## Per-run cost of a fresh child process vs one long-lived process (worker image)
	docker compose run --rm --no-deps -v "$$PWD/experiments:/app/experiments" -v "$$PWD/examples:/app/examples" \
		--entrypoint python worker experiments/child_overhead.py $(SWEEP) --runs 40 --stdout \
		> experiments/results/child_overhead-latest.json

analyze: ## Plots and summary.md from the latest results
	cd experiments && $(PYTHON) analyze.py

experiments: baseline scaling faults load analyze ## Run the local experiment suite

# --------------------------------------------------------------------------- report

report: ## Build report/main.pdf with Typst (pip install typst)
	cd report && $(PYTHON) -c "import typst; typst.compile('main.typ', output='main.pdf')"

slides: ## Build video/slides.pdf with Typst (pip install typst)
	cd video && $(PYTHON) -c "import typst; typst.compile('slides.typ', output='slides.pdf')"

# --------------------------------------------------------------------------- kubernetes

k8s-local: ## Apply the local overlay (kind/minikube with KEDA installed)
	kubectl apply -k deploy/k8s/overlays/local

gke-setup: ## One-time GCP infrastructure (edit deploy/gke/env first)
	deploy/gke/setup.sh

gke-deploy: ## Build, push and deploy to GKE
	deploy/gke/deploy.sh
