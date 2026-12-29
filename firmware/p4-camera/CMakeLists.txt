cmake_minimum_required(VERSION 3.16)

# Firmware version. Raise the number when you change the firmware: the stand tells the runs apart by it.
set(PROJECT_VER "1.4.0")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(p4-camera)
