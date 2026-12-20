#pragma once

#include <stdbool.h>

#include "esp_err.h"

#define NET_HOSTNAME "p4cam"

typedef struct {
    bool eth_link;
    int eth_speed_mbps;
    char eth_ip[16];      /* "" — адреса нет */
    bool wifi_configured; /* прошивка собрана с secrets.h */
    bool wifi_connected;
    char wifi_ssid[33];
    int wifi_rssi;
    char wifi_ip[16];
} net_status_t;

/* Ethernet (IP101) и Wi-Fi через ESP32-C6, DHCP на обоих, mDNS p4cam.local. */
esp_err_t net_start(void);
void net_get_status(net_status_t *st);
