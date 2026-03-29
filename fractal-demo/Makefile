SHELL := /bin/bash
.DEFAULT_GOAL := help

VENV_DIR ?= .venv

ifneq ($(wildcard $(VENV_DIR)/bin/python),)
PYTHON ?= $(VENV_DIR)/bin/python
else
PYTHON ?= python3
endif

PIP := $(PYTHON) -m pip

FRACTAL_TOKEN ?= change-me
DEMO_FLAGS ?= --start-stack --interactive --run-client
LIVE_DEMO_FLAGS ?= --start-stack --build --interactive --run-playback
BENCH_FLAGS ?= --start-stack --build --iterations 40 --output benchmark-results.json
BENCH_QUICK_FLAGS ?= --start-stack --iterations 20 --profile quick --output benchmark-results.quick.json
BENCH_STRESS_FLAGS ?= --start-stack --build --iterations 120 --payload-bytes 262144 --profile stress --output benchmark-results.stress.json --report-markdown benchmark-results.stress.md

export FRACTAL_TOKEN

.PHONY: help venv setup install compose-up compose-down compose-ps compose-logs demo demo-auto live-demo live-demo-auto bench bench-quick bench-stress test test-all integration-test lint clean

help:
	@echo "FRACTAL developer targets"
	@echo ""
	@echo "Setup"
	@echo "  make venv            Create local Python virtual environment"
	@echo "  make setup           Create venv and install requirements"
	@echo "  make install         Install requirements into current Python"
	@echo ""
	@echo "Stack"
	@echo "  make compose-up      Build and start docker compose stack"
	@echo "  make compose-down    Stop compose stack and remove volumes"
	@echo "  make compose-ps      Show compose status"
	@echo "  make compose-logs    Tail compose logs"
	@echo ""
	@echo "Demo and Benchmark"
	@echo "  make demo            Run interactive demo workflow"
	@echo "  make demo-auto       Run non-interactive demo workflow"
	@echo "  make live-demo       Upload local video and stream in real time"
	@echo "  make live-demo-auto  Non-interactive live demo flow"
	@echo "  make bench           Run balanced benchmark and write JSON output"
	@echo "  make bench-quick     Run quick sanity benchmark profile"
	@echo "  make bench-stress    Run expansive stress benchmark + markdown report"
	@echo ""
	@echo "Quality"
	@echo "  make test            Run main unit and phase tests"
	@echo "  make integration-test Run integration health test"
	@echo "  make test-all        Run entire pytest suite"
	@echo "  make lint            Run ruff checks"

venv:
	python3 -m venv $(VENV_DIR)

setup: venv
	$(VENV_DIR)/bin/python -m pip install --upgrade pip
	$(VENV_DIR)/bin/python -m pip install -r requirements.txt

install:
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt

compose-up:
	docker compose up -d --build

compose-down:
	docker compose down -v --remove-orphans

compose-ps:
	docker compose ps

compose-logs:
	docker compose logs -f --tail=100

demo:
	$(PYTHON) -m tools.demo $(DEMO_FLAGS)

demo-auto:
	$(PYTHON) -m tools.demo --start-stack --no-interactive --run-client

live-demo:
	$(PYTHON) -m tools.live_demo $(LIVE_DEMO_FLAGS)

live-demo-auto:
	$(PYTHON) -m tools.live_demo --start-stack --no-interactive --run-playback

bench:
	$(PYTHON) -m tools.benchmark $(BENCH_FLAGS)

bench-quick:
	$(PYTHON) -m tools.benchmark $(BENCH_QUICK_FLAGS)

bench-stress:
	$(PYTHON) -m tools.benchmark $(BENCH_STRESS_FLAGS)

test:
	pytest tests/test_manager.py tests/test_exports.py tests/test_phase1.py tests/test_phase3.py tests/test_phase4.py tests/test_phase5.py tests/test_phase7.py

integration-test:
	pytest tests/test_phase6.py -m integration

test-all:
	pytest tests

lint:
	ruff check .

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
