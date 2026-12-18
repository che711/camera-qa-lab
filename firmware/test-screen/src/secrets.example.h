#pragma once

// Образец. Скопируйте в src/secrets.h (он в .gitignore) и впишите свою сеть:
//   cp src/secrets.example.h src/secrets.h
// Без secrets.h прошивка собирается без Wi-Fi и OTA.

#define WIFI_SSID     "имя_сети"
#define WIFI_PASS     "пароль"   // "" — открытая сеть
#define OTA_PASSWORD  ""         // "" — без пароля; иначе добавьте upload_flags = --auth=… в s3_ota
