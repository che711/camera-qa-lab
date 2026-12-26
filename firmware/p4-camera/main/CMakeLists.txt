idf_component_register(SRCS "main.c" "board.c" "camera.c" "net.c" "web.c" "settings.c" "audio.c" "sdcard.c" "recorder.c"
                            "ota.c"
                       INCLUDE_DIRS "."
                       EMBED_TXTFILES "www/index.html"
                       REQUIRES esp_driver_i2c esp_driver_jpeg esp_timer esp_http_server esp_netif esp_eth
                                esp_wifi esp_event nvs_flash esp_app_format app_update bootloader_support esp_psram
                                esp_driver_i2s esp_driver_sdmmc esp_driver_gpio esp_driver_gptimer esp_driver_tsens
                                sdmmc fatfs esp_ipa)

# Дату сборки даёт __DATE__ в board.c. Без этого она обновлялась бы, только когда меняется сам board.c.
file(GLOB sources CONFIGURE_DEPENDS "${CMAKE_CURRENT_LIST_DIR}/*.[ch]" "${CMAKE_CURRENT_LIST_DIR}/www/*")
list(REMOVE_ITEM sources "${CMAKE_CURRENT_LIST_DIR}/board.c")
set_source_files_properties(board.c PROPERTIES OBJECT_DEPENDS "${sources};${CMAKE_SOURCE_DIR}/CMakeLists.txt")
