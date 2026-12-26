#pragma once
// LovyanGFX: ILI9488 (SPI, 18 бит на пиксель) + XPT2046 на общей шине SPI2 + ШИМ подсветки.
#define LGFX_USE_V1
#include <LovyanGFX.hpp>
#include "pins.h"

// Библиотека не задаёт гамму ILI9488, а с заводской средние тона в 2–2.5 раза темнее нужного. Эти значения
// подобраны по снимкам камеры: в центре экрана яркость идёт как уровень в степени 2.2.
struct Panel : lgfx::Panel_ILI9488 {
 protected:
  const uint8_t* getInitCommands(uint8_t listno) const override {
    static constexpr uint8_t gamma[] = {
        CMD_GMCTRP1, 15, 0, 3,  9,  12, 29, 15, 67, 203, 77, 8, 11, 15, 26, 31, 15,
        CMD_GMCTRN1, 15, 0, 15, 21, 3,  15, 9,  49, 53,  67, 0, 7,  11, 63, 55, 15,
        0xFF, 0xFF,  // конец списка
    };
    return listno == 1 ? gamma : Panel_ILI9488::getInitCommands(listno);
  }
};

class LGFX : public lgfx::LGFX_Device {
  Panel _panel;
  lgfx::Bus_SPI _bus;
  lgfx::Light_PWM _light;
  lgfx::Touch_XPT2046 _touch;

 public:
  LGFX() {
    {
      auto cfg = _bus.config();
      cfg.spi_host = SPI2_HOST;
      cfg.spi_mode = 0;
      cfg.freq_write = LCD_SPI_FREQ;
      cfg.freq_read = 16000000;
      cfg.spi_3wire = false;
      cfg.use_lock = true;
      cfg.dma_channel = SPI_DMA_CH_AUTO;
      cfg.pin_sclk = PIN_TFT_SCK;
      cfg.pin_mosi = PIN_TFT_MOSI;
      cfg.pin_miso = PIN_TFT_MISO;
      cfg.pin_dc = PIN_TFT_DC;
      _bus.config(cfg);
      _panel.setBus(&_bus);
    }
    {
      auto cfg = _panel.config();
      cfg.pin_cs = PIN_TFT_CS;
      cfg.pin_rst = PIN_TFT_RST;
      cfg.pin_busy = -1;
      cfg.panel_width = 320;
      cfg.panel_height = 480;
      cfg.offset_x = 0;
      cfg.offset_y = 0;
      cfg.offset_rotation = 0;
      cfg.readable = false;  // SDO дисплея не подключён: ILI9488 не отпускает MISO
      cfg.invert = LCD_INVERT;
      cfg.rgb_order = LCD_RGB_ORDER;
      cfg.dlen_16bit = false;
      cfg.bus_shared = true;  // на шине ещё тачскрин
      _panel.config(cfg);
    }
    {
      auto cfg = _light.config();
      cfg.pin_bl = PIN_TFT_BL;
      cfg.invert = false;
      cfg.freq = 12000;
      cfg.pwm_channel = 7;
      _light.config(cfg);
      _panel.setLight(&_light);
    }
    {
      auto cfg = _touch.config();
      // Грубые пределы до калибровки; после калибровки они не используются.
      cfg.x_min = 300;
      cfg.x_max = 3800;
      cfg.y_min = 300;
      cfg.y_max = 3800;
      cfg.pin_int = PIN_TOUCH_IRQ;
      cfg.bus_shared = true;
      cfg.offset_rotation = 0;
      cfg.spi_host = SPI2_HOST;
      cfg.freq = 1000000;
      cfg.pin_sclk = PIN_TFT_SCK;
      cfg.pin_mosi = PIN_TFT_MOSI;
      cfg.pin_miso = PIN_TFT_MISO;
      cfg.pin_cs = PIN_TOUCH_CS;
      _touch.config(cfg);
      _panel.setTouch(&_touch);
    }
    setPanel(&_panel);
  }
};
