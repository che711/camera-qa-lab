# Tests to add: the camera, its API and the firmware

What the stand does not check yet, in the order of work. Tick a test when it is written and has passed on the camera.

The tests run on the real camera and go to `stand/video/`, into `make hil`. Every new test also gets a fault in the fake camera (`tests/video/fake_camera.py`): this proves that the test can fail.

## What is covered already

`make hil` has 61 tests (1 January 2027, camera firmware 1.7.0):

| File in `stand/video/` | Tests | What it checks |
|---|---|---|
| `test_settings.py` | 15 | modes, JPEG quality, flips, saturation, wrong values |
| `test_ota.py` | 7 | wrong and damaged files, a broken upload, rollback, a normal update |
| `test_restart.py` | 2 | the camera comes back after a restart, the model library works |
| `test_model_slots.py` | 9 | uploading a model, switching, damaged models, a model that crashes |
| `test_detect.py` | 17 | finding objects in a sent picture and in the camera's own frame |
| `test_search.py` | 9 | the camera looks for people by itself, the journal of events |
| `test_loss_only.py` | 1 | pauses in the video with packet loss |
| `test_events_network.py` | 1 | events get through an outage |

14 of the 30 requests of the camera have no test there: the web page and its icon, `/api/defaults`, the five `/api/test/...`, both `/api/record`, both `/api/files`, `/sd/...` and `/play/...`.

## 1. Bad requests to the API

New file: `test_api.py`. After every request the camera must still answer and must not have restarted (`uptime_s` in `/api/status` keeps growing).

"Likely fails" means that the fault was found by reading the code of 1.7.0 and has not been tried on the camera.

| Done | No. | What we send | What the camera must do | On 1.7.0 |
|---|---|---|---|---|
| [ ] | API-1 | 200 characters `[` in a row to `/api/settings` | answer 400 | likely fails: the stack overflows and the camera restarts |
| [ ] | API-2 | `{"quality": "high"}`, a word instead of a number | answer 400, the settings are the same | likely fails: answers 200 and changes nothing |
| [ ] | API-3 | the headers of a request without its body; at the same time another client asks for `/api/status` | answer the other client within 1 s | likely fails: it waits up to 5 s |
| [ ] | API-4 | "start recording" while a firmware update is being uploaded | answer 409, the update goes on | likely fails: the recording starts |
| [ ] | API-5 | a body of 2049 bytes, one more than allowed, and an empty body | answer 400 | should pass |
| [ ] | API-6 | `/api/defaults` after all settings were changed | 800×800, 50 fps, quality 90, both flips on, `fixed_color` on, the four picture controls at their defaults | should pass |
| [ ] | API-7 | bad file names to `/sd/`, `/play/` and `DELETE /api/files`: `../x`, `.hidden`, 65 characters | answer 400 | should pass |
| [ ] | API-8 | the name of a file that is not on the card, to the same three | answer 404 | should pass |

For API-4 send a firmware with one byte changed in the middle: the camera takes it whole and refuses it at the end, so it does not restart.

## 2. The camera did not crash during the tests

| Done | No. | What we do | What must be true |
|---|---|---|---|
| [ ] | CAM-1 | at the end of `make hil` compare `reset` and `uptime_s` with the restarts that the tests asked for | there were no other restarts |
| [ ] | CAM-2 | compare the free memory (`mem`) at rest, after the last restart and at the end | it is not running out |

## 3. Recording to the microSD card

New file: `test_recording.py`. Without a card in the camera these tests are skipped. They delete only the file they made.

| Done | No. | What we do | What the camera must do |
|---|---|---|---|
| [ ] | REC-1 | record 10 seconds, download the file, open it | the file opens, the frame numbers go in order |
| [ ] | REC-2 | play the same file through `/play/` | send its frames as video |
| [ ] | REC-3 | send a firmware update while recording | answer 409, the recording goes on |
| [ ] | REC-4 | delete the file that is being written | answer 409, the file stays |
| [ ] | REC-5 | ask for the card speed test while recording | answer 409 |
| [ ] | REC-6 | send "start recording" twice | go on with the same file, not begin a second one |
| [ ] | REC-7 | delete the finished file | the file is gone from the list, the others stay |

## 4. Video and picture

| Done | No. | What we do | What must be true |
|---|---|---|---|
| [ ] | VID-1 | cut the network for 5 seconds (the `tunnel` profile) | the video comes back within 6 s; in 20 recorded runs it took from 1.0 to 4.6 s |
| [ ] | VID-2 | take the `clean` recordings that every run makes anyway | at least 20 fps; in 45 recordings the usual rate was 34, the lowest 22 |
| [ ] | VID-3 | open the video four times at once, then close one of the first three | three get the video, the fourth gets 503; after one leaves, a new one gets the video |
| [ ] | VID-4 | change brightness, contrast and hue, with `fixed_color` off | the picture itself changes, not only the answer of the camera |

## 5. Updates under failures: v0.5

Every failure is repeated 10 times. After each one the camera must come back without a cable, give video and keep its settings.

| Done | No. | The failure | What the camera must do |
|---|---|---|---|
| [ ] | OTA-1 | the network is gone during the upload | stay on the old firmware, take the next update |
| [ ] | OTA-2 | the power is gone during the upload: at the start, in the middle, at the end | start the old firmware |
| [ ] | OTA-3 | the power is gone while the new firmware is on trial | go back to the old firmware |
| [ ] | OTA-4 | the new firmware crashes at the start | go back to the old firmware |
| [ ] | OTA-5 | the new firmware does not get on the network | go back to the old firmware after 3 minutes |
| [ ] | OTA-6 | the file is damaged or belongs to another project | refuse it and go on working; single cases are in `test_ota.py` already |
| [ ] | OTA-7 | a firmware spoiled on purpose: it confirms itself before it is on the network | the test must catch it |
| [ ] | OTA-8 | the new firmware hangs at the start | go back to the old firmware after 3 minutes; likely fails on 1.7.0: it stays silent until the power is cut |
| [ ] | OTA-9 | the new firmware gets on the network, but was built without the update password | go back to the old firmware at once; likely fails on 1.7.0: it confirms itself, and the next update needs a cable |

OTA-2 and OTA-3 need a relay that cuts the power of the camera.

## 6. Firmware code on the computer

These tests need no camera: the code is built with the usual compiler. They belong to the [firmware repository](https://github.com/che711/esp32p4-guard-camera), its CI runs the tests.

| Done | No. | What we check | Example |
|---|---|---|---|
| [ ] | PC-1 | the check of the settings, moved out of `web.c` and `camera.c` into a file of its own | quality 296 is refused, not turned into 40 |
| [ ] | PC-2 | reading JSON: deep, cut off, too long | 200 characters `[` give an error, not a crash |
| [ ] | PC-3 | the check of file names | `../x` is refused, `REC00001.AVI` is accepted |
