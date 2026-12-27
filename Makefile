# camera-qa-lab. `make help` — список целей.

PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin

# Новая версия: поменять номер и взять сумму mediamtx_v…_linux_amd64.tar.gz из checksums.sha256
# на странице релиза, https://github.com/bluenviron/mediamtx/releases
MEDIAMTX_VERSION := 1.22.1
MEDIAMTX_SHA256  := 654fefeaefacec7af6b439ab918cddef24189111a50a6df23ee29aa0c0c31d13
MEDIAMTX         := .tools/mediamtx-$(MEDIAMTX_VERSION)/mediamtx

.DEFAULT_GOAL := help
.PHONY: help install lint fmt test check mediamtx demo hil coco data firmware clean

help:  ## показать цели
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-10s %s\n", $$1, $$2}'

$(VENV)/.installed: pyproject.toml
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e ".[dev]"
	@touch $@

install: $(VENV)/.installed  ## окружение Python для стенда (.venv)

lint: install  ## проверить стиль
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

fmt: install  ## поправить стиль
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

test: install  ## тесты стенда, отчёт в out/junit.xml
	$(BIN)/pytest --junitxml=out/junit.xml

check: lint test  ## всё, что проверяет CI для Python
	$(BIN)/python -m stand.common.results check results

mediamtx: $(MEDIAMTX)  ## скачать видеосервер MediaMTX для make demo (Linux x86-64)

$(MEDIAMTX):
	@mkdir -p $(@D)
	curl -fL --retry 3 -o $@.tar.gz https://github.com/bluenviron/mediamtx/releases/download/v$(MEDIAMTX_VERSION)/mediamtx_v$(MEDIAMTX_VERSION)_linux_amd64.tar.gz
	@echo "$(MEDIAMTX_SHA256)  $@.tar.gz" | sha256sum --check || { rm $@.tar.gz; exit 1; }
	tar -xzf $@.tar.gz -C $(@D) mediamtx LICENSE
	@rm $@.tar.gz

demo: install  ## видео до браузера без железа, около 15 секунд; один раз до этого: make mediamtx
	@$(BIN)/python -m sim.demo --mediamtx $(MEDIAMTX)

hil: install  ## тест прошивки на камере: нужны камера и TestCard, около 3 минут
	sudo -v
	$(BIN)/pytest -s --tb=short --junitxml=out/junit-hil.xml stand/video/test_loss_only.py

coco: install  ## загрузить картинки COCO на TestCard
	$(BIN)/python -m stand.detection.coco

data: install  ## скачать картинки COCO с рамками в datasets/coco, 1,2 ГБ, около 7 минут
	$(BIN)/python -m stand.detection.dataset

firmware:  ## собрать прошивку testcard (нужен PlatformIO)
	pio run -d firmware/testcard -e s3

clean:  ## удалить временные файлы
	rm -rf out .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -not -path './.venv/*' -exec rm -rf {} +
