// Плата: версия прошивки, загрузка ядер, температура, причина перезагрузки.
#include <driver/temp_sensor.h>
#include <esp_system.h>

#include "app.h"

// Поднимайте номер, когда меняете прошивку. Дату сборки подставляет platformio.ini.
const char FIRMWARE_VERSION[] = "1.1.0";

#ifndef BUILD_DATE
#define BUILD_DATE __DATE__
#define BUILD_TIME __TIME__
#define TEXT(x) x
#else
#define TEXT_(x) #x
#define TEXT(x) TEXT_(x)
#endif
const char FIRMWARE_BUILT[] = TEXT(BUILD_DATE) " " TEXT(BUILD_TIME);

// ---------------- загрузка ядер ----------------
// Учёт времени задач в ядре Arduino выключен при его сборке, поэтому загрузку считаем выборкой:
// таймер смотрит, что выполняет каждое ядро. Занято — всё, кроме задачи простоя.
// 997 мкс, а не 1 мс: иначе выборка шла бы в ногу с системным тиком, по которому просыпаются
// задачи, и короткая работа сразу после тика в неё не попадала бы.

static const int SAMPLE_US = 997, SAMPLES = 1000;  // окно — около секунды
static TaskHandle_t idleTask[2];
static std::atomic<int> load[2];

static void IRAM_ATTR sampleCpu() {
  static int samples = 0, busy[2] = {};
  for (int core = 0; core < 2; core++) busy[core] += xTaskGetCurrentTaskHandleForCPU(core) != idleTask[core];
  if (++samples < SAMPLES) return;
  for (int core = 0; core < 2; core++) {
    load[core] = (busy[core] * 100 + SAMPLES / 2) / SAMPLES;
    busy[core] = 0;
  }
  samples = 0;
}

int cpuLoad(int core) { return load[core]; }

// ---------------- остальное ----------------

static uint32_t appBytes;
uint32_t appSize() { return appBytes; }

float chipTemp() {
  float t;
  return temp_sensor_read_celsius(&t) == ESP_OK ? t : NAN;
}

const char* resetReason() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return "power_on";  // и кнопка RST: чип их не различает
    case ESP_RST_SW: return "restart";
    case ESP_RST_PANIC: return "crash";
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT: return "watchdog";
    case ESP_RST_BROWNOUT: return "brownout";
    default: return "unknown";
  }
}

void boardBegin() {
  appBytes = ESP.getSketchSize();  // читает всю прошивку из flash, поэтому один раз
  temp_sensor_set_config(TSENS_CONFIG_DEFAULT());
  temp_sensor_start();
  for (int core = 0; core < 2; core++) idleTask[core] = xTaskGetIdleTaskHandleForCPU(core);
  hw_timer_t* timer = timerBegin(0, 80, true);  // 80 МГц / 80 = 1 мкс
  timerAttachInterrupt(timer, sampleCpu, false);
  timerAlarmWrite(timer, SAMPLE_US, true);
  timerAlarmEnable(timer);
}
