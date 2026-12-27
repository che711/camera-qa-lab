#pragma once

// A template. Copy it to src/secrets.h (it is in .gitignore) and put in your network:
//   cp src/secrets.example.h src/secrets.h
// Without secrets.h the firmware builds without Wi-Fi and OTA.

#define WIFI_SSID     "network_name"
#define WIFI_PASS     "password" // "": an open network
#define OTA_PASSWORD  ""         // "": no password; otherwise add upload_flags = --auth=… to s3_ota
