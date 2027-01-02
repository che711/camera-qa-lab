idf_component_register(SRCS "main.c" "board.c" "camera.c" "net.c" "web.c" "settings.c" "audio.c" "sdcard.c" "recorder.c"
                            "ota.c" "model.cpp" "model_slots.c" "search.c"
                            "motion.c" "alarm.c" "guard.c" "events.c" "siren.c"
                       INCLUDE_DIRS "."
                       EMBED_TXTFILES "www/index.html"
                       REQUIRES esp_driver_i2c esp_driver_jpeg esp_timer esp_http_server esp_netif esp_eth
                                esp_wifi esp_event nvs_flash esp_app_format app_update bootloader_support esp_psram
                                esp_partition esp_driver_i2s esp_driver_sdmmc esp_driver_gpio esp_driver_gptimer esp_driver_tsens
                                sdmmc fatfs esp_ipa mbedtls)

# ESP-DL needs the model at an address divisible by 16, EMBED_FILES does not promise that.
idf_component_get_property(espdl_dir espressif__esp-dl COMPONENT_DIR)
set(cmake_dir ${espdl_dir}/fbs_loader/cmake)
include(${cmake_dir}/utilities.cmake)
target_add_aligned_binary_data(${COMPONENT_LIB} models/selftest.espdl BINARY)

# These two do nothing but count, many times a second. The rest of the firmware is built for debugging.
set_source_files_properties(motion.c alarm.c PROPERTIES COMPILE_OPTIONS "-O2")

# The build date comes from __DATE__ in board.c. Without this it would change only when board.c itself changes.
file(GLOB sources CONFIGURE_DEPENDS "${CMAKE_CURRENT_LIST_DIR}/*.[ch]" "${CMAKE_CURRENT_LIST_DIR}/*.cpp"
     "${CMAKE_CURRENT_LIST_DIR}/www/*")
list(REMOVE_ITEM sources "${CMAKE_CURRENT_LIST_DIR}/board.c")
set_source_files_properties(board.c PROPERTIES OBJECT_DEPENDS "${sources};${CMAKE_SOURCE_DIR}/CMakeLists.txt")
