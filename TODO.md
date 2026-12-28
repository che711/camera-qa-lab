## TODO

- [ ] Add on/off buttons to the web pages of the TestCard and the camera, to use as little power as possible while the stand is idle.
      Off: the TestCard turns its screen off, the camera stops capturing. Only Wi-Fi and the HTTP server keep running, so that the board can be turned on again from the page.
- [ ] Test the camera firmware code that does not touch the hardware on the computer, in CI, without the camera.
      Start with the check of the settings: move it out of `web.c` and `camera.c` into a file of its own, build it with the usual compiler and test it.
      Example: before 1.2.3 the camera took quality 296 and set 40. Such a test finds this in seconds, now only `make hil` on the camera does.
