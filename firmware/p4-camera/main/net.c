#include "net.h"

#include <stdlib.h>
#include <string.h>

#include "esp_eth.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mdns.h"

#if __has_include("secrets.h")
#include "secrets.h"
#endif

/* Ethernet on the board: IP101GRI, RMII, 50 MHz reference clock from the PHY on GPIO50.
 * The pins are the same as in ETH_ESP32_EMAC_DEFAULT_CONFIG() for the ESP32-P4. */
#define ETH_PHY_ADDR    -1  /* find automatically */
#define ETH_PHY_RST_GPIO 51

static const char *TAG = "net";

static esp_netif_t *s_eth_netif;
static esp_netif_t *s_wifi_netif;
static esp_eth_handle_t s_eth;
static net_status_t s_st;
static esp_timer_handle_t s_retry_timer;

static void wifi_retry(void *arg)
{
    esp_wifi_connect();
}

static void ip_to_str(esp_netif_t *netif, char *out)
{
    esp_netif_ip_info_t ip;
    out[0] = 0;
    if (netif && esp_netif_get_ip_info(netif, &ip) == ESP_OK && ip.ip.addr) {
        snprintf(out, 16, IPSTR, IP2STR(&ip.ip));
    }
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == ETH_EVENT) {
        if (id == ETHERNET_EVENT_CONNECTED) {
            eth_speed_t speed = ETH_SPEED_10M;
            esp_eth_ioctl(s_eth, ETH_CMD_G_SPEED, &speed);
            s_st.eth_link = true;
            s_st.eth_speed_mbps = speed == ETH_SPEED_100M ? 100 : 10;
            ESP_LOGI(TAG, "ethernet link up, %d Mbit/s", s_st.eth_speed_mbps);
        } else if (id == ETHERNET_EVENT_DISCONNECTED) {
            s_st.eth_link = false;
            s_st.eth_ip[0] = 0;
            ESP_LOGW(TAG, "ethernet link down");
        }
    } else if (base == WIFI_EVENT) {
        if (id == WIFI_EVENT_STA_START) {
            esp_wifi_connect();
        } else if (id == WIFI_EVENT_STA_DISCONNECTED) {
            s_st.wifi_drops += s_st.wifi_connected; /* failed connection attempts are not drops */
            s_st.wifi_connected = false;
            s_st.wifi_ip[0] = 0;
            ESP_LOGW(TAG, "wifi disconnected, retry in 2 s");
            esp_timer_start_once(s_retry_timer, 2000 * 1000);
        }
    } else if (base == IP_EVENT) {
        ip_event_got_ip_t *e = data;
        if (id == IP_EVENT_ETH_GOT_IP) {
            snprintf(s_st.eth_ip, sizeof(s_st.eth_ip), IPSTR, IP2STR(&e->ip_info.ip));
            ESP_LOGI(TAG, "ethernet ip %s -> http://%s/  http://%s.local/", s_st.eth_ip, s_st.eth_ip, NET_HOSTNAME);
        } else if (id == IP_EVENT_STA_GOT_IP) {
            s_st.wifi_connected = true;
            snprintf(s_st.wifi_ip, sizeof(s_st.wifi_ip), IPSTR, IP2STR(&e->ip_info.ip));
            ESP_LOGI(TAG, "wifi ip %s -> http://%s/  http://%s.local/", s_st.wifi_ip, s_st.wifi_ip, NET_HOSTNAME);
        }
    }
}

static esp_err_t eth_start(void)
{
    eth_mac_config_t mac_cfg = ETH_MAC_DEFAULT_CONFIG();
    eth_esp32_emac_config_t emac_cfg = ETH_ESP32_EMAC_DEFAULT_CONFIG();
    eth_phy_config_t phy_cfg = ETH_PHY_DEFAULT_CONFIG();
    phy_cfg.phy_addr = ETH_PHY_ADDR;
    phy_cfg.reset_gpio_num = ETH_PHY_RST_GPIO;

    esp_eth_mac_t *mac = esp_eth_mac_new_esp32(&emac_cfg, &mac_cfg);
    esp_eth_phy_t *phy = esp_eth_phy_new_generic(&phy_cfg);
    if (!mac || !phy) {
        return ESP_FAIL;
    }
    esp_eth_config_t cfg = ETH_DEFAULT_CONFIG(mac, phy);
    esp_err_t err = esp_eth_driver_install(&cfg, &s_eth);
    if (err != ESP_OK) {
        return err;
    }
    esp_netif_config_t ncfg = ESP_NETIF_DEFAULT_ETH();
    s_eth_netif = esp_netif_new(&ncfg);
    esp_netif_set_hostname(s_eth_netif, NET_HOSTNAME);
    esp_netif_attach(s_eth_netif, esp_eth_new_netif_glue(s_eth));
    return esp_eth_start(s_eth);
}

#ifdef WIFI_SSID
static void wifi_task(void *arg)
{
    s_wifi_netif = esp_netif_create_default_wifi_sta();
    esp_netif_set_hostname(s_wifi_netif, NET_HOSTNAME);
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    /* CONFIG_SPIRAM_TRY_ALLOCATE_WIFI_LWIP is for the P4. It also changes these defaults, but they are for the C6, which has
     * no PSRAM: there the frames are allocated as they come, 32 at most. */
    cfg.tx_buf_type = 1;
    cfg.static_tx_buf_num = 0;
    cfg.dynamic_tx_buf_num = 32;
    cfg.cache_tx_buf_num = 0;
    cfg.feature_caps &= ~(uint64_t)WIFI_ENABLE_CACHE_TX_BUFFER;
    esp_err_t err = esp_wifi_init(&cfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "wifi init (ESP32-C6): %s", esp_err_to_name(err));
        vTaskDelete(NULL);
    }
    wifi_config_t wc = {0};
    strlcpy((char *)wc.sta.ssid, WIFI_SSID, sizeof(wc.sta.ssid));
    strlcpy((char *)wc.sta.password, WIFI_PASS, sizeof(wc.sta.password));
    strlcpy(s_st.wifi_ssid, WIFI_SSID, sizeof(s_st.wifi_ssid));
    esp_wifi_set_mode(WIFI_MODE_STA);
    esp_wifi_set_config(WIFI_IF_STA, &wc);
    esp_wifi_set_ps(WIFI_PS_NONE);  /* a camera: latency matters more than saving power */
    err = esp_wifi_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "wifi start: %s", esp_err_to_name(err));
    }
    vTaskDelete(NULL);
}
#endif

esp_err_t net_start(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    esp_err_t err = esp_event_loop_create_default();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        return err;
    }
    esp_event_handler_register(ETH_EVENT, ESP_EVENT_ANY_ID, on_event, NULL);
    esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL);
    esp_event_handler_register(IP_EVENT, IP_EVENT_ETH_GOT_IP, on_event, NULL);
    esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL);

    err = eth_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "ethernet: %s", esp_err_to_name(err));
    }

#ifdef WIFI_SSID
    s_st.wifi_configured = true;
    esp_timer_create_args_t ta = {.callback = wifi_retry, .name = "wifi_retry"};
    esp_timer_create(&ta, &s_retry_timer);
    xTaskCreate(wifi_task, "wifi_init", 6144, NULL, 4, NULL);
#else
    ESP_LOGW(TAG, "no secrets.h: Wi-Fi off, Ethernet only");
#endif

    if (mdns_init() == ESP_OK) {
        mdns_hostname_set(NET_HOSTNAME);
        mdns_instance_name_set("P4 camera");
        mdns_service_add("P4 camera", "_http", "_tcp", 80, NULL, 0);
    }
    return ESP_OK;
}

void net_get_status(net_status_t *st)
{
    *st = s_st;
    ip_to_str(s_eth_netif, st->eth_ip);
    ip_to_str(s_wifi_netif, st->wifi_ip);
    st->wifi_rssi = 0;
    st->wifi_channel = 0;
    if (st->wifi_connected) {
        wifi_ap_record_t ap;
        if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
            st->wifi_rssi = ap.rssi;
            st->wifi_channel = ap.primary;
        }
    }
}

esp_err_t net_wifi_scan(net_ap_t *aps, int max, int *found)
{
    *found = 0;
    if (!s_st.wifi_configured) {
        return ESP_ERR_INVALID_STATE;
    }
    wifi_scan_config_t sc = {.show_hidden = false, .scan_type = WIFI_SCAN_TYPE_ACTIVE};
    esp_err_t err = esp_wifi_scan_start(&sc, true);
    if (err != ESP_OK) {
        return err;
    }
    uint16_t n = max;
    wifi_ap_record_t *rec = calloc(max, sizeof(*rec));
    if (!rec) {
        esp_wifi_clear_ap_list();
        return ESP_ERR_NO_MEM;
    }
    err = esp_wifi_scan_get_ap_records(&n, rec); /* already sorted by RSSI */
    for (int i = 0; err == ESP_OK && i < n; i++) {
        strlcpy(aps[i].ssid, (char *)rec[i].ssid, sizeof(aps[i].ssid));
        memcpy(aps[i].bssid, rec[i].bssid, 6);
        aps[i].rssi = rec[i].rssi;
        aps[i].channel = rec[i].primary;
    }
    if (err == ESP_OK) {
        *found = n;
        ESP_LOGI(TAG, "scan: %d APs, strongest %s %d dBm", n, n ? aps[0].ssid : "-", n ? aps[0].rssi : 0);
    }
    free(rec);
    return err;
}

esp_err_t net_wifi_rssi(int samples, int interval_ms, net_rssi_t *out)
{
    memset(out, 0, sizeof(*out));
    if (!s_st.wifi_connected) {
        return ESP_ERR_INVALID_STATE;
    }
    int sum = 0;
    out->rssi_min = 0;
    out->rssi_max = -127;
    for (int i = 0; i < samples; i++) {
        wifi_ap_record_t ap;
        if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
            if (!out->samples) {
                out->rssi_min = ap.rssi;
                out->channel = ap.primary;
                memcpy(out->bssid, ap.bssid, 6);
            }
            out->rssi_min = ap.rssi < out->rssi_min ? ap.rssi : out->rssi_min;
            out->rssi_max = ap.rssi > out->rssi_max ? ap.rssi : out->rssi_max;
            sum += ap.rssi;
            out->samples++;
        }
        vTaskDelay(pdMS_TO_TICKS(interval_ms));
    }
    if (!out->samples) {
        return ESP_FAIL;
    }
    out->rssi_avg = (float)sum / out->samples;
    ESP_LOGI(TAG, "rssi %d samples: avg %.1f, min %d, max %d dBm, ch %d", out->samples, out->rssi_avg,
             out->rssi_min, out->rssi_max, out->channel);
    return ESP_OK;
}
