#pragma once
// Распиновка ESP32-S3 DevKitC-1 (N16R8) ↔ модуль 3.5" ILI9488 + XPT2046 + microSD.
// Любое значение можно переопределить через build_flags: -DPIN_TFT_BL=4 и т. п.
// Не использовать: GPIO35–37 (Octal PSRAM), 19/20 (USB), 43/44 (UART0, лог),
// 0/3/45/46 (выводы загрузки).

// ---------- Дисплей ILI9488: шина SPI2 (FSPI), родные выводы IO_MUX ----------
#ifndef PIN_TFT_SCK
#define PIN_TFT_SCK   12   // SCK
#endif
#ifndef PIN_TFT_MOSI
#define PIN_TFT_MOSI  11   // SDI(MOSI)
#endif
#ifndef PIN_TFT_MISO
#define PIN_TFT_MISO  13   // только T_DO тачскрина! SDO(MISO) дисплея не подключать
#endif
#ifndef PIN_TFT_CS
#define PIN_TFT_CS    10   // CS
#endif
#ifndef PIN_TFT_DC
#define PIN_TFT_DC     9   // DC/RS
#endif
#ifndef PIN_TFT_RST
#define PIN_TFT_RST   14   // RESET
#endif
#ifndef PIN_TFT_BL
#define PIN_TFT_BL     8   // LED (подсветка, ШИМ)
#endif

// ---------- Тачскрин XPT2046: та же шина SPI2 ----------
#ifndef PIN_TOUCH_CS
#define PIN_TOUCH_CS  18   // T_CS
#endif
#ifndef PIN_TOUCH_IRQ
#define PIN_TOUCH_IRQ 17   // T_IRQ; -1, если не подключён
#endif

// ---------- microSD: отдельная шина SPI3 (HSPI) ----------
#ifndef PIN_SD_CS
#define PIN_SD_CS     42   // SD_CS
#endif
#ifndef PIN_SD_MOSI
#define PIN_SD_MOSI   41   // SD_MOSI
#endif
#ifndef PIN_SD_MISO
#define PIN_SD_MISO   40   // SD_MISO
#endif
#ifndef PIN_SD_SCK
#define PIN_SD_SCK    39   // SD_SCK
#endif

// ---------- Настройки ----------
#ifndef LCD_SPI_FREQ
#define LCD_SPI_FREQ  27000000  // 27 МГц надёжно на проводах «дюпон»; на коротких — 40000000
#endif
#ifndef LCD_ROTATION
#define LCD_ROTATION  1         // 1 или 3 — горизонтально 480×320, 0 или 2 — вертикально
#endif
#ifndef LCD_INVERT
#define LCD_INVERT    false     // true, если цвета негативные (белый фон чёрный)
#endif
#ifndef LCD_RGB_ORDER
#define LCD_RGB_ORDER false     // true, если красный и синий перепутаны
#endif
#ifndef LCD_BRIGHTNESS
#define LCD_BRIGHTNESS 200      // 0–255
#endif
#ifndef TIME_ZONE
#define TIME_ZONE     "CET-1CEST,M3.5.0,M10.5.0/3"  // часы веб-страницы: Europe/Warsaw (POSIX TZ)
#endif
#ifndef NTP_SERVER
#define NTP_SERVER    ""        // сервер времени, для замеров — IP компьютера стенда; "" — публичные.
#endif                          // Адрес, сохранённый на веб-странице, важнее этого
#ifndef NTP_INTERVAL_S
#define NTP_INTERVAL_S 20       // как часто сверяться со своим сервером, с (не меньше 15)
#endif
#ifndef MEASURE_PERIOD_MS
#define MEASURE_PERIOD_MS 50    // кадр измерительного экрана: 20 в секунду, реже кадров камеры (30),
#endif                          // чтобы каждый номер попал в съёмку
#ifndef OTA_HOSTNAME
#define OTA_HOSTNAME  "tcard"   // адрес tcard.local; сеть — в src/secrets.h
#endif
#ifndef SD_SPI_FREQ
#define SD_SPI_FREQ   20000000
#endif
