#pragma once

#include <stdbool.h>

#define BOARD_CORES 2

/* Запускает датчик температуры и счёт загрузки ядер. Камере они не обязательны: не запустились —
 * в логе ошибка, в /api/status вместо чисел null. */
void board_start(void);

/* Загрузка ядра за последнюю секунду, %. -1 — данных нет. */
int board_cpu_load(int core);

/* Температура кристалла, °C. false — датчик не ответил. */
bool board_temp(float *celsius);

/* Почему плата запустилась: power_on, restart, crash, watchdog, brownout, usb, unknown. */
const char *board_reset_reason(void);

/* Дата и время сборки: "26.12.2026 11:40", часы компьютера. Номер версии — PROJECT_VER в CMakeLists.txt. */
const char *board_built(void);
