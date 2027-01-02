## TODO

- [ ] Add on/off buttons to the web pages of the TestCard and the camera, to use as little power as possible while the stand is idle.
      Off: the TestCard turns its screen off, the camera stops capturing. Only Wi-Fi and the HTTP server keep running, so that the board can be turned on again from the page.
- [ ] Test the camera firmware code that does not touch the hardware on the computer, in CI, without the camera.
      Start with the check of the settings: move it out of `web.c` and `camera.c` into a file of its own, build it with the usual compiler and test it.
      Example: before 1.2.3 the camera took quality 296 and set 40. Such a test finds this in seconds, now only `make hil` on the camera does.
- [ ] `make hil`: recording to the microSD card. There is no test of it yet.
      Record 10 seconds, download the file and check that it opens and that the frame numbers go in order, then delete only this file.
      While the camera is recording, it must refuse a firmware update (409).
- [ ] `make hil`: the video comes back after the network was gone.
      The `tunnel` profile cuts the connection for 5 seconds, `recovery_ms` says how long the video takes to come back.
      In 20 recorded runs it took from 1.0 to 4.6 s, so the limit can be about 6 s.
- [ ] `make hil`: the frame rate with no impairment.
      The `clean` recordings are already made in every run, but nothing is decided by them, so the run will not get longer.
      In 45 recordings the usual rate was 34 fps and the lowest 22. The limit must be careful, about 20 fps: the rate depends on the Wi-Fi too.
- [ ] `make hil`: several viewers at once.
      Three viewers get the video, the fourth one is refused (503). When one of the three leaves, a new viewer can take the place.
- [ ] `make hil`: the camera did not crash during the tests.
      At the end check that there were no restarts except the ones the tests asked for (`reset` and `uptime_s` in `/api/status`) and that free memory is not running out (`mem`).
      Compare the memory only after the last restart: a restart frees it.
- [ ] `make hil`: the rest of the settings: brightness, contrast, hue and the reset to defaults (`/api/defaults`).
      Brightness, contrast and hue must change the picture itself, not only the answer of the camera.
- [x] A run for an hour, apart from `make hil`: slow memory leaks and rare hangs do not show up in 5 minutes.
      Watch the frame rate, the pauses, free memory, restarts and Wi-Fi drops.
      Done 2026-12-29: `.venv/bin/python -m stand.video.soak`. It fails if the camera restarted, the video broke off or more than 20 KB of memory is lost per hour.
- [x] v0.2: tests that do not let a spoiled model through.
      Spoil the model on purpose in several ways: CI must reject every spoiled one and accept the good one 10 times out of 10.
      Done 2026-12-29: `.venv/bin/python -m stand.detection.spoil`, in CI the workflow "Spoiled models". All six spoiled ones got BLOCK, the good one got PASS 10 times out of 10.
- [ ] Add tests for checking microSD card
- [ ] Find out why the camera crashed on 2 January 2027 at about 09:11:52, firmware 1.7.0. It started again by itself, `reset` in `/api/status` was `crash`.
      It had worked for 67 minutes. The stand was recording rooms for the guard (`stand.guard.record tune`, room 298396) and had just asked for one more frame, most likely with `POST /api/detect/capture?cores=2`.
      The reason was not kept: saving a core dump is off in `sdkconfig`. Turn it on, or keep the log of the serial port, and repeat the same recording.
- [ ] Add ai reviewer and destroyer 
- [ ] 
