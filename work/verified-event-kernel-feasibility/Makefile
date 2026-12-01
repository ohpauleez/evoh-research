ROOT := $(abspath ../..)
TOOLS ?= $(ROOT)/.opencode/tooling/vek
JAVA_HOME ?= /usr/lib/jvm/java-21-openjdk-amd64
OPENJML_HOME ?= $(TOOLS)/openjml
PYTHON ?= python3
export JAVA_HOME OPENJML_HOME
.PHONY: tooling format probes check esc feasible test controls compatibility
tooling:
	$(PYTHON) run-checks.py setup
check:
	$(PYTHON) run-checks.py check
format probes esc feasible test controls compatibility:
	$(PYTHON) run-checks.py $@
