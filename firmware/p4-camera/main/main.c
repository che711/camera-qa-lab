/*
 * p4-camera: камера стенда на ESP32-P4.
 *
 * Плата Waveshare ESP32-P4-WIFI6-DEV-KIT, камера Waveshare RPi Camera (B), OV5647.
 * Камера в разъёме CSI (J4): MIPI CSI-2, 2 линии; управление по I2C SCL (GPIO8), SDA (GPIO7).
 *
 * Сейчас: проверка камеры при старте, просмотр в браузере (MJPEG) по Ethernet или Wi-Fi,
 * настройки изображения с сохранением в NVS; проверка динамика, микрофона, microSD и антенны
 * Wi-Fi через /api/test/... См. camera-qa-lab-docs.md, «Камера P4: прошивка».
 */
#include <inttypes.h>

#include "audio.h"
#include "board.h"
#include "camera.h"
#include "driver/i2c_master.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "net.h"
#include "nvs_flash.h"
#include "ota.h"
#include "sdcard.h"
#include "settings.h"
#include "web.h"

#define CAM_I2C_PORT 0
#define CAM_I2C_SCL  8  /* разъём CSI, контакт 13 */
#define CAM_I2C_SDA  7  /* разъём CSI, контакт 14 */
#define CAM_I2C_FREQ 100000
#define OV5647_ADDR  0x36
#define OV5647_PID   0x5647

static const char *TAG = "p4cam";

static bool read_reg16(i2c_master_dev_handle_t dev, uint16_t reg, uint8_t *val)
{
    uint8_t addr[2] = {reg >> 8, reg & 0xff};
    return i2c_master_transmit_receive(dev, addr, sizeof(addr), val, 1, 100) == ESP_OK;
}

/* Скан шины и chip ID сенсора. Возвращает PID или 0. */
static uint16_t check_i2c(i2c_master_bus_handle_t bus)
{
    bool has_cam = false;
    for (uint8_t a = 0x08; a < 0x78; a++) {
        if (i2c_master_probe(bus, a, 50) == ESP_OK) {
            ESP_LOGI(TAG, "I2C 0x%02x%s", a,
                     a == OV5647_ADDR ? "  OV5647" : a == 0x18 ? "  ES8311 (аудиокодек)" : "");
            has_cam |= (a == OV5647_ADDR);
        }
    }
    if (!has_cam) {
        ESP_LOGE(TAG, "CHECK I2C: FAIL, OV5647 (0x36) не отвечает: шлейф, его сторона или защёлка");
        return 0;
    }
    i2c_device_config_t dev_cfg = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = OV5647_ADDR,
        .scl_speed_hz = CAM_I2C_FREQ,
    };
    i2c_master_dev_handle_t dev;
    ESP_ERROR_CHECK(i2c_master_bus_add_device(bus, &dev_cfg, &dev));
    uint8_t hi = 0, lo = 0;
    bool ok = read_reg16(dev, 0x300a, &hi) && read_reg16(dev, 0x300b, &lo);
    i2c_master_bus_rm_device(dev);
    uint16_t pid = (hi << 8) | lo;
    if (!ok || pid != OV5647_PID) {
        ESP_LOGE(TAG, "CHECK I2C: FAIL, chip ID 0x%04x, ждали 0x%04x", pid, OV5647_PID);
        return 0;
    }
    ESP_LOGI(TAG, "CHECK I2C: OK, chip ID 0x%04x (OV5647)", pid);
    return pid;
}

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    i2c_master_bus_config_t bus_cfg = {
        .i2c_port = CAM_I2C_PORT,
        .scl_io_num = CAM_I2C_SCL,
        .sda_io_num = CAM_I2C_SDA,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = false, /* на плате подтяжки 2.2K */
    };
    i2c_master_bus_handle_t bus;
    ESP_ERROR_CHECK(i2c_new_master_bus(&bus_cfg, &bus));

    /* Сеть и страница поднимаются и без камеры: в /api/status будет видно, что сенсора нет. */
    ESP_ERROR_CHECK(net_start());

    uint16_t pid = check_i2c(bus);
    cam_settings_t s;
    settings_load(&s);
    bool cam_ok = pid && camera_start(bus, pid, &s) == ESP_OK;
    if (cam_ok) {
        ESP_LOGI(TAG, "CHECK CSI: камера запущена");
    } else {
        ESP_LOGE(TAG, "CHECK CSI: FAIL, камера не запустилась");
    }
    /* Звук и карта не обязательны: без них камера работает, ошибка только в логе и в /api/status. */
    audio_init(bus);
    sdcard_mount();
    board_start();
    ESP_ERROR_CHECK(web_start());

    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(10000));
        net_status_t ns;
        net_get_status(&ns);
        ota_check_trial(ns.eth_ip[0] || ns.wifi_ip[0]);
        if (cam_ok) {
            cam_stats_t st;
            camera_get_stats(&st);
            ESP_LOGI(TAG, "%ux%u capture %.1f fps, jpeg %.1f fps %.1f ms %" PRIu32 " B, err %" PRIu32 " drop %" PRIu32
                     " | eth %s wifi %s",
                     st.width, st.height, st.capture_fps, st.encode_fps, st.encode_ms, st.jpeg_bytes, st.errors, st.dropped,
                     ns.eth_ip[0] ? ns.eth_ip : "-", ns.wifi_ip[0] ? ns.wifi_ip : "-");
        }
    }
}
