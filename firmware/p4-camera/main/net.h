#pragma once

#include <stdbool.h>
#include <stdint.h>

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
    int wifi_channel;
    int wifi_drops;       /* сколько раз с запуска пропадала сеть Wi-Fi */
    char wifi_ip[16];
} net_status_t;

typedef struct {
    char ssid[33];
    uint8_t bssid[6];
    int8_t rssi;
    uint8_t channel;
} net_ap_t;

typedef struct {
    int samples;
    int rssi_min, rssi_max;
    float rssi_avg;
    uint8_t channel;
    uint8_t bssid[6];
} net_rssi_t;

/* Ethernet (IP101) и Wi-Fi через ESP32-C6, DHCP на обоих, mDNS p4cam.local. */
esp_err_t net_start(void);
void net_get_status(net_status_t *st);

/* Проверка антенны. Скан эфира (блокирует на 2–4 с; поток по Wi-Fi на это время замирает):
 * до max точек, сильные первыми. */
esp_err_t net_wifi_scan(net_ap_t *aps, int max, int *found);
/* RSSI своей точки: samples замеров через interval_ms. Сравнивать антенны — этим, а не одним числом. */
esp_err_t net_wifi_rssi(int samples, int interval_ms, net_rssi_t *out);
