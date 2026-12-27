#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#define NET_HOSTNAME "p4cam"

typedef struct {
    bool eth_link;
    int eth_speed_mbps;
    char eth_ip[16];      /* "": no address */
    bool wifi_configured; /* the firmware was built with secrets.h */
    bool wifi_connected;
    char wifi_ssid[33];
    int wifi_rssi;
    int wifi_channel;
    int wifi_drops;       /* how many times the Wi-Fi network was lost since startup */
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

/* Ethernet (IP101) and Wi-Fi via the ESP32-C6, DHCP on both, mDNS p4cam.local. */
esp_err_t net_start(void);
void net_get_status(net_status_t *st);

/* Antenna test. A scan of the air (blocks for 2–4 s; a stream over Wi-Fi freezes for that time):
 * up to max access points, strongest first. */
esp_err_t net_wifi_scan(net_ap_t *aps, int max, int *found);
/* RSSI of our access point: samples readings, interval_ms apart. Compare antennas with this, not with a single number. */
esp_err_t net_wifi_rssi(int samples, int interval_ms, net_rssi_t *out);
