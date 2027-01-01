#pragma once
// Pinout of the ESP32-S3 DevKitC-1 (N16R8) ↔ 3.5" ILI9488 + XPT2046 + microSD module.
// Any value can be overridden with build_flags: -DPIN_TFT_BL=4 and so on.
// Do not use: GPIO35–37 (Octal PSRAM), 19/20 (USB), 43/44 (UART0, log),
// 0/3/45/46 (strapping pins).

// ---------- ILI9488 display: bus SPI2 (FSPI), native IO_MUX pins ----------
#ifndef PIN_TFT_SCK
#define PIN_TFT_SCK   12   // SCK
#endif
#ifndef PIN_TFT_MOSI
#define PIN_TFT_MOSI  11   // SDI(MOSI)
#endif
#ifndef PIN_TFT_MISO
#define PIN_TFT_MISO  13   // only T_DO of the touch screen! Do not connect SDO(MISO) of the display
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
#define PIN_TFT_BL     8   // LED (backlight, PWM)
#endif

// ---------- XPT2046 touch screen: the same SPI2 bus ----------
#ifndef PIN_TOUCH_CS
#define PIN_TOUCH_CS  18   // T_CS
#endif
#ifndef PIN_TOUCH_IRQ
#define PIN_TOUCH_IRQ 17   // T_IRQ; -1 if not connected
#endif

// ---------- microSD: a separate SPI3 (HSPI) bus ----------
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

// ---------- A signal for the camera instead of its motion sensor ----------
// 3.3 V while it is on, like the output of an HC-SR501. To GPIO22 of the P4 camera, the ground of the boards is common.
#ifndef PIN_SIGNAL
#define PIN_SIGNAL    4
#endif

// ---------- Settings ----------
#ifndef LCD_SPI_FREQ
#define LCD_SPI_FREQ  27000000  // 27 MHz is reliable on Dupont wires; on short ones 40000000
#endif
#ifndef LCD_ROTATION
#define LCD_ROTATION  3         // 1 or 3: horizontal 480×320, 0 or 2: vertical
#endif
#ifndef LCD_INVERT
#define LCD_INVERT    false     // true if the colors are negative (a white background is black)
#endif
#ifndef LCD_RGB_ORDER
#define LCD_RGB_ORDER false     // true if red and blue are swapped
#endif
#ifndef LCD_BRIGHTNESS
#define LCD_BRIGHTNESS 80       // 1–100 %, until the brightness is changed on the screen or over HTTP
#endif
#ifndef COCO_INTERVAL_S
#define COCO_INTERVAL_S 5       // seconds per COCO picture, until the interval is changed over HTTP
#endif
#ifndef GUARD_INTERVAL_S
#define GUARD_INTERVAL_S 40     // seconds of quiet before somebody comes in: more than the 30 after which the alarm of the
#endif                          // camera is over, so every visit must start a new one
#ifndef TIME_ZONE
#define TIME_ZONE     "CET-1CEST,M3.5.0,M10.5.0/3"  // clock of the web page: Europe/Warsaw (POSIX TZ)
#endif
#ifndef MEASURE_PERIOD_MS
#define MEASURE_PERIOD_MS 50    // frame of the measuring screen: 20 a second, fewer than camera frames (30),
#endif                          // so that every number gets into the recording
#ifndef SCENE_PERIOD_MS
#define SCENE_PERIOD_MS 50      // frame of a moving figure; a figure over half of the screen takes about as long to draw
#endif
#ifndef OTA_HOSTNAME
#define OTA_HOSTNAME  "tcard"   // address tcard.local; the network is in src/secrets.h
#endif
#ifndef SD_SPI_FREQ
#define SD_SPI_FREQ   20000000
#endif
