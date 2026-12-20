# backups

Заводские прошивки устройств стенда: снятые целиком образы флеш-памяти, чтобы вернуть плату в исходное состояние.

| Файл | Устройство | Размер | SHA-256 |
|---|---|---|---|
| `p4-factory-80f1b2d791ea.bin` | Waveshare ESP32-P4-WIFI6-DEV-KIT (SKU 32054), ESP32-P4 rev v3.2, MAC `80:f1:b2:d7:91:ea`; снят 2026-12-20 | 16 МБ (вся флеш) | `a769156448d970548db6e06473989343e800f0c1ac6c554fb071a47077d86613` |

Образ снят с платы как пришла: заводская демо-прошивка Waveshare. Прошивка модуля ESP32-C6 на той же плате в образ не входит, у C6 своя флеш.

## Вернуть заводскую прошивку

Плата подключена к компьютеру разъёмом «USB TO UART»:

```bash
. ~/esp/esp-idf-v6.1.1/export.sh
sha256sum backups/p4-factory-80f1b2d791ea.bin    # сверить с таблицей
esptool --port /dev/ttyACM0 --baud 921600 write-flash 0 backups/p4-factory-80f1b2d791ea.bin
```

## Снять образ с другой платы

```bash
esptool --port /dev/ttyACM0 --baud 921600 read-flash 0 ALL backups/<имя>.bin
```
