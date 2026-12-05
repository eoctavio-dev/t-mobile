PYTHON ?= python

.PHONY: install run test coverage lint format-check verify benchmark benchmark-matrix benchmark-scaling

install:
	$(PYTHON) -m pip install -r requirements.txt -r requirements-dev.txt

run:
	$(PYTHON) -m uvicorn app.main:app --host 127.0.0.1 --port 8080

test:
	$(PYTHON) -m unittest discover -s tests -v

coverage:
	$(PYTHON) -m coverage run --branch --source=app -m unittest discover -s tests -v
	$(PYTHON) -m coverage report --fail-under=90

lint:
	$(PYTHON) -m ruff check .

format-check:
	$(PYTHON) -m ruff format --check .

verify: lint format-check test coverage

benchmark:
	$(PYTHON) scripts/benchmark.py

benchmark-matrix:
	$(PYTHON) scripts/benchmark_matrix.py

benchmark-scaling:
	$(PYTHON) scripts/benchmark_scaling.py
