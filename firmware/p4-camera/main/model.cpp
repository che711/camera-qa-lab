/*
 * ML models on the chip, with the ESP-DL library.
 *
 * So far only the self-test. models/selftest.espdl is an example of Espressif (MIT): three small layers, with an
 * input and the right output inside. Source: esp-dl, examples/tutorial/how_to_load_test_profile_model.
 */
#include "model.h"

#include "dl_model_base.hpp"
#include "esp_log.h"
#include "esp_timer.h"

extern const uint8_t selftest_espdl[] asm("_binary_selftest_espdl_start");

static const char *TAG = "model";
static bool s_ok;

bool model_self_test(void)
{
    int64_t t0 = esp_timer_get_time();
    dl::Model model((const char *)selftest_espdl, fbs::MODEL_LOCATION_IN_FLASH_RODATA);
    s_ok = model.test() == ESP_OK;
    if (s_ok) {
        ESP_LOGI(TAG, "CHECK ESP-DL: OK, %.1f ms", (esp_timer_get_time() - t0) / 1e3);
    } else {
        ESP_LOGE(TAG, "CHECK ESP-DL: FAIL, the answer of the test model is wrong");
    }
    return s_ok;
}

bool model_self_test_ok(void)
{
    return s_ok;
}
