# camera-qa-lab

Автоматизированный стенд hardware-in-the-loop для IP-камеры на ESP32-P4: как камера ведёт себя при плохой сети и сетевых сбоях, при обновлении по воздуху и проблемах с питанием. Плюс оценка AI-агента на железе и платформа результатов с CI и режимом без железа.

[![CI](https://github.com/che711/camera-qa-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/che711/camera-qa-lab/actions/workflows/ci.yml)

**Статус:** идёт v0.1. Готовы основа стенда (общий формат результатов, профили плохой сети, CI) и экран для быстрых проверок (`testcard`) с корпусом. Следующее — цепочка видео компонента 1 и `make demo`.

## Компоненты

| № | Компонент | Что проверяет | Релиз |
|---|---|---|---|
| 1 | Видео при плохой сети | задержка, замирания, качество видео по профилям сети; пропажа точки доступа, слабый сигнал | v0.1 |
| 2 | OTA при сбоях | обновление не превращает устройство в кирпич при обрыве питания и сети | v0.3 |
| 3 | AI-агент на железе | агент на самом деле выполняет задачи на устройствах и не делает опасного | v0.2 |
| 4 | Камера на ESP32-P4 | своя прошивка: захват, H.264, поток на MediaMTX, HTTP API, OTA | v0.6 |
| 5 | Питание камеры | поведение при разряде, просадке и обрыве питания | v0.7 |
| 6 | Платформа результатов | как меняются цифры от версии к версии, можно ли выпускать версию | v0.4 |
| 7 | Детекция на камере | полнота, точность и ложные тревоги своей модели | v0.8 |
| 8 | AI-агент правит код | тесты проекта отсекают плохой код, написанный агентом | v0.5 |

Пока камеры на P4 нет, её место в стенде занимают вебкамера и ESP32-CAM ([VisionNode-32](https://github.com/che711/VisionNode-32)).

## Структура

```text
README.md        что это, схема, как запустить, результаты
Makefile         make help — все команды
docs/            архитектура, решения
firmware/        testcard/, p4-camera/ (просмотр в браузере); позже fleet/, lamp/, light-sensor/
hardware/        testcard/: корпус экрана; p4-camera/: корпус камеры на ESP32-P4
backups/         заводские прошивки плат, чтобы вернуть их в исходное состояние
stand/common/    общий код: формат результатов, профили netem
stand/video/     компонент 1 (заготовка); позже ota/, agent/, power/
scenarios/       сценарии и профили в YAML: network/profiles.yaml
sim/             режим без железа (план)
results/         результаты настоящих прогонов
tests/           тесты самого стенда
.github/         CI
platform/, ml/, tools/   появятся вместе со своими компонентами
```

Подробнее — в [docs/architecture.md](docs/architecture.md), почему так — в [docs/decisions.md](docs/decisions.md).

## Результаты

Каждый прогон оставляет `junit.xml` и `metrics.jsonl`, по одной строке на измерение:

```json
{"component": "video", "version": "p4-camera-0.3.0", "commit": "a1b2c3d", "scenario": "lte_rural", "metric": "latency_p95_ms", "value": 412, "run_id": "2027-01-10T21:04:11Z"}
```

Поля и правила — в [docs/architecture.md](docs/architecture.md#формат-результатов).

## Быстрый старт

Стенд (Python 3.11+):

```bash
make check                               # окружение .venv, стиль, тесты
.venv/bin/python -m stand.common.netem list                          # профили сети
.venv/bin/python -m stand.common.netem show tunnel --dev enx0 --ingress  # команды tc, без запуска
```

`make demo` (стенд без железа) и `make hil` (прогон на железе) появятся вместе с цепочкой видео.

Экран:

```bash
cd firmware/testcard
pio run -e s3 -t upload
```

Подробности — в [firmware/testcard/README.md](firmware/testcard/README.md).

В VS Code открывайте `camera-qa-lab.code-workspace`: PlatformIO найдёт проект в `firmware/testcard`.

## Лицензии

- Код — [MIT](LICENSE).
- `hardware/` — [CC BY-SA 4.0](hardware/LICENSE): можно использовать и переделывать, указывая автора; переделки — под той же лицензией.
