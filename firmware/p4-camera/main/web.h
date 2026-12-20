#pragma once

#include "esp_err.h"

/* HTTP на порту 80: страница, MJPEG-поток, снимок, JSON API. */
esp_err_t web_start(void);
