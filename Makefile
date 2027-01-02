# camera-qa-lab. `make help` lists the targets.

PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin

# For a new version: change the number and take the checksum of mediamtx_v…_linux_amd64.tar.gz from checksums.sha256
# on the release page, https://github.com/bluenviron/mediamtx/releases
MEDIAMTX_VERSION := 1.22.1
MEDIAMTX_SHA256  := 654fefeaefacec7af6b439ab918cddef24189111a50a6df23ee29aa0c0c31d13
MEDIAMTX         := .tools/mediamtx-$(MEDIAMTX_VERSION)/mediamtx

# For a new version: change the number and take the sha256 of allure-….tgz from the list of files
# on the release page, https://github.com/allure-framework/allure2/releases
ALLURE_VERSION := 2.46.2
ALLURE_SHA256  := 83021e2c02e9a3487df249ef7bbf51c1b9f23b722bd288c6d1785609303e0df8
ALLURE         := .tools/allure-$(ALLURE_VERSION)/bin/allure
# What make report shows: the last make hil, or the run folder given as RUN=
ALLURE_DATA    := $(if $(RUN),$(RUN)/allure,out/allure-hil)

.DEFAULT_GOAL := help
.PHONY: help install lint fmt test check mediamtx demo hil hil-camera report site coco guard data model-data model-pc model-chip model-camera history firmware clean

help:  ## list the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-12s %s\n", $$1, $$2}'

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

test: install  ## tests of the stand, report in out/junit/stand.xml
	$(BIN)/pytest --junitxml=out/junit/stand.xml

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

# The project of the camera firmware, next to this folder. The update test takes build/p4-camera.bin and main/secrets.h
# from it. They are not in git, so they are not in firmware/p4-camera either. Jenkins has its own copy
FIRMWARE     ?= ../esp32p4-guard-camera
# ESP-IDF, it builds the camera firmware. Exactly this version
IDF          ?= $(HOME)/esp/esp-idf-v6.1.1
HIL          := $(BIN)/pytest -s --tb=short --junitxml=out/junit/hil.xml --alluredir=out/allure-hil --clean-alluredir \
                --firmware=$(FIRMWARE)
CAMERA_TESTS := stand/video/test_settings.py stand/video/test_ota.py stand/video/test_restart.py \
                stand/video/test_model_slots.py stand/video/test_detect.py stand/video/test_search.py

hil: install  ## build the camera firmware, put it on the camera, run all the tests: about 12 minutes
	@# No terminal: there is nobody to type the password. Jenkins has a rule for sudo instead, jenkins/sudoers
	@[ ! -t 0 ] || sudo -v
	@# The source code for make test, the last commit of develop on GitHub. Jenkins has no firmware project and skips it
	@[ ! -f $(FIRMWARE)/CMakeLists.txt ] || GIT_TERMINAL_PROMPT=0 git submodule update --init --remote firmware/p4-camera \
		|| echo "WARNING: firmware/p4-camera was not updated, the tests go on"
	@# Jenkins has no source code: there the camera keeps its firmware
	@$(BIN)/python -m stand.video.flash --firmware $(FIRMWARE) --idf $(IDF)
	$(HIL) $(CAMERA_TESTS) stand/video/test_loss_only.py stand/video/test_events_network.py

hil-camera: install  ## the firmware that is on the camera, without the bad network: no sudo, about 5 minutes
	$(HIL) $(CAMERA_TESTS)

report: $(ALLURE)  ## HTML report of the last make hil; of another run: make report RUN=results/video/<run>
	@test -d $(ALLURE_DATA) || { echo "no $(ALLURE_DATA): it appears after make hil"; exit 1; }
	@ALLURE_NO_ANALYTICS=true $(ALLURE) generate --single-file --clean -o out/report $(ALLURE_DATA)
	@echo "open in the browser: file://$(CURDIR)/out/report/index.html"

site: install $(ALLURE)  ## the site with all runs from results/, the same as on GitHub Pages
	@$(BIN)/python -m stand.video.publish --allure $(ALLURE) --out out/site

$(ALLURE):
	@mkdir -p .tools
	curl -fL --retry 3 -o .tools/allure.tgz https://github.com/allure-framework/allure2/releases/download/$(ALLURE_VERSION)/allure-$(ALLURE_VERSION).tgz
	@echo "$(ALLURE_SHA256)  .tools/allure.tgz" | sha256sum --check || { rm .tools/allure.tgz; exit 1; }
	tar -xzf .tools/allure.tgz -C .tools
	@rm .tools/allure.tgz

coco: install  ## upload the COCO pictures to the TestCard
	$(BIN)/python -m stand.detection.coco

guard: install  ## upload the scenes of the Guard screen to the TestCard: rooms and who comes into them
	$(BIN)/python -m stand.guard.pictures

data: install  ## download COCO pictures with boxes to datasets/coco, 1.2 GB, about 7 minutes
	$(BIN)/python -m stand.detection.dataset

model-data: install  ## download the models and the pictures they are checked on, 0.5 GB
	$(BIN)/python -m stand.detection.model
	$(BIN)/python -m stand.detection.sets

model-pc: install  ## may the new model go to the camera: both models on the computer, about 3 minutes
	@$(BIN)/python -m stand.detection.gate

# FIRMWARE, see above: the password for uploading a model is in its main/secrets.h
model-chip: install  ## the same decision on the camera, the pictures from files: about 20 minutes
	@$(BIN)/python -m stand.detection.hil chip --firmware $(FIRMWARE)

model-camera: install  ## the same through the screen and the lens: needs the TestCard, about 40 minutes
	@$(BIN)/python -m stand.detection.hil camera --firmware $(FIRMWARE)

history: install  ## send to MLflow the checks from out/ that are not there; the server: make mlflow in camera-ml-pipeline
	@$(BIN)/python -m stand.detection.history

firmware:  ## build the testcard firmware (needs PlatformIO)
	pio run -d firmware/testcard -e s3

# Only what the next make test, hil, demo, report or site writes again. The runs in out/ stay, they exist nowhere else
clean:  ## delete reports, the site and caches; the runs in out/ stay
	rm -rf out/junit out/allure-hil out/demo out/report out/site .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -not -path './.venv/*' -exec rm -rf {} +
