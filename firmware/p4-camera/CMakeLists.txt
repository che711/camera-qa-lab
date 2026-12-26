cmake_minimum_required(VERSION 3.16)

# Версия прошивки. Поднимайте номер, когда меняете прошивку: по нему стенд отличает прогоны.
set(PROJECT_VER "1.0.0")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(p4-camera)
