/*
 * p4-camera: an IP camera on an ESP32-P4 that guards a room by itself.
 *
 * Board: Waveshare ESP32-P4-WIFI6-DEV-KIT, camera: Waveshare RPi Camera (B), OV5647.
 * The camera is in the CSI connector (J4): MIPI CSI-2, 2 lanes; control over I2C, SCL (GPIO8), SDA (GPIO7).
 *
 * It does: a camera check at startup, viewing in the browser (MJPEG) over Ethernet or Wi-Fi, picture
 * settings saved in NVS; the guard: motion, who moves, the siren and a video of the event (guard.c); tests of the speaker, the microphone, the microSD card and the Wi-Fi antenna
 * via /api/test/... How to build: README.md, "Firmware".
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
#include "guard.h"
#include "model.h"
#include "model_slots.h"
#include "net.h"
#include "nvs_flash.h"
#include "ota.h"
#include "recorder.h"
#include "sdcard.h"
#include "search.h"
#include "settings.h"
#include "web.h"

#define CAM_I2C_PORT 0
#define CAM_I2C_SCL  8  /* CSI connector, pin 13 */
#define CAM_I2C_SDA  7  /* CSI connector, pin 14 */
#define CAM_I2C_FREQ 100000
#define OV5647_ADDR  0x36
#define OV5647_PID   0x5647

static const char *TAG = "p4cam";

static bool read_reg16(i2c_master_dev_handle_t dev, uint16_t reg, uint8_t *val)
{
    uint8_t addr[2] = {reg >> 8, reg & 0xff};
    return i2c_master_transmit_receive(dev, addr, sizeof(addr), val, 1, 100) == ESP_OK;
}

/* Bus scan and the sensor's chip ID. Returns the PID or 0. */
static uint16_t check_i2c(i2c_master_bus_handle_t bus)
{
    bool has_cam = false;
    for (uint8_t a = 0x08; a < 0x78; a++) {
        if (i2c_master_probe(bus, a, 50) == ESP_OK) {
            ESP_LOGI(TAG, "I2C 0x%02x%s", a,
                     a == OV5647_ADDR ? "  OV5647" : a == 0x18 ? "  ES8311 (audio codec)" : "");
            has_cam |= (a == OV5647_ADDR);
        }
    }
    if (!has_cam) {
        ESP_LOGE(TAG, "CHECK I2C: FAIL, OV5647 (0x36) does not answer: the cable, its side or the latch");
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
        ESP_LOGE(TAG, "CHECK I2C: FAIL, chip ID 0x%04x, expected 0x%04x", pid, OV5647_PID);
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
        .flags.enable_internal_pullup = false, /* the board has 2.2K pull-ups */
    };
    i2c_master_bus_handle_t bus;
    ESP_ERROR_CHECK(i2c_new_master_bus(&bus_cfg, &bus));

    /* The network and the page come up without the camera too: /api/status will show that there is no sensor. */
    ESP_ERROR_CHECK(net_start());

    uint16_t pid = check_i2c(bus);
    cam_settings_t s;
    settings_load(&s);
    camera_auto_exposure(true); /* for the guard, which starts below: the picture is right from the first frame */
    bool cam_ok = pid && camera_start(bus, pid, &s) == ESP_OK;
    if (cam_ok) {
        ESP_LOGI(TAG, "CHECK CSI: camera started");
    } else {
        ESP_LOGE(TAG, "CHECK CSI: FAIL, the camera did not start");
    }
    /* Sound, the card and the model are optional: the camera works without them, the error is only in the log and in
     * /api/status and /api/model. */
    audio_init(bus);
    sdcard_mount();
    recorder_init();
    model_self_test();
    model_slots_init();
    search_init();
    guard_init();
    board_start();
    /* After any restart the camera is on guard, whatever was before it. */
    err = guard_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "CHECK GUARD: FAIL, %s", esp_err_to_name(err));
    }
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
