#pragma once
// Correction for the viewing angle of the display. The stand's camera is close and sees the left and right edges of the
// screen at different angles, and on this display the halftones depend on the angle: without the correction it sees the
// same gray 64 as 111 on the left and as 16 on the right. White, black and pure colors do not depend on the angle.
//
// The table was measured by the P4 camera on the stand, screen horizontal (LCD_ROTATION 1), brightness 100 %. With it the
// camera sees the wanted level with an error of about 2 out of 255. For another distance to the camera or another display
// it has to be measured again. To the eye, right in front of the screen, a corrected picture is darker on the left and
// lighter on the right.
#include <Arduino.h>

// [channel R, G, B][place across the width, every 60 pixels][wanted level, every 16] -> level for the display.
static const uint8_t CAMERA_VIEW[3][9][17] = {
    {
        {0, 12, 20, 26, 37, 46, 58, 75, 95, 111, 128, 146, 169, 190, 208, 225, 255},
        {0, 15, 26, 34, 45, 56, 72, 91, 111, 126, 143, 163, 184, 201, 216, 232, 255},
        {0, 19, 34, 43, 56, 71, 87, 107, 126, 141, 159, 178, 196, 209, 222, 236, 255},
        {0, 25, 44, 54, 70, 86, 102, 119, 139, 156, 174, 190, 205, 216, 227, 238, 255},
        {0, 32, 55, 67, 85, 101, 116, 131, 152, 169, 187, 200, 211, 221, 231, 241, 255},
        {0, 41, 66, 80, 98, 113, 128, 145, 165, 182, 197, 207, 216, 226, 234, 245, 255},
        {0, 52, 77, 92, 109, 125, 140, 157, 176, 192, 204, 212, 221, 230, 237, 247, 255},
        {0, 63, 88, 102, 119, 135, 149, 166, 185, 200, 211, 217, 225, 233, 239, 248, 255},
        {0, 71, 97, 110, 127, 143, 157, 172, 191, 207, 216, 221, 229, 235, 242, 248, 255},
    },
    {
        {0, 11, 19, 24, 35, 44, 53, 69, 83, 99, 118, 134, 156, 179, 202, 221, 255},
        {0, 15, 22, 31, 42, 52, 66, 83, 95, 111, 129, 147, 168, 190, 209, 227, 255},
        {0, 18, 27, 39, 49, 63, 80, 96, 107, 123, 140, 160, 181, 199, 215, 232, 255},
        {0, 23, 35, 47, 60, 76, 94, 109, 119, 135, 153, 172, 192, 207, 220, 236, 255},
        {0, 29, 44, 57, 73, 90, 107, 122, 132, 148, 166, 184, 200, 213, 225, 239, 255},
        {0, 36, 55, 70, 87, 103, 120, 135, 145, 160, 179, 194, 207, 218, 229, 241, 255},
        {0, 45, 67, 84, 101, 116, 132, 147, 158, 173, 190, 202, 213, 222, 233, 244, 255},
        {0, 58, 80, 97, 112, 128, 143, 158, 171, 184, 199, 208, 218, 227, 235, 247, 255},
        {0, 71, 92, 106, 121, 137, 152, 167, 181, 193, 206, 213, 222, 231, 238, 249, 255},
    },
    {
        {0, 12, 15, 22, 26, 34, 41, 43, 52, 64, 81, 95, 111, 130, 152, 182, 255},
        {0, 13, 19, 25, 32, 40, 48, 55, 68, 82, 97, 111, 127, 146, 168, 195, 255},
        {0, 15, 23, 31, 39, 48, 58, 70, 85, 98, 112, 126, 142, 162, 183, 205, 255},
        {0, 20, 29, 39, 48, 58, 72, 86, 100, 112, 127, 140, 157, 176, 195, 212, 255},
        {0, 25, 38, 48, 60, 73, 87, 100, 114, 127, 141, 154, 172, 189, 204, 219, 255},
        {0, 31, 49, 60, 73, 88, 101, 114, 127, 140, 154, 168, 184, 199, 212, 226, 255},
        {0, 40, 63, 74, 87, 101, 114, 127, 140, 153, 167, 181, 194, 207, 218, 231, 255},
        {0, 54, 77, 87, 99, 112, 126, 138, 153, 163, 178, 190, 202, 212, 222, 234, 255},
        {0, 67, 90, 97, 109, 121, 136, 148, 164, 172, 187, 198, 208, 216, 226, 235, 255},
    },
};

// The color for column x at which the camera will see (r, g, b).
static inline uint32_t cameraColor(int x, uint8_t r, uint8_t g, uint8_t b) {
  const uint8_t want[3] = {r, g, b};
  const int i = min(x / 60, 7), fx = min(x - i * 60, 60);
  uint32_t color = 0;
  for (int c = 0; c < 3; c++) {
    const int level = want[c] + (want[c] == 255);  // 255 is the last node, 256
    const int k = min(level / 16, 15), fl = level - k * 16;
    const uint8_t *a = &CAMERA_VIEW[c][i][k], *n = &CAMERA_VIEW[c][i + 1][k];
    const int left = a[0] * (16 - fl) + a[1] * fl, right = n[0] * (16 - fl) + n[1] * fl;
    color = color << 8 | (left * (60 - fx) + right * fx + 480) / 960;
  }
  return color;
}
