# Makefile — local demo workflow.
# `make dev` seeds if needed and serves the API + console on :8010.

PY := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: help venv install seed reset run dev test verify eval clean

help:
	@echo "make install   create .venv and install dependencies"
	@echo "make seed      seed synthetic demo data (idempotent)"
	@echo "make reset     drop and re-seed everything"
	@echo "make run       serve API + console on http://127.0.0.1:8010"
	@echo "make test      run the test suite"
	@echo "make verify    check ledger integrity on the live database"
	@echo "make eval      run the voice eval cases (AGENT=card_specialist, LIVE=1 for Gemini)"

venv:
	@test -d .venv || python3 -m venv .venv

install: venv
	$(PIP) install -q --disable-pip-version-check -r requirements.txt
	@echo "installed"

seed: install
	$(PY) -m cms.seed

reset: install
	$(PY) -m cms.seed --reset

run: install
	$(PY) -m uvicorn app:app --port 8010 --reload

dev: reset run

test: install
	$(PY) -m pytest cms/tests -q

verify: install
	$(PY) -m cms.verify

eval: install
	$(PY) scripts/run_evals.py $(if $(AGENT),--agent $(AGENT),) $(if $(LIVE),--engine live,)

clean:
	rm -f var/cms.db
