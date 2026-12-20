idf_component_register(SRCS "main.c" "camera.c" "net.c" "web.c" "settings.c"
                       INCLUDE_DIRS "."
                       EMBED_TXTFILES "www/index.html"
                       REQUIRES esp_driver_i2c esp_driver_jpeg esp_timer esp_http_server esp_netif esp_eth
                                esp_wifi esp_event nvs_flash esp_app_format esp_psram)
