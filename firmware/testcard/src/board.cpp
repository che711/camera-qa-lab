// The board: firmware version, core load, the signal pin, temperature, reset reason.
#include <driver/temp_sensor.h>
#include <esp_system.h>
#include <esp_timer.h>

#include "app.h"
#include "pins.h"

// Raise the number when you change the firmware. platformio.ini puts in the build date.
const char FIRMWARE_VERSION[] = "1.16.0";

#ifndef BUILD_DATE
#define BUILD_DATE __DATE__
#define BUILD_TIME __TIME__
#define TEXT(x) x
#else
#define TEXT_(x) #x
#define TEXT(x) TEXT_(x)
#endif
const char FIRMWARE_BUILT[] = TEXT(BUILD_DATE) " " TEXT(BUILD_TIME);

// ---------------- core load ----------------
// The Arduino core is built with task time accounting off, so the load is measured by sampling: a timer looks at
// what each core is running. Anything but the idle task counts as busy.
// 997 us and not 1 ms: otherwise the sampling would run in step with the system tick that wakes up the tasks, and
// it would miss short work right after a tick.

static const int SAMPLE_US = 997, SAMPLES = 1000;  // the window is about a second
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

// ---------------- the signal instead of a motion sensor ----------------

static SemaphoreHandle_t signalLock;
static esp_timer_handle_t signalTimer;
static int64_t signalEnd = 0;  // esp_timer
static Signal signalState = {};

static void lowerSignal() {
  digitalWrite(PIN_SIGNAL, LOW);
  if (signalState.on) signalState.loweredUs = clockUs();
  signalState.on = false;
}

static void onSignalEnd(void*) {
  xSemaphoreTake(signalLock, portMAX_DELAY);
  if (esp_timer_get_time() >= signalEnd) lowerSignal();  // otherwise it was prolonged while this call was on its way
  xSemaphoreGive(signalLock);
}

static void signalBegin() {
  pinMode(PIN_SIGNAL, OUTPUT);
  digitalWrite(PIN_SIGNAL, LOW);
  signalLock = xSemaphoreCreateMutex();
  esp_timer_create_args_t args = {};
  args.callback = onSignalEnd;
  args.name = "signal";
  esp_timer_create(&args, &signalTimer);
}

void signalFor(uint32_t ms) {
  xSemaphoreTake(signalLock, portMAX_DELAY);
  esp_timer_stop(signalTimer);
  signalEnd = esp_timer_get_time() + ms * 1000LL;
  if (!ms) {
    lowerSignal();
  } else {
    digitalWrite(PIN_SIGNAL, HIGH);
    if (!signalState.on) signalState = {true, clockUs(), 0};
    esp_timer_start_once(signalTimer, ms * 1000LL);
  }
  xSemaphoreGive(signalLock);
}

Signal signalNow() {
  xSemaphoreTake(signalLock, portMAX_DELAY);
  const Signal s = signalState;
  xSemaphoreGive(signalLock);
  return s;
}

// ---------------- the rest ----------------

static uint32_t appBytes;
uint32_t appSize() { return appBytes; }

float chipTemp() {
  float t;
  return temp_sensor_read_celsius(&t) == ESP_OK ? t : NAN;
}

const char* resetReason() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return "power_on";  // the RST button too: the chip cannot tell them apart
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
  signalBegin();
  appBytes = ESP.getSketchSize();  // reads the whole firmware from flash, so only once
  temp_sensor_set_config(TSENS_CONFIG_DEFAULT());
  temp_sensor_start();
  for (int core = 0; core < 2; core++) idleTask[core] = xTaskGetIdleTaskHandleForCPU(core);
  hw_timer_t* timer = timerBegin(0, 80, true);  // 80 MHz / 80 = 1 us
  timerAttachInterrupt(timer, sampleCpu, false);
  timerAlarmWrite(timer, SAMPLE_US, true);
  timerAlarmEnable(timer);
}
