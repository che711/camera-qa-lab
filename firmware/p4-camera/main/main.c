/*
 * p4-camera, этап 0: проверка камеры.
 *
 * Плата Waveshare ESP32-P4-WIFI6-DEV-KIT, камера Waveshare RPi Camera (B), OV5647.
 * Камера в разъёме CSI (J4): MIPI CSI-2, 2 линии; управление по I2C SCL (GPIO8), SDA (GPIO7).
 *
 * Что делает:
 *   1. сканирует шину I2C и читает chip ID OV5647 (регистры 0x300A/0x300B, ждём 0x5647);
 *   2. запускает esp_video и берёт кадры с /dev/video0;
 *   3. раз в секунду печатает FPS, ошибки кадров и среднюю яркость.
 *      Закройте объектив ладонью: яркость должна упасть.
 */
#include <fcntl.h>
#include <inttypes.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include "driver/i2c_master.h"
#include "esp_err.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_video_device.h"
#include "esp_video_init.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "linux/videodev2.h"

#define CAM_I2C_PORT  0
#define CAM_I2C_SCL   8   /* разъём CSI, контакт 13 */
#define CAM_I2C_SDA   7   /* разъём CSI, контакт 14 */
#define CAM_I2C_FREQ  100000
#define OV5647_ADDR   0x36
#define OV5647_PID    0x5647
#define BUFFER_COUNT  3

static const char *TAG = "cam-check";

static bool read_reg16(i2c_master_dev_handle_t dev, uint16_t reg, uint8_t *val)
{
    uint8_t addr[2] = {reg >> 8, reg & 0xff};
    return i2c_master_transmit_receive(dev, addr, sizeof(addr), val, 1, 100) == ESP_OK;
}

/* Шаг 1: шина I2C и chip ID сенсора. Возвращает true, если OV5647 ответил. */
static bool check_i2c(i2c_master_bus_handle_t bus)
{
    int found = 0;
    bool has_cam = false;

    ESP_LOGI(TAG, "I2C scan: SCL GPIO%d, SDA GPIO%d", CAM_I2C_SCL, CAM_I2C_SDA);
    for (uint8_t a = 0x08; a < 0x78; a++) {
        if (i2c_master_probe(bus, a, 50) == ESP_OK) {
            ESP_LOGI(TAG, "  0x%02x%s", a,
                     a == OV5647_ADDR ? "  OV5647" : a == 0x18 ? "  ES8311 (аудиокодек)" : "");
            found++;
            has_cam |= (a == OV5647_ADDR);
        }
    }
    ESP_LOGI(TAG, "I2C: %d device(s)", found);
    if (!has_cam) {
        ESP_LOGE(TAG, "CHECK I2C: FAIL, OV5647 (0x36) не отвечает: шлейф, его сторона или защёлка");
        return false;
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
        return false;
    }
    ESP_LOGI(TAG, "CHECK I2C: OK, chip ID 0x%04x (OV5647)", pid);
    return true;
}

static void list_formats(int fd)
{
    for (int i = 0;; i++) {
        struct v4l2_fmtdesc d = {.index = i, .type = V4L2_BUF_TYPE_VIDEO_CAPTURE};
        if (ioctl(fd, VIDIOC_ENUM_FMT, &d) != 0) {
            break;
        }
        ESP_LOGI(TAG, "  format %d: %s", i, (char *)d.description);
    }
}

/* Шаг 2: кадры по MIPI CSI. Работает бесконечно, раз в секунду пишет статистику. */
static void check_csi(void)
{
    const int type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    int fd = open(ESP_VIDEO_MIPI_CSI_DEVICE_NAME, O_RDONLY);
    if (fd < 0) {
        ESP_LOGE(TAG, "CHECK CSI: FAIL, нет %s", ESP_VIDEO_MIPI_CSI_DEVICE_NAME);
        return;
    }

    list_formats(fd);

    struct v4l2_format fmt = {.type = type};
    ESP_ERROR_CHECK(ioctl(fd, VIDIOC_G_FMT, &fmt) == 0 ? ESP_OK : ESP_FAIL);
    struct v4l2_streamparm parm = {.type = type};
    ioctl(fd, VIDIOC_G_PARM, &parm);
    uint32_t pf = fmt.fmt.pix.pixelformat;
    ESP_LOGI(TAG, "stream: %" PRIu32 "x%" PRIu32 " %c%c%c%c, %" PRIu32 "/%" PRIu32 " s per frame",
             fmt.fmt.pix.width, fmt.fmt.pix.height,
             (char)(pf & 0xff), (char)((pf >> 8) & 0xff), (char)((pf >> 16) & 0xff), (char)(pf >> 24),
             parm.parm.capture.timeperframe.numerator, parm.parm.capture.timeperframe.denominator);

    struct v4l2_requestbuffers req = {.count = BUFFER_COUNT, .type = type, .memory = V4L2_MEMORY_MMAP};
    ESP_ERROR_CHECK(ioctl(fd, VIDIOC_REQBUFS, &req) == 0 ? ESP_OK : ESP_FAIL);

    uint8_t *buffers[BUFFER_COUNT];
    for (int i = 0; i < BUFFER_COUNT; i++) {
        struct v4l2_buffer buf = {.type = type, .memory = V4L2_MEMORY_MMAP, .index = i};
        ESP_ERROR_CHECK(ioctl(fd, VIDIOC_QUERYBUF, &buf) == 0 ? ESP_OK : ESP_FAIL);
        buffers[i] = mmap(NULL, buf.length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, buf.m.offset);
        ESP_ERROR_CHECK(ioctl(fd, VIDIOC_QBUF, &buf) == 0 ? ESP_OK : ESP_FAIL);
    }
    if (ioctl(fd, VIDIOC_STREAMON, &type) != 0) {
        ESP_LOGE(TAG, "CHECK CSI: FAIL, stream не стартовал");
        return;
    }

    uint32_t frames = 0, errors = 0, total = 0, bytes = 0;
    uint64_t luma = 0;
    bool reported = false;
    int64_t t0 = esp_timer_get_time();

    for (;;) {
        struct v4l2_buffer buf = {.type = type, .memory = V4L2_MEMORY_MMAP};
        if (ioctl(fd, VIDIOC_DQBUF, &buf) != 0) {
            ESP_LOGE(TAG, "DQBUF failed");
            vTaskDelay(pdMS_TO_TICKS(100));
            continue;
        }
        if (buf.flags & V4L2_BUF_FLAG_ERROR) {
            errors++;
        } else {
            frames++;
            total++;
            bytes = buf.bytesused;
            /* средняя яркость по каждому 64-му байту кадра */
            const uint8_t *p = buffers[buf.index];
            uint32_t sum = 0, n = 0;
            for (uint32_t i = 0; i < buf.bytesused; i += 64, n++) {
                sum += p[i];
            }
            luma = n ? sum / n : 0;
        }
        ioctl(fd, VIDIOC_QBUF, &buf);

        int64_t now = esp_timer_get_time();
        if (now - t0 >= 1000000) {
            ESP_LOGI(TAG, "fps %" PRIu32 ", errors %" PRIu32 ", frame %" PRIu32 " B, brightness %" PRIu64 "/255",
                     frames, errors, bytes, luma);
            if (!reported && total >= 10) {
                ESP_LOGI(TAG, "CHECK CSI: OK, кадры идут");
                reported = true;
            } else if (!reported && frames == 0) {
                ESP_LOGW(TAG, "CHECK CSI: кадров нет: проверьте шлейф");
            }
            frames = errors = 0;
            t0 = now;
        }
    }
}

void app_main(void)
{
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

    if (!check_i2c(bus)) {
        return;
    }

    esp_video_init_csi_config_t csi_cfg = {
        .sccb_config = {
            .init_sccb = false,
            .i2c_handle = bus,
            .freq = CAM_I2C_FREQ,
        },
        .reset_pin = -1, /* на плате нет: включение камеры подтянуто к 3V3 */
        .pwdn_pin = -1,
        .dont_init_ldo = false, /* MIPI PHY питается от LDO3, его включает драйвер */
    };
    esp_video_init_config_t video_cfg = {.csi = &csi_cfg};
    esp_err_t err = esp_video_init(&video_cfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "CHECK CSI: FAIL, esp_video_init: %s", esp_err_to_name(err));
        return;
    }

    check_csi();
}
