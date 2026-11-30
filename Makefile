# Test, seed and live targets for microsoft-graph-generic-v2.
#   make test                                  offline pytest with a coverage gate (no tenant, no network)
#   make seed                                  writes scratch/seed.json: the test and missing user UPNs and a name prefix
#   make live INSTANCE=<alias>                 live run on one box (instance is required)
#   make warm INSTANCE=<alias>                 warms the reference catalog copy the playbook compile reads
# Credentials stay in the box's configurations; an envrun file (LIVE_ENV) only feeds the seed inputs.
#   make live INSTANCE=<alias> LIVE_ENV=~/path/to/.env.m365
#   PYFSR="-e /path/to/pyfsr" points the venv at a local pyfsr build that has the live harness.
# Setup: see README "Setting up a test environment".

VENV ?= .venv
PY ?= python3
PYTHON := $(VENV)/bin/python
PYFSR ?= pyfsr
COV_MIN ?= 80
INSTANCE ?=
LIVE_ENV ?=

ENVRUN := $(if $(LIVE_ENV),envrun $(LIVE_ENV) --,)

.PHONY: setup test seed live warm

setup: $(VENV)/.installed

$(VENV)/.installed: requirements.txt tests/requirements.txt
	$(PY) -m venv $(VENV)
	$(VENV)/bin/pip install -q -r requirements.txt -r tests/requirements.txt pytest-cov $(PYFSR)
	@touch $@

test: setup
	$(PYTHON) -m pytest -q tests --cov=. --cov-config=.coveragerc --cov-report=term --cov-fail-under=$(COV_MIN)

seed: setup
	$(ENVRUN) $(PYTHON) tools/seed_graph_generic.py

live: setup seed
	@test -n "$(INSTANCE)" || { echo "usage: make live INSTANCE=<pyfsr-alias>" >&2; exit 2; }
	$(ENVRUN) $(PYTHON) -m pyfsr.connector_live --instance $(INSTANCE)

warm: setup
	@test -n "$(INSTANCE)" || { echo "usage: make warm INSTANCE=<pyfsr-alias>" >&2; exit 2; }
	mkdir -p .cache
	PYFSR_INSTANCE=$(INSTANCE) fsrpb warmup --db .cache/fsr_reference.db --label $(INSTANCE)
