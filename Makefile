# camera-qa-lab. `make help` lists the targets.

PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin

# For a new version: change the number and take the checksum of mediamtx_v…_linux_amd64.tar.gz from checksums.sha256
# on the release page, https://github.com/bluenviron/mediamtx/releases
MEDIAMTX_VERSION := 1.22.1
MEDIAMTX_SHA256  := 654fefeaefacec7af6b439ab918cddef24189111a50a6df23ee29aa0c0c31d13
MEDIAMTX         := .tools/mediamtx-$(MEDIAMTX_VERSION)/mediamtx

.DEFAULT_GOAL := help
.PHONY: help install lint fmt test check mediamtx demo hil coco data firmware clean

help:  ## list the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-10s %s\n", $$1, $$2}'

$(VENV)/.installed: pyproject.toml
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e ".[dev]"
	@touch $@

install: $(VENV)/.installed  ## Python environment for the stand (.venv)

lint: install  ## check the style
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

fmt: install  ## fix the style
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

test: install  ## tests of the stand, report in out/junit.xml
	$(BIN)/pytest --junitxml=out/junit.xml

check: lint test  ## everything that CI checks for Python
	$(BIN)/python -m stand.common.results check results

mediamtx: $(MEDIAMTX)  ## download the MediaMTX video server for make demo (Linux x86-64)

$(MEDIAMTX):
	@mkdir -p $(@D)
	curl -fL --retry 3 -o $@.tar.gz https://github.com/bluenviron/mediamtx/releases/download/v$(MEDIAMTX_VERSION)/mediamtx_v$(MEDIAMTX_VERSION)_linux_amd64.tar.gz
	@echo "$(MEDIAMTX_SHA256)  $@.tar.gz" | sha256sum --check || { rm $@.tar.gz; exit 1; }
	tar -xzf $@.tar.gz -C $(@D) mediamtx LICENSE
	@rm $@.tar.gz

demo: install  ## video to the browser without hardware, about 15 seconds; once before it: make mediamtx
	@$(BIN)/python -m sim.demo --mediamtx $(MEDIAMTX)

hil: install  ## firmware test on the camera: needs the camera and the TestCard, about 3 minutes
	sudo -v
	$(BIN)/pytest -s --tb=short --junitxml=out/junit-hil.xml stand/video/test_loss_only.py

coco: install  ## upload the COCO pictures to the TestCard
	$(BIN)/python -m stand.detection.coco

data: install  ## download COCO pictures with boxes to datasets/coco, 1.2 GB, about 7 minutes
	$(BIN)/python -m stand.detection.dataset

firmware:  ## build the testcard firmware (needs PlatformIO)
	pio run -d firmware/testcard -e s3

clean:  ## delete temporary files
	rm -rf out .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -not -path './.venv/*' -exec rm -rf {} +
