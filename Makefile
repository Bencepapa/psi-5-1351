# make test: builds the cartridges, runs the scenarios on the JS emulator, then the JS suite.
# make test-vice: the Psi-5 scenarios in VICE (VICE_DIR overrides the emulator folder).
PY ?= python
PSI5 := $(wildcard tests/vice/psi5_*.yaml)
SENTINEL := $(if $(wildcard ../sentinel/js/programs.js),$(wildcard tests/vice/sentinel_*.yaml))

build:
	$(PY) ef/efbuild.py --newui
	$(PY) ef/efbuild.py --bridge
	$(PY) ef/efbuild.py --bridge --newui

scenarios: build
	$(PY) tools/vicetest.py --js --diff $(PSI5) $(SENTINEL)

test: scenarios
	node js/test/run.js

test-vice: build
	$(PY) tools/vicetest.py --diff $(PSI5)

.PHONY: build scenarios test test-vice
