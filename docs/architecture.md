# Архитектура

## Стенд

```text
монитор с картинкой ──снимает──▶ камера ESP32-P4 ──Ethernet / Wi-Fi──▶ Linux-компьютер:
(ролик, AprilTag, точка)         (H.264)

    netem (профиль) ─▶ MediaMTX (WebRTC) ─▶ зритель (Playwright) ─▶ анализ ─▶ junit.xml + metrics.jsonl

    там же: сервер OTA, MCP-сервер, платформа результатов
```

Камера — проверяемое устройство. Всё серверное работает на одном компьютере, поэтому у источника картинки и у зрителя одни системные часы. Пока камеры на P4 нет, её место занимают вебкамера и ESP32-CAM ([VisionNode-32](https://github.com/che711/VisionNode-32)).

## Где что лежит

| Папка | Что там |
|---|---|
| `stand/common/` | общий код: формат результатов (`results.py`), профили и команды netem (`netem.py`) |
| `stand/<компонент>/` | проверки компонента: `video/` (1), позже `ota/`, `agent/`, `power/` |
| `scenarios/` | данные для сценариев в YAML: `network/profiles.yaml` — профили сети |
| `sim/` | режим без железа: та же цепочка с программными заменами устройств |
| `firmware/` | прошивки: `test-screen/` (есть), позже `p4-camera/`, `fleet/`, `lamp/`, `light-sensor/` |
| `hardware/` | корпуса и крепления |
| `results/` | результаты настоящих прогонов, по ним строится README |
| `tests/` | тесты самого стенда: они проверяют обвязку, а не камеру |

Новый компонент добавляет свою папку в `stand/`, свои сценарии в `scenarios/` и пишет результаты через `stand/common`. Копировать обвязку к себе не нужно.

## Формат результатов

Каждый прогон любого компонента оставляет два файла.

- `junit.xml` — какие тесты прошли и какие упали. Его пишет pytest (`--junitxml`), его понимают Jenkins, GitHub Actions и Allure.
- `metrics.jsonl` — все измеренные числа, по одной строке JSON на измерение. Его пишет `stand.common.results.MetricsWriter`.

```json
{"component": "video", "version": "p4-camera-0.3.0", "commit": "a1b2c3d", "scenario": "lte_rural", "metric": "latency_p95_ms", "value": 412, "run_id": "2027-01-10T21:04:11Z"}
```

| Поле | Что это | Правило |
|---|---|---|
| `component` | компонент стенда | snake_case: `video`, `ota`, `agent`, `power`, `detection`, `code_agent` |
| `version` | версия проверяемого устройства | непустая строка: `p4-camera-0.3.0`, `webcam-0` |
| `commit` | коммит стенда | короткий хеш; берётся из `STAND_COMMIT`, `GITHUB_SHA` или git |
| `scenario` | сценарий или профиль сети | snake_case: `lte_rural` |
| `metric` | что измеряли, единица — в конце имени | snake_case: `latency_p95_ms`, `vmaf_mean`, `bricks_count` |
| `value` | сколько получилось | конечное число |
| `run_id` | в каком прогоне | время старта в UTC: `YYYY-MM-DDTHH:MM:SSZ` |

Лишние или пропущенные поля — ошибка. Проверка: `python -m stand.common.results check <файлы или папки>`.

## Плохая сеть

Профили — в [scenarios/network/profiles.yaml](../scenarios/network/profiles.yaml). Профиль — это либо постоянные правила, либо шаги, которые меняются во время теста (`tunnel`, `staircase`). Правила меняются через `tc qdisc replace`, без обрыва трафика.

netem работает только на **исходящем** трафике интерфейса. Отсюда два режима:

- **Камера на отдельном порту компьютера** (железо). Поток камеры для компьютера входящий, поэтому он заворачивается на виртуальный интерфейс IFB, и netem ставится на выходе IFB (`Netem(dev, ingress=True)`).
- **Режим без железа.** Фальшивая камера живёт в своём сетевом пространстве, и netem ставится на исходящий трафик её конца veth (`Netem(dev)`).

Команды профиля без запуска: `python -m stand.common.netem show tunnel --dev enx0 --ingress`.
