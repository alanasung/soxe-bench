CC ?= cc
CFLAGS ?= -O2 -std=c11 -Wall -Wextra -Wshadow -Wconversion -Wno-sign-conversion -Werror
PY ?= .venv/bin/python
EXT := $(if $(filter Darwin,$(shell uname)),dylib,so)
LIB := build/libsoxedaq.$(EXT)
SRC := src/daq.c src/plant.c

.PHONY: all test quick results report clean
all: $(LIB)

$(LIB): $(SRC) src/plant.h include/soxedaq.h Makefile
	@mkdir -p build
	$(CC) $(CFLAGS) -fPIC -shared -Iinclude -Isrc $(SRC) -lm -o $@

build/test_abi: tests/test_abi.c $(SRC) src/plant.h include/soxedaq.h Makefile
	@mkdir -p build
	$(CC) $(CFLAGS) -g -fsanitize=address,undefined -fno-sanitize-recover=all -Iinclude -Isrc tests/test_abi.c $(SRC) -lm -o $@

.venv/bin/python:
	python3 -m venv .venv
	.venv/bin/pip install -q --no-cache-dir -r requirements.txt

# Everything: C tests under sanitizers, Python tests, lint.
test: $(LIB) build/test_abi .venv/bin/python
	build/test_abi
	$(PY) -m pytest -q
	$(PY) -m ruff check .

# The deterministic parts; a few seconds.
quick: $(LIB) .venv/bin/python
	PYTHONPATH=. $(PY) bench/validate.py
	PYTHONPATH=. $(PY) bench/windows.py
	PYTHONPATH=. $(PY) bench/sequence.py

# Everything in results/ and the tables in README.md. Two processes.
results: quick
	PYTHONPATH=. $(PY) bench/study.py all
	$(MAKE) report

report: .venv/bin/python
	PYTHONPATH=. $(PY) bench/report.py

clean:
	rm -rf build
