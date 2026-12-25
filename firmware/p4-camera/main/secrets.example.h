#pragma once

// Образец. Скопируйте в main/secrets.h (он в .gitignore) и впишите свою сеть:
//   cp main/secrets.example.h main/secrets.h
// Без secrets.h прошивка собирается без Wi-Fi: камера работает только по Ethernet.
// Wi-Fi идёт через ESP32-C6 на плате, только 2.4 ГГц / 5 ГГц по возможностям C6.

#define WIFI_SSID "имя_сети"
#define WIFI_PASS "пароль"   // "" — открытая сеть
#define OTA_PASSWORD ""      // пароль для обновления по сети; "" — обновление выключено
