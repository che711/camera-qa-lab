#pragma once

#include "esp_err.h"

/* HTTP on port 80: the page, the MJPEG stream, a snapshot, the JSON API. */
esp_err_t web_start(void);
