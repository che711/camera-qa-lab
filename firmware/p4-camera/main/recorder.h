#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

typedef struct {
    bool recording;
    char file[24];        /* имя последнего (или текущего) файла, "" — записей не было */
    uint32_t frames;
    uint64_t bytes;
    float seconds;
    float fps;            /* средние кадры в секунду в файле */
    char error[48];       /* почему запись остановилась сама, "" — остановили кнопкой */
    uint32_t recoveries;  /* сколько раз карта переподключалась во время записи */
} recorder_state_t;

/* Запись видео на microSD: те же кадры JPEG, что идут в браузер, в файл AVI (MJPEG)
 * /sdcard/REC00001.AVI, REC00002.AVI... Кадров в секунду столько, сколько успевает карта:
 * лишние кадры пропускаются, а частота в файле считается по факту, так что видео идёт
 * с правильной скоростью. Файл закрывается на 2 ГБ: дальше AVI 1.0 читают не все плееры. */
esp_err_t recorder_start(void);
esp_err_t recorder_stop(void);
bool recorder_active(void);
void recorder_get_state(recorder_state_t *st);
