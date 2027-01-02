#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "driver/i2c_master.h"
#include "esp_err.h"

/* Audio of the board: the ES8311 codec (I2C 0x18 on the bus shared with the camera), I2S, the NS4150B amplifier
 * to the SPK connector. The amplifier is on only while there is sound: PA_CTRL (GPIO53). */
esp_err_t audio_init(i2c_master_bus_handle_t bus);
bool audio_ready(void);

/* A tone or a sweep in the background, the answer comes right away. freq_to > 0: a sweep from freq to freq_to
 * (logarithmic). volume 0..100. ESP_ERR_INVALID_STATE: a sound is already playing. */
esp_err_t audio_play_tone(int freq, int freq_to, int ms, int volume);

/* Stop the sound or the recording that is running now; it falls silent within 0.2 s. false: nothing was running. The
 * siren is not stopped by this, it has its own switch, siren.h. */
bool audio_stop(void);

/* A siren: a tone that goes up and down, for as long as go_on says so. It stops any other sound. Comes back when the
 * siren is silent. */
esp_err_t audio_siren(int volume, bool (*go_on)(void));

typedef struct {
    float rms_dbfs;   /* average level, dB relative to full scale */
    float peak_dbfs;
    int ms;           /* 0: stopped during the recording, there is no level */
    bool stopped;     /* audio_stop() cut the recording or its playback short */
} audio_level_t;

/* Record ms from the microphone and return the level; playback: then play the recording to the speaker.
 * Blocks while recording. */
esp_err_t audio_record(int ms, bool playback, int volume, audio_level_t *out);
