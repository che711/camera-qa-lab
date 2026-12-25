# camera-qa-lab. `make help` — список целей.

PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin

.DEFAULT_GOAL := help
.PHONY: help install lint fmt test check hil firmware clean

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

hil: install  ## тест прошивки на камере: нужны камера и TestCard, около 3 минут
	sudo -v
	$(BIN)/pytest -s --tb=short --junitxml=out/junit-hil.xml stand/video/test_loss_only.py

firmware:  ## собрать прошивку testcard (нужен PlatformIO)
	pio run -d firmware/testcard -e s3

clean:  ## удалить временные файлы
	rm -rf out .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -not -path './.venv/*' -exec rm -rf {} +
