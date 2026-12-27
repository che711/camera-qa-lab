#pragma once

// A template. Copy it to main/secrets.h (it is in .gitignore) and put in your network:
//   cp main/secrets.example.h main/secrets.h
// Without secrets.h the firmware builds without Wi-Fi: the camera works only over Ethernet.
// Wi-Fi goes through the ESP32-C6 on the board, 2.4 GHz only / 5 GHz as far as the C6 can do it.

#define WIFI_SSID "network_name"
#define WIFI_PASS "password" // "": an open network
#define OTA_PASSWORD ""      // password for updates over the network; "": updates are off
