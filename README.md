  # camera-qa-lab

An automated hardware-in-the-loop stand for an ESP32-P4 IP camera: how the camera behaves on a bad network and during network failures, and later during update and power failures. There is a mode without hardware, and CI.

The stand also checks ML models: it compares a new version of the model with the one the camera uses now and decides whether the new one may be released. It does this on the computer and on the camera itself. The models will be trained in a separate project, `camera-ml-pipeline`.

[![CI](https://github.com/che711/camera-qa-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/che711/camera-qa-lab/actions/workflows/ci.yml) [![Spoiled models](https://github.com/che711/camera-qa-lab/actions/workflows/spoiled.yml/badge.svg)](https://github.com/che711/camera-qa-lab/actions/workflows/spoiled.yml)

**Status:** v0.1, v0.1.1, v0.2, v0.3, v0.4 and v0.4.1 are ready. Next comes v0.5: camera updates under failures. Every check of a model has an [HTML report](#quick-start), the [history of all versions](#the-history-of-the-versions) is in MLflow. Ready so far: the base of the stand (a common results format, bad network profiles, CI), the TestCard screen that is the picture source for the camera, the cases for the screen and for the ESP32-P4 camera, and the rail they stand on. The camera shows its picture in the browser (MJPEG) and updates over the network with rollback. The stand reads the tags from the camera and runs it over a bad network; there are [first results](#results) and an automatic firmware test, `make hil`, with an HTML report. Jenkins runs it by itself every morning. [The runs kept in git](https://che711.github.io/camera-qa-lab/), of the firmware and of the model, are published. Video reaches the browser through MediaMTX, for now without the camera: `make demo`. CI checks this same chain. The camera runs the model by itself and finds objects in a photo sent over the network and in its own frame, [half a second per photo](#the-model-on-the-camera). On the way from a file to the lens most of the quality is lost on the screen and the lens, not on the chip: [the four measurements](#where-the-quality-is-lost). `make model-pc` decides whether a new model may be released, and CI makes the same decision on every pull request: [what it found](#the-model-on-the-computer). `make model-chip` and `make model-camera` decide [the same on the camera itself](#the-release-decision-on-the-camera). The camera also looks for people by itself and reports them: [these events got through every network profile of the stand](#events-over-a-bad-network), even those that are too bad for the video.

![The stand inside its enclosure: the ESP32-P4 camera and the TestCard screen face each other on the rail](images/camera_lab_inside.png)

*A 3D model of the stand, the parts are highlighted with color. The front wall, an end panel and the roof of the enclosure are removed to show what is inside.*

## Plan

| Release | What we do |
|---|---|
| v0.1 | check the video over a bad network |
| v0.2 | check the ML model on the computer |
| v0.3 | check the same model on the camera |
| v0.4 | make a report: may the new model be released |
| v0.5 | check that the camera survives failures during an update |
| v0.6 | the camera guards any room: an alarm when a person, a car or an animal moves |
| v0.7 | make the camera ready for production; its firmware already has [a repository of its own](#the-plan-for-v07-a-repository-for-the-camera) |

Later: a battery camera, and with it the HC-SR501 motion sensor; MQTT and [wireless motion sensors](#the-plan-for-wireless-motion-sensors-after-v06), H.264, camera power, a fleet of ESP32-C3 boards for updates, an AI agent that edits the code, improvements to the video check.

### When a release is ready

| Release | Ready when | State |
|---|---|---|
| **v0.1** Video over a bad network | there are runs for all network profiles and a comparison of two firmware versions, `make hil` decides by itself whether the firmware is good enough, `make demo` works in CI | ready, 27 December 2026 |
| **v0.1.1** Reports and hardware tests | the `make hil` report shows the pauses next to the limit and is open to everyone on GitHub Pages; CI builds both firmwares; Jenkins has done a scheduled `make hil` by itself and kept its report | ready, 28 December 2026 |
| **v0.2** Model on the computer | CI rejects models that were spoiled on purpose and accepts a good one 10 times out of 10 | ready, 29 December 2026 |
| **v0.3** Model on the camera | there is a table of four measurements: the picture from a file and through the lens, the model on the computer and on the board. It shows where quality is lost | ready, 30 December 2026: [the table](#where-the-quality-is-lost) |
| **v0.4** Report and release decision | the HTML report has the decision, its reason and the worst pictures; the version history is in MLflow | ready, 31 December 2026: [the reports](https://che711.github.io/camera-qa-lab/) |
| **v0.4.1** Events over a bad network | the camera reports by itself that it sees a person; for every network profile the stand knows how many of these events arrive and how late | ready, 31 December 2026: [the table](#events-over-a-bad-network) |
| **v0.5** Camera updates under failures | every failure is repeated 10 times, and the camera always comes back without a cable; the test catches a firmware spoiled on purpose that confirms itself before it is on the network | later |
| **v0.6** The camera on guard | on the stand, with backgrounds the camera has not seen before, the alarm goes off for every person, car and animal that comes in and names it correctly; it stays silent for those that do not move, for other moving things and for a change of light; after a power loss the camera is on guard again; the same is checked live in at least three different rooms: everyone who comes in is noticed, the false alarms are counted | the camera firmware is written, 1.8.0; the checks on the stand and in real rooms are ahead |
| **v0.7** Ready for production | a new camera can be connected to any Wi-Fi without building the firmware; without the password it shows and changes nothing; it refuses firmware that is not signed by its author | later |

### The plan for v0.6: the camera on guard

Since firmware 1.8.0 the camera guards the room by itself. [How to use it](#the-camera-on-guard). The rule of the alarm:

| When | What starts the alarm | Why |
|---|---|---|
| it is light | motion **inside the box** of a person, a car or an animal | the model alone is sometimes wrong: in the tests it took a jacket for a person. A jacket does not move by itself |
| it is dark | nothing, there is no alarm | the camera sees nothing in the dark. It notices that it got dark and is on guard again when there is light |

For example, a door opens: "motion" in the journal, no siren. A dog comes in: the alarm "animal", the siren sounds and a video is recorded. 30 seconds of quiet: the alarm is over.

- **The guard is only in the camera.** The camera finds objects and sounds the alarm by itself, without the stand, the TestCard or a computer. The camera and the TestCard are two separate products, their firmwares have nothing to do with each other.
- **All motion.** The camera finds motion in the whole frame and writes every one in the journal. This works at every resolution of the camera, and so does the alarm.
- **A recording of the event.** When the alarm starts, the camera records a video to a folder of its own on the card, marked with who was found: a person, a car or an animal.
- **The siren** is on the page of the camera: whether it sounds, and a button that turns it on and off. The API does the same.
- **After any restart** the camera is on guard again, even if the guard was turned off by hand before.
- **Any room.** Nothing is tuned to one flat: after it is armed, the camera measures by itself how much the picture trembles when nothing moves, and it gets used to a chair that was moved. The thresholds are chosen on 60 rooms and checked on 100 others: [the numbers](#finding-motion-in-any-room).
- **No motion sensor.** The HC-SR501 comes into the project when a battery camera is developed, v0.6 does without it.
- **The guard is in files of its own.** The part that looks for motion does not touch the hardware: it gets a frame as an array of numbers and says where the picture changed. So the same code that runs on the camera can be built and tested on the computer, on recorded frames and in CI. Both the search for motion, [motion.c](https://github.com/che711/esp32p4-guard-camera/blob/develop/main/motion.c), and the rule of the alarm, [alarm.c](https://github.com/che711/esp32p4-guard-camera/blob/develop/main/alarm.c), are [tested this way](https://github.com/che711/esp32p4-guard-camera/tree/develop/tests) at every resolution.

The firmware of the camera:

| Step | State |
|---|---|
| 2. A rehearsal on the computer: how to find motion, on some rooms, then on others | done on 2 January 2027, [the numbers](#finding-motion-in-any-room) |
| 3. The camera firmware: motion, the alarm, the recording of the event, the siren with its button, settings, all at every resolution | written on 2 January 2027, firmware 1.8.0, checked on the board in front of the TestCard. Not checked yet: the sound of the siren, a power cut, a real room |
| 5. Live, in at least three different rooms, in daylight and with the lamps on, with the same firmware and settings: who was noticed, how many false alarms | later |

The check on the stand is separate work, the firmware knows nothing about it:

| Step | State |
|---|---|
| 1. The TestCard: a moving figure, the Guard screen | works on the board since 1 January 2027, firmware 1.16.1, seen through the camera too |
| 4. The stand: 100 people, cars and animals come into 100 rooms; still figures, other things, a change of light, darkness | later; `make hil` already turns the guard off by itself |

The TestCard moves a cut-out person, car or animal over a photo of a room and says when it came into sight. The Guard screen of the TestCard does it without the computer: an empty room, and after a pause somebody comes in. [How to run it](#quick-start).

### The plan for v0.7: a repository for the camera

With the guard the camera becomes a product, and this repository stays the stand that checks it:

- **The camera is open source.** Anyone who wants to can build one: the firmware is built from the source code, the case is printed from the files in the same repository.
- **The camera firmware** and the case of the camera moved to [esp32p4-guard-camera](https://github.com/che711/esp32p4-guard-camera) on 2 January 2027, with the history of their commits. There is one firmware, the guard is a setting in it.
- **The passwords** for Wi-Fi and for updates will be set in the settings of the camera, they will be neither in the firmware nor in the repository. This is not done yet.
- **The stand** stays here and checks the production version of the firmware, the same one that runs on an ordinary camera. [How it gets the firmware](#how-the-stand-gets-the-camera-firmware).

### The plan for wireless motion sensors, after v0.6

They are made of the HC-SR501, so they do not come before the battery camera. In v0.6 the camera guards only the room it sees. Wireless sensors add other rooms, and MQTT also sends the alarm to a phone or to Home Assistant. MQTT passes short messages over the network through a **broker**, a program that works like a post office. The release for this is not chosen yet, there is no code yet.

```text
HC-SR501 ─▶ ESP32-C3 ──Wi-Fi──▶ router ─▶ broker ─▶ camera ─▶ siren, recording, journal
```

- **The sensor** is an HC-SR501, an ESP32-C3 board and 5 V from USB in one case.
- **Its Wi-Fi is on only to send,** because a transmitter next to an HC-SR501 causes false alarms. For example, somebody comes into the kitchen at night: the board turns Wi-Fi on, sends "kitchen: motion", turns it off and does not listen to the sensor for about 10 seconds. The camera sounds the siren and writes "kitchen: motion" in the journal.
- **A sign of life.** Every 10 minutes the board says that it works. After 30 minutes of silence the camera writes in the journal that the sensor is lost.
- **The camera** gets new settings: the broker with its password, the list of sensors, and for each of them whether it is in the same room. The camera does not see another room, so there the sensor alone starts the alarm, by day too.
- **Without the router or the broker** the wireless sensors are silent, the camera itself stays on guard.

The times are a first guess, they are measured and chosen in step 3.

| Step | State |
|---|---|
| 1. The camera takes the signals of the sensors and sends the alarm through the broker; the computer plays the sensor | later |
| 2. The stand: how many signals are lost and how late they come, for every network profile | later |
| 3. The firmware of the sensor: whether its own Wi-Fi causes false alarms, how long it takes to send | later |
| 4. Live, in at least three different rooms, by day and by night, with the same settings | later |
| 5. The case of the sensor | later |

## How it works

```text
On hardware, make hil and runs over the profiles:
TestCard ──filmed by──▶ P4 camera ──MJPEG──▶ router ──▶ computer: netem ─▶ viewer ─▶ tag analysis

Without hardware, make demo:
a program draws the TestCard ─▶ ffmpeg (H.264) ─▶ MediaMTX ─▶ Chrome (WebRTC) ─▶ tag analysis

The model on the computer, make model-pc:
COCO photos ─▶ the current model and the new one ─▶ found, missed and false boxes ─▶ PASS, BLOCK or NOT ENOUGH DATA

The same on the camera, make model-chip and make model-camera:
COCO photos ─▶ over the network, or the TestCard and the lens ─▶ both models in turn on the P4 camera ─▶ the same three answers

Events, stand.events.run:
a person on the TestCard ──filmed by──▶ P4 camera with the model ──"I see a person"──▶ router ──▶ computer: netem ─▶ did it arrive, how late
```

- **Picture.** The camera films only the TestCard screen: both devices face each other on a printed [rail](hardware/stand/README.md), so the distance and the angle do not change. A [closed enclosure](hardware/enclosure-camera-lab/README.md) keeps the light of the room out.
- **Tag.** 20 times a second the TestCard changes an AprilTag, a tag similar to a QR code that holds the frame number. The numbers show which frames were lost and where the video froze.
- **Bad network.** It is simulated by `netem`, a part of the Linux kernel: it delays and drops packets. Only the camera's traffic is impaired, the rest of the computer's network works as usual. The profiles are in [scenarios/network/profiles.yaml](scenarios/network/profiles.yaml).
- **Model.** Both models look at the same photos, in the size the TestCard shows them, and the boxes are made from their answers the same way as on the board. The rules of the release are in [scenarios/detection/gate.yaml](scenarios/detection/gate.yaml), not in the code.

**Hardware, the same from v0.1 to v0.4.1:** a Waveshare ESP32-P4-WIFI6-DEV-KIT board with an OV5647 camera, a TestCard on an ESP32-S3 N16R8 with a 3.5" ILI9488 screen, a router, and a Linux computer connected to it by cable. How to assemble the cases and mounts is in the READMEs of the [hardware/](hardware/) folders.

**Why it is done this way:**

- **A screen instead of a live scene.** The right answer is known in advance, and every run is the same.
- **MJPEG for now, not H.264.** The camera has no H.264 stream yet. The numbers of the two formats cannot be compared: MJPEG runs over TCP, and with losses it freezes instead of breaking up.
- **Models are trained elsewhere.** The stand does not depend on who trained the model. The checking pictures are never used for training, otherwise the score would be too high.
- **The stand works out the release decision without a server,** so it works in CI too. MLflow only keeps the [history of the versions](#the-history-of-the-versions).

## Structure

```text
README.md        what this is, the scheme, how to run it, results
images/          pictures for the README files
Makefile         make help lists all commands
firmware/        testcard/; p4-camera/: the camera firmware, a submodule with a repository of its own; later fleet/
hardware/        cases and mounts for printing:
  testcard/              case of the TestCard screen
  stand/                 rail with end stops, feet, carriages, uprights, adapters; stand.3mf: the stand and the cases as a ready project for printing
  enclosure-camera-lab/  closed enclosure of the stand, with its own project for printing
  extras/                photodiode holder and wall pad
stand/common/    shared code: results format, netem profiles
stand/video/     the video check: reading the tags, runs over a bad network, video server and a viewer in the browser, the hardware tests
stand/detection/ the model check: running a model on the computer and on the camera, counting its mistakes, the release decision; COCO pictures and showing them on the TestCard
stand/events/    the camera reports people by itself: receiving its events over a bad network, and the same with the model on the computer
stand/guard/     for v0.6: a figure that moves over a room on the TestCard, the signal of a motion sensor, the scenes of the Guard screen; finding motion in frames recorded in 205 rooms
                 later ota/, power/ will appear next to it
sim/             the mode without hardware: a program instead of the camera and the TestCard, make demo
scenarios/       what the checks are made on and by which rules:
  network/profiles.yaml  bad network profiles
  detection/             lists of pictures with the right answers and licenses, the two models, the release rules, bad conditions
  events/                pictures for the runs of events: with one person and without people
  guard/                 scenes of the Guard screen; the rooms for finding motion and what happens in them
results/         results of all camera runs, the run of events and the chosen checks of the model
tests/           tests of the stand itself
.github/         CI
datasets/        COCO pictures: appears after make data or make model-data, not in git
ml/              downloaded models and the pictures for the TestCard, not in git
```

## Results

**What breaks the camera is packet loss and jitter. A narrow channel gets in the way only when the frame is too big for it.** Series of 2026-12-27, firmware 1.1.1, MJPEG 800×800. At JPEG quality 40 a frame is about 34 KB, at 90 about 145 KB:

| Network | Frames/s: 40 → 90 | Picture frozen: 40 → 90 |
|---|---|---|
| no impairment | 34 → 25 | 0 → 11 % |
| narrow channel: 2 Mbit/s, loss 0.1 %, delay 20 ms | 7 → 1.6 | 7 → 100 % |
| LTE in the countryside: 2 Mbit/s, loss 1 %, delay 80 ± 40 ms | 4 → 1.1 | 70 → 100 % |
| overloaded Wi-Fi: loss 2 %, delay 50 ± 30 ms, no rate limit | 3 → 0.6 | 98 → 100 % |

**The stand found a weak spot in the firmware.** After losing a packet the camera waited too long before sending it again, and the video stood still. The TCP timer was made five times faster, and the versions were compared at 2 % loss, 2026-12-25:

| Average over the runs | Old firmware, 8 runs | New, 6 runs |
|---|---|---|
| longest pause | 3.3 s | 1.0 s |
| time in pauses longer than 1 s | 32 % | 2 % |
| frames/s | 4.0 | 5.1 |

Long pauses became rare, but the video is still bad at such losses. In the series of 2026-12-27 a pause longer than 1.5 s happened in 2 runs out of 10. Now `make hil` will not let through a firmware that brings them back. The numbers are in the folders `*_loss_only_old` and `*_loss_only_new` in [results/video/](results/video/).

The camera gets over a 5 s outage by itself: the video comes back in 1–4.6 s, most often in 4.5.

**How to read these numbers:**

- "Picture frozen" means that no new frame appears for longer than 200 ms. The share of the time is shown.
- The camera is on 2.4 GHz Wi-Fi, the computer on 5 GHz of the same router, there are no other viewers.
- The first table shows the middle value (median) over runs of 30 s, for the narrow channel of 20 s: 10 with quality 40 and 9 with quality 90. All profiles are in the folders `*_profiles_q40` and `*_profiles_q90` in [results/video/](results/video/).

### The model on the computer

The model is YOLO11n from Ultralytics with a 320×320 input, prepared by Espressif for the ESP32-P4. It is checked on 2133 photos from COCO val2017 with 4367 people and cars, and on 1000 photos without people, cars, cats and dogs. The model was not trained on them. 2026-12-29:

- **Recall 61.5 %:** that many of the people and cars were found.
- **Precision 82.9 %:** that many of the boxes are around a real person or car.
- **6.1 false alarms** per 100 photos that have nothing to find.

**The model misses small objects, and motion blur hurts it most.** Recall for objects of different size, the size is the side of a square with the same area:

| Photo | All | Small, under 16 px | Medium | Large, 48 px and more |
|---|---|---|---|---|
| usual | 61.5 % | 10.1 % | 50.3 % | 87.2 % |
| 16 times less light, with noise | 52.6 % | 4.2 % | 38.5 % | 78.7 % |
| motion blur, 9 px | 47.6 % | 0.4 % | 21.9 % | 78.8 % |
| JPEG quality 20 | 51.0 % | 4.0 % | 38.1 % | 76.0 % |

**The check itself is checked too.** A stand that lets everything through looks the same as a stand with a good model on it. So it gets models that are spoiled on purpose. The numbers are changes against the good model:

| What is wrong with the model | Recall | Precision | False alarms per 100 photos | Decision |
|---|---|---|---|---|
| the input is not divided by 255 | **−61.2** | **−80.6** | **+13.8** | BLOCK |
| the numbers of the classes are shifted by one | **−61.5** | **−80.8** | −0.9 | BLOCK |
| certainty limit 0.6 instead of 0.25 | **−15.5** | +14.4 | −4.5 | BLOCK |
| certainty limit 0.1 instead of 0.25 | +6.7 | **−19.8** | **+7.1** | BLOCK |
| several boxes around one object | −0.4 | **−18.0** | +0.9 | BLOCK |
| red and blue are swapped | **−5.6** | +0.7 | −0.8 | BLOCK |
| nothing, the good model, 10 times | 0 | 0 | 0 | PASS |

The changes that stopped the model are in bold. No single rule is enough: a model that draws several boxes around one object finds as much as the good one, and only the precision gives it away.

**A model can pass all three rules and still be bad.** A model that does not see the right tenth of the photo lost only 1.6 points of recall. It was stopped by another check: a mirrored, slightly darker, brighter or shifted photo must not change the answer. In a mirror this model lost 4.04 % of its certain boxes with a limit of 4 %, the good one loses 2.17 %.

**How small a loss the stand notices.** The recall may fall by 3 points, and the check has an error of its own because the photos are chosen by chance. A loss of 1.7 points passed, a loss of 2.8 gave NOT ENOUGH DATA, a loss of 5.6 gave BLOCK.

These numbers are for the model on the computer. The same model on the chip, looking through the lens, finds less: [how much less](#where-the-quality-is-lost).

### The model on the camera

The camera runs the same YOLO11n, squeezed to int8: every number of the model takes one byte instead of four. The first check is 50 photos sent to the camera over the network, without the lens:

- **It sees the same picture.** The camera and the computer prepare the photo in the same way, number for number, in 50 of 50.
- **It draws the boxes in the same way.** The computer made boxes of the raw numbers of the camera and got the same ones, in 50 of 50.
- **It finds fewer objects.** 112 boxes were found by both, 31 only by the computer and 2 only by the camera. In people, cars, cats and dogs that is a recall of 53.8 % against 59.4 %. 50 photos with 106 objects are too few for a conclusion, [600 photos](#where-the-quality-is-lost) say more.

How long one photo takes, the middle of the measurements:

| | One core | Both cores |
|---|---|---|
| nobody watches the video | 0.47 s | 0.37 s |
| one viewer, 800×800, JPEG quality 90 | 0.81 s | 0.96 s |

This is the model alone. Preparing the photo and making the boxes add 12 ms, or up to 20 ms with a viewer. With a viewer the second core does not help: it is busy with the video.

#### Where the quality is lost

The same 600 photos go four ways, and the ways differ in one thing at a time. 30 December 2026, people and cars, 1198 objects, recall / precision:

| | Model on the computer | Model on the camera |
|---|---|---|
| **photo from a file** | **A** 61.5 % / 82.3 % | **B** 59.0 % / 81.5 % |
| **through the screen and the lens** | **C** 54.0 % / 85.4 % | **D** 52.8 % / 84.5 % |

**Most of it is lost on the screen and the lens, not on the chip.** The brackets hold the 95 % interval, that is, how much the number could be different on other photos:

| Change | Recall, points |
|---|---|
| A → B: the model squeezed for the chip | −2.5 [−3.7, −1.4] |
| A → C: the screen, the lens and the light | **−7.5** [−9.4, −5.8] |
| A → D: everything together, as on the device | −8.7 [−10.5, −6.9] |
| C → D: the squeezed model on the shots | −1.2 [−2.1, −0.2] |

- **The losses do not add up.** A part of what the squeezed model would lose is already lost in the lens.
- **Small objects suffer most.** From a file the computer finds 8.6 % of them, through the lens 4.1 %. Of the large ones it finds 86.6 % and 78.9 %.
- **The stand repeats itself.** Two runs in a row gave a recall of 53.8 % and 54.3 % on the computer, 53.2 % and 52.5 % on the camera. More than 2 points apart would mean that the stand has to be repaired first. The table is counted over both runs, all the answers are in [results/detection/](results/detection/2026-12-30T11-17-04Z_four_ways/).
- **It is a photo of a screen,** not of a real street, and the lens looks at it from close by.

#### The release decision on the camera

`make model-pc` checks the model before it is squeezed for the chip. The squeezed file is another one and may turn out worse, so it is checked on the camera: the current model and the new one work on it in turn, on the same 600 photos. The recall and the precision for people and cars may each fall by 5 points at most.

**The good model passes.** 30 December 2026, the current model against itself:

| | Recall, points | Precision, points | Decision |
|---|---|---|---|
| photos from files, `make model-chip` | 0 | 0 | PASS |
| through the lens, `make model-camera` | −0.5 [−1.9, +0.9] | −1.5 [−3.8, +0.9] | PASS |

From files the camera gave the same answers to all the 600 photos. Through the lens no two shots are the same, so the difference is not zero. There are four such runs of one model now, and in all 12 pairs the answer is PASS.

**The stand is checked on the camera too,** with models spoiled on purpose:

| What is wrong with the model | Recall, points | Precision, points | Decision |
|---|---|---|---|
| the input is 64 times too big | **−58.0** | **−11.0** | BLOCK |
| the numbers of the classes are shifted by one | **−59.0** | **−81.6** | BLOCK |
| certainty limit 0.6 instead of 0.25 | **−13.9** | +16.6 | BLOCK |
| the same through the lens | **−14.9** | +13.7 | BLOCK |
| red and blue are swapped | **−4.5** | +1.2 | NOT ENOUGH DATA |
| the same through the lens | **−5.6** | −0.5 | NOT ENOUGH DATA |
| certainty limit 0.1 instead of 0.25 | +6.9 | **−19.0** | BLOCK |

- **Both rules are needed.** With a limit of 0.1 the model finds more objects, so its recall is even better than that of the good one, but it draws many false boxes. Only the precision gives it away.
- **How small a loss of recall it notices.** Up to about 3.7 points pass, from about 6.4 it is BLOCK, in between the answer is NOT ENOUGH DATA, and that is not a release either. This is a calculation: random boxes were taken away from a real run.

### Events over a bad network

**The camera reported all the 300 people it was shown, on every network.** A bad network only makes the event late. If the video goes to the computer instead and the model works there, the answer is faster on a good network, but people get lost when the connection breaks. 31 December 2026, firmware 1.7.0:

| Network | Missed: camera | Missed: computer | Delay of the camera, s | Delay of the computer, s |
|---|---|---|---|---|
| no impairment | 0 of 30 | 0 of 30 | 0.76 / 0.98 | **0.01 / 0.06** |
| good Wi-Fi: loss 0.1 %, delay 20 ms | 0 of 30 | 0 of 30 | 0.70 / 0.98 | **0.05 / 0.09** |
| loss 2 %, delay 50 ms | 0 of 30 | 0 of 30 | 0.77 / 1.09 | 0.60 / 1.21 |
| LTE in the countryside: 2 Mbit/s, loss 1 %, delay 80 ± 40 ms | 0 of 30 | 0 of 30 | 0.79 / 1.08 | 0.74 / 1.40 |
| delay 50 ± 30 ms, packets out of order | 0 of 30 | 0 of 30 | 0.72 / 0.99 | 0.97 / 1.18 |
| overloaded Wi-Fi: loss 2 %, delay 50 ± 30 ms | 0 of 30 | 0 of 30 | **0.81 / 1.08** | 1.21 / 2.36 |
| weak 3G: 500 kbit/s, loss 1 %, delay 200 ± 80 ms | 0 of 30 | 1 of 30 | **0.95 / 1.39** | 2.30 / 3.54 |
| the channel narrows from 4 Mbit/s to 125 kbit/s | 0 of 30 | 1 of 29 | **0.73 / 1.01** | 0.91 / 7.64 |
| no connection for 5 s around every person | 0 of 30 | **19 of 30** | **3.56 / 5.53** | 6.26 / 7.65 |

- **Camera:** the model works on the camera, only the event goes over the network, nobody watches the video. **Computer:** the video goes over the network, the model works on the computer. The rule is the same: a person has appeared if one frame is at least 0.5 certain.
- **The delay** counts from the moment when the person is on the screen: the usual one (median) / 95 of 100 are faster. In the last row the computer has a delay only for the 11 people it found.
- **Why the camera is slower on a good network.** It looks at a frame every 0.6 s and thinks about it for half a second. The computer gets 34 frames per second and needs 23 ms for each.
- **Why the computer misses people.** The camera keeps an event until it gets through, but it does not keep the video: what it filmed without a connection is never sent. Of the people shown for 1 s during an outage the computer found none.
- **After an outage of 5 s** the event comes in 0.9 s, 3.6 s at worst. Now `make hil` checks it with a limit of 5 s; the first such run took 2.7 s at worst.
- **The video gets in the way of the events.** If somebody watches it on a channel of 125 kbit/s, the event waits behind the video and comes in 4.1 s instead of 0.9.

**How far to trust this.** 30 of 30 means that at least about 90 % of the events arrive on this network. The photos are easy on purpose, one clearly visible person in each: then a missed event is the fault of the network, not of the model. In real life the model will also miss people and report the same one again. The computer is imitated on the recorded video: the frames come when they really came, the speed of the model is measured. The numbers are in [results/events/](results/events/).

### Finding motion in any room

The code that looks for motion on the camera, [motion.c](https://github.com/che711/esp32p4-guard-camera/blob/develop/main/motion.c), is checked on the computer with frames from the camera: the TestCard shows a photo of a room and something happens in it. 2 January 2027, 205 different rooms, about half of them with a fixed exposure, the others with an automatic one. In how many rooms there was **motion**, a change anywhere in the frame:

| Motion | Must be | 60 rooms, tuning | 100 rooms, first count | the same, corrected | 45 new rooms |
|---|---|---|---|---|---|
| a person, a car or an animal comes in | every room | 60 | 100 | 100 | 45 |
| nobody is there | 0 | 0 | 0 | 0 | 0 |
| a figure stands still | 0 | 0 | 0 | 0 | 0 |
| a thing is moved or put there | every room | 60 | 99 | 100 | 45 |
| the light changes | 0 | 0 | 1 | 0 | 0 |
| it gets dark | 0 | 0 | 0 | 0 | 0 |

And an **alarm**, that is motion inside the box of a person, a car or an animal:

| Alarm | Must be | 60 rooms, tuning | 100 rooms, first count | the same, corrected | 45 new rooms |
|---|---|---|---|---|---|
| a person, a car or an animal comes in | every room | 53 | 85 | 85 | 40 |
| nobody is there | 0 | 0 | 0 | 0 | 0 |
| a figure stands still | 0 | 0 | 0 | 0 | 0 |
| a thing is moved or put there | 0 | 0 | 0 | 0 | 1 |
| the light changes | 0 | 0 | 0 | 0 | 0 |
| it gets dark | 0 | 0 | 0 | 0 | 0 |

- **Everyone who came in was noticed,** in all the 205 rooms, and there was no false motion in the 45 new ones. Nobody looked at the new rooms before the rule was final, and it has not changed since.
- **What was corrected.** In the 100 rooms the rule was wrong twice, both times because of overexposed places: it missed a bowl that was put down and took the light of a lamp for motion. The correction is the same for every room.
- **No alarm** means that the model did not see who came in: 27 of 205. It knows people best, 80 of 82, then dogs, 36 of 41, cats, 32 of 41, and cars, 30 of 41. In 6 of the 178 alarms the first name was wrong, a person instead of a dog, for example.
- **The false alarm** is a swinging backpack that the model took for a cat.
- **In real time,** 20 visits in 20 of the 100 rooms: motion in all 20, 0.32 s after the figure came into sight at the latest. The alarm in 16, usually after 1.3 s, 3.2 s at worst; in the other 4 the model saw nobody.
- **Darkness** begins when the brightest tenth of the frame is below 10 of 255 and ends at 20. Below 10 the model hardly finds anybody.

**How far to trust this.** These are photos on a screen: there are no real curtains, shadows or TV sets in them. Real rooms come in step 5.

**On the camera itself,** firmware 1.8.0, 2 January 2027. The guard works at every resolution: a person who walks across the screen starts the alarm, and the video goes to the card.

With the automatic exposure, in 24 different rooms on the screen and with the same settings everywhere, 19 of the 24 who came in started the right alarm: all 8 people, 7 of 9 animals, 4 of 7 cars. The other 5 were noticed, but the model did not recognize them. 25 things slid by, and there was no false alarm.

| Mode | One frame, nothing moves | One frame, somebody moves | The model | From one frame to the next |
|---|---|---|---|---|
| 800×640 | 41 ms | 162 ms | 548 ms | 99–218 ms |
| 800×800 | 52 ms | 204 ms | 562 ms | 100–242 ms |
| 800×1280 | 44 ms | 130 ms | 519 ms | 130–215 ms |
| 1280×960 | 59 ms | 178 ms | 625 ms | 100–218 ms |
| 1920×1080 | 85 ms | 160 ms | 598 ms | 139–209 ms |

The times were measured with the fixed exposure. "One frame" is the time of `motion.c`. It takes longer when somebody moves, because the model and the recording work at the same time. So the camera looks for motion 4 to 10 times a second and asks the model who it is up to twice a second, only while something moves.

In 15 minutes on guard a person, a dog and a cat crossed the screen 57 times: 56 alarms, no errors, no restarts. With three viewers, an alarm and a recording at the same time at least 229 KB of the internal memory stay free; the model is then 2 to 3 times slower. The bad network test passed on 1.8.0 with the guard on: the middle one of the three longest pauses is 0.78 s, allowed are 1.5 s.

### What the stand does not check

The stand checks the camera and how it copes with a bad connection. Everything runs in one local network, and a bad internet connection is simulated by `netem`, so you will not see here:

- failures and overload of a cloud server, thousands of cameras at once;
- connections through NAT and other people's networks;
- accounts, notifications and storage of recordings.

### Format

Every run leaves a `metrics.jsonl`, one line per measurement. `make hil` runs add a `junit.xml` that says whether the firmware passed, an `allure/` folder with the data for the HTML report and `clip.mp4`, the video from it:

```json
{"component": "video", "version": "p4-camera-4b5b34b", "commit": "5c776d6", "scenario": "lte_rural", "metric": "fps_mean", "value": 3.7, "run_id": "2026-12-25T19:17:48Z"}
```

| Field | What it is |
|---|---|
| `component` | component of the stand: `video`, `detection` |
| `version` | version of what was checked |
| `commit` | commit of the stand |
| `scenario` | scenario or network profile |
| `metric`, `value` | what was measured, with the unit in the name, and the result |
| `run_id` | start time of the run in UTC |

An extra or missing field is an error: CI checks all the files in `results/`.

Checks of a model go to `out/gate/`, those on the camera to `out/hil/`. They are not in git, and `make clean` leaves them in place. The chosen ones are kept in [results/detection/](results/detection/): the four measurements, a model that has passed and one that was stopped. Next to `metrics.jsonl` there are `predictions.jsonl`, all the boxes of the model, and `run.json`, the conditions: the checksums of the model and of the list of photos, the thresholds, the versions of the programs. `decision.json` and `report.txt` hold the decision, `report.html` shows the worst photos too. It has copies of the photos inside, and those belong to their authors on Flickr: do not publish it and do not put it into `results/`. The site makes its own report of the saved answers, with links instead of copies.

## Quick start

The stand (Python 3.11+):

```bash
make check                               # .venv environment, style, tests
.venv/bin/python -m stand.common.netem list                          # network profiles
.venv/bin/python -m stand.common.netem show tunnel --dev enx0 --ingress  # tc commands, without running them
```

Without the camera and the TestCard you can send video through the server to the browser and check that it got there (about 15 seconds). The command answers that the chain works if at least 95 % of the tags were read, at least 95 % of the numbers reached the browser and they are in order. Needs Linux x86-64, `ffmpeg` and Google Chrome:

```bash
make mediamtx                            # once: download the video server
make demo
```

Decide whether a new model may be released, about 3 minutes. The first time, half a gigabyte of COCO photos and the models are downloaded, every file is checked against its checksum:

```bash
make model-data                          # once: download the models and the photos
make model-pc
```

The answer is one of three, and only `PASS` ends with exit code 0:

| Decision | What it means |
|---|---|
| `PASS` | the new model is not worse than the current one, and small changes of a photo do not change its answer |
| `BLOCK` | it is worse than the rules allow |
| `NOT ENOUGH DATA` | the loss is so close to the limit that these photos cannot tell; do not release, add photos |

The last line that the command prints is the HTML report: the decision, its reason, every rule with its limit and the 20 photos where the new model does worst, with the right answer and the answers of both models. `make model-chip` and `make model-camera` below write it too. In CI it is in the files of the build, with links instead of the photos.

The two models are in [scenarios/detection/models.yaml](scenarios/detection/models.yaml): a link and a checksum for each. There is no new model yet, so both are the same file and the answer is `PASS`. To check your own file, a YOLO11n 320 with the same six outputs as the one from Espressif:

```bash
.venv/bin/python -m stand.detection.gate --candidate new.onnx
.venv/bin/python -m stand.detection.spoil       # the models spoiled on purpose, about 8 minutes
```

**From here on you need the hardware.** Turn on both boards and close the camera page in the browser: a second viewer takes a part of the bandwidth.

Open the Measure screen on the TestCard and check that the camera reads the tags:

```bash
curl -X POST "http://tcard.local/api/screen?name=measure"
.venv/bin/python -m stand.video.analyze --seconds 10
```

Run the camera over a bad network (about 8 minutes, only the camera's traffic is impaired):

```bash
sudo -v && .venv/bin/python -m stand.video.run
```

Check whether the camera firmware is good enough: the tests themselves say whether it passed (about 12 minutes):

```bash
make hil          # build the firmware, put it on the camera, run all the tests
make hil-camera   # only the tests, without the bad network, on the firmware that is on the camera: no sudo, about 5 minutes
```

| Test | What it checks |
|---|---|
| settings | every mode, JPEG quality, flips and saturation change the picture itself; wrong values are refused and change nothing |
| update over the network | the update is installed and confirmed; a new firmware that restarts too early is rolled back; a wrong password, a wrong or damaged file and a broken upload do no harm |
| restart | the camera comes back by itself with the same settings and video |
| ML model slots | a switch to another model survives a restart, and the way back works; a wrong password, a wrong or damaged file, a broken upload and a write over the active model do no harm; a model that gives wrong answers is not switched on, and after a model that crashes the camera the previous one goes on working |
| ML model | the camera runs the model from [models.yaml](scenarios/detection/models.yaml), and its answer to the test picture matches the reference number for number; it finds a drawn stop sign; a picture of a wrong size is refused; the model gets exactly the frame that the camera then gives to the computer; the video and the API go on while the model runs |
| events | the camera looks for people by itself and reports who came and who left, each once; the events are kept in its journal; after a restart the search is off |
| bad network | the longest pause at 2 % packet loss |
| events during an outage | the connection is cut off for 5 s around every person: every event arrives, not later than 5 s after the network is back |

`make hil` starts with the firmware. It builds [the firmware project](#how-the-stand-gets-the-camera-firmware) as it is now, with the changes that are not committed too, uploads the file if the camera runs another build, and waits until the camera has confirmed it. If the build fails, or the camera goes back to the old firmware, the tests do not start.

The update test uploads the firmware that is already on the camera, so the version does not change. If `build/p4-camera.bin` is from another build, the tests that install it are skipped. This can happen in `make hil-camera` and in Jenkins. The ML model tests write only to the slot that is not active. If it holds a real model, they are skipped and do not erase it. While one run uses the camera, a second one stops with the message `the camera is busy with another run`.

The camera may stay on guard: `make hil`, `make hil-camera`, `make model-chip` and `make model-camera` turn [the guard](#the-camera-on-guard) off by themselves, `make hil` also after every restart in the tests, and at the end put it back as it was.

The bad network test runs the profile with 2 % loss three times, finds the longest pause in each run and takes the middle one of the three. More than 1.5 s means that the firmware failed. The test itself sets JPEG quality 40 and opens the Measure screen, and then puts the previous camera settings back. The answer `error` instead of `failed` means that the measurement did not work out: for example, a board does not answer or the camera page is open.

See how the events of the camera get through every network profile, without and with a viewer of the video, about 1 h 45 min and up to 4 GB of video in `out/events/`. Then give the same video to the model on the computer, 6 minutes, the boards are not needed:

```bash
sudo -v && .venv/bin/python -m stand.events.run all --viewer both
.venv/bin/python -m stand.events.computer
```

Without arguments `stand.events.run` takes only the clean network, 5 minutes and no `sudo`.

Compare the model on the camera with the same model on the computer, 50 photos, about a minute. It needs the photos from `make model-data` and the [model on the camera](#firmware):

```bash
.venv/bin/python -m stand.detection.chip --dataset smoke-v1
```

Decide on the camera itself whether the new model may be released. The answers are the same as in `make model-pc`:

```bash
make model-chip      # photos from files, about 20 minutes, no TestCard needed
make model-camera    # through the screen and the lens, about 40 minutes: do not touch the stand
```

Both need the photos from `make model-data`, the current model on the camera and the password from `secrets.h`. The new model is the `candidate` with its field `chip` in [models.yaml](scenarios/detection/models.yaml). It goes to the slot that is not active, and afterwards the camera is as before: the same model works, and the slot has what it had. A model is released by you, not by the command. To check your own file, and to check the stand with spoiled models:

```bash
.venv/bin/python -m stand.detection.hil chip --candidate new.espdl --onnx new.onnx
.venv/bin/python -m stand.detection.spoil_chip chip      # about 70 minutes
```

Watch the camera for an hour on a good network, without `sudo`. Slow memory leaks and rare hangs do not show up in 5 minutes. The run fails if the camera restarted, the video broke off or more than 20 KB of memory was lost per hour:

```bash
.venv/bin/python -m stand.video.soak
```

Make an HTML report of the last `make hil`: the firmware version, the three pauses next to the limit, a chart and a clip of about 10 seconds around the longest pause: no loss on the left, 2 % loss on the right. It is one file, `out/report/index.html`, and opens in the browser without a server. Needs Java 8 or newer; the first time the command downloads [Allure](https://github.com/allure-framework/allure2), 30 MB:

```bash
make report
make report RUN=results/video/<run>      # the same for an older run that has an allure/ folder
```

`make hil` makes the clip itself, with `ffmpeg`. Without `ffmpeg` the test works as usual, only the report has no clip.

Jenkins on the computer of the stand runs `make hil` from `develop` every day at 8 in the morning and keeps the reports of the last 30 builds. It has no source code of the firmware, so it tests the one that is on the camera; your `make hil` gives it the same built file. Every test there opens to its log: the requests to the camera, its answers and the steps of the test. The same log is in the HTML report. The job is in [Jenkinsfile](Jenkinsfile). It never asks for a password: [jenkins/sudoers](jenkins/sudoers) allows the `jenkins` user only the network commands of the test.

The runs in `results/` are on the site: **[che711.github.io/camera-qa-lab](https://che711.github.io/camera-qa-lab/)**. It has every `make hil`, the events over a bad network, the four measurements of the model and the chosen checks of a new model. Every `make hil` and every check has its own report. GitHub Actions updates it when a run gets into `develop`. To look at the same site on your computer:

```bash
make site                                # out/site/index.html
```

To put a check of a model there, copy its folder without the ready report and without the answers of the computer. A line about it goes to `note.txt`:

```bash
RUN=<run>_camera                         # a folder from out/hil
mkdir -p results/detection/$RUN
cp -r out/hil/$RUN/{decision.json,report.txt,current,candidate} results/detection/$RUN/
rm -r results/detection/$RUN/*/*_camera_pc
```

Upload to the TestCard 120 COCO photos with people, cars, cats and dogs. The board keeps them itself and shows them without the computer:

```bash
make coco
```

Show pictures from the computer on the TestCard without saving them on the board, so there can be any number of them:

```bash
.venv/bin/python -m stand.detection.show ml/data/coco    # a folder or files
```

Move a person, a car or an animal over a photo of a room, so that only the figure changes and not the whole picture. Needs the TestCard firmware 1.14.0 and `make data` once:

```bash
.venv/bin/python -m stand.guard.scene                    # a person walks through a bedroom in 4 seconds
.venv/bin/python -m stand.guard.scene --figure 80666     # the same for a cat; the number is a photo from COCO val2017
.venv/bin/python -m stand.guard.scene --stop 5           # comes in, stands for 5 seconds, leaves
.venv/bin/python -m stand.guard.scene --signal 3         # only the signal of the motion sensor, 3 seconds
```

Find motion with the code of the camera before it gets into the camera. The TestCard shows a room where something happens, the camera shoots it, and the computer plays the frames through `motion.c`. Needs both boards and `make data`; the recording changes the exposure of the camera and the brightness of the TestCard and puts them back at the end:

```bash
.venv/bin/python -m stand.guard.record tune                      # 60 rooms, about an hour; check: 100 rooms, an hour and a half
.venv/bin/python -m stand.guard.record check --live 20           # 20 visits in real time, 6 minutes
.venv/bin/python -m stand.guard.motion out/guard/<run>           # the table, without the boards
.venv/bin/python -m stand.guard.motion out/guard/<run> --failed  # in which rooms it was wrong
```

Check a camera that is on guard without the computer. Upload the scenes once, 124 KB, then open **Guard** in the menu of the TestCard or on its page. Needs the TestCard firmware 1.15.0:

```bash
make guard
```

The screen goes in a circle: an empty bedroom and a person, a kitchen and a dog, a street and a car, then darkness with only the signal of the sensor. Each scene is quiet for 10 seconds, then somebody crosses the screen in 6 seconds. Since 1.16.0 the buttons on the page choose one scene or all in turn, and a pause from 1 to 10 seconds; on the display a touch on the right or left turns the scenes. The camera must keep silent while nobody is there and raise the alarm at every visit. The camera needs firmware 1.8.0 or newer.

Run the model behind the lens: the TestCard shows a photo, the camera shoots it and finds objects, then the computer finds them in the same frame. 600 photos, about 18 minutes. Do not touch the stand and close the camera page:

```bash
.venv/bin/python -m stand.detection.camera                        # --dataset smoke-v1: 50 photos, to see that it works
```

The run does not count if the screen moved by more than 2 pixels of the frame, if the frame shows another photo or if somebody changed the settings of the boards. Then put the four measurements side by side and see where the quality is lost. With the folders of two runs in a row the stand is checked too: their recall may differ by 2 points at most:

```bash
.venv/bin/python -m stand.detection.run --dataset hil-v1          # A: a photo from a file, the computer
.venv/bin/python -m stand.detection.chip --dataset hil-v1         # B: a photo from a file, the camera
.venv/bin/python -m stand.detection.losses out/detection/<run A> out/detection/<run B> out/detection/<run 1>_camera_{pc,chip} out/detection/<run 2>_camera_{pc,chip}
```

Find the screen of the TestCard in the camera frame by four AprilTags in its corners, and check that it does not move:

```bash
.venv/bin/python -m stand.detection.screen                # where the screen is
.venv/bin/python -m stand.detection.screen --seconds 600  # and how far it moves in 10 minutes
```

Download COCO pictures with boxes, 1.2 GB: 4000 in `train` for fine-tuning the model and 2133 in `val` only for checking it:

```bash
make data
```

Do not use the created `datasets/coco/data.yaml` for training: `val` is listed in it as the validation set, and the best version of the model would be chosen by it. Set aside a part of `train` for that.

### The history of the versions

The report compares two versions. What happened to all of them is kept in [MLflow](https://mlflow.org), a ready-made journal for models with a page in the browser. Its server is in the project that makes the models, [camera-ml-pipeline](https://github.com/che711/camera-ml-pipeline), and works on the same computer:

```bash
make mlflow          # in camera-ml-pipeline: the page is at http://127.0.0.1:5000
make history         # here: send all the checks from out/ that are not there yet
```

`make model-pc`, `make model-chip` and `make model-camera` send their check by themselves if the server runs. If it does not, they say so in the last line, and the decision is the same. Another address goes to the variable `MLFLOW_TRACKING_URI`.

| In MLflow | What it is |
|---|---|
| experiments `model-pc`, `model-chip`, `model-camera` | a run for each check: the numbers of the new model, the change and its interval, the decision with the reason, the checksums of the models and of the list of photos, the commit, the firmware, `report.html` |
| experiment `spoiled-models` | the same for the models spoiled on purpose |
| model `p4-camera-detector` | the versions, each is a pair of files, `.onnx` and `.espdl`, with its last checks. `champion` is the `current` model from [models.yaml](scenarios/detection/models.yaml), `candidate` is the `candidate`. `PASS` moves no alias: you release a model when you edit that file |

A check is not sent twice. If you decide again with `--saved`, the new decision replaces the old one. On the left of the page choose *Model training*: MLflow opens the pages for chat bots first.

### Before a new branch

A commit made after the pull request was merged stays in the old branch, and the new branch does not get its files. So first check that `develop` has everything:

```bash
git fetch
git log --oneline origin/develop..stage_11   # the name of the old branch instead of stage_11
```

No output: go on. If there are lines, these commits are not in `develop`, merge them first.

## Firmware

The Wi-Fi network is set in `secrets.h`, which is not in git. Copy the template and put in your own data.

**TestCard**, needs PlatformIO. Plug the cable into the COM (UART) connector: the display gets no power from the USB connector.

```bash
cd firmware/testcard
cp src/secrets.example.h src/secrets.h
pio run -e s3 -t upload        # the first time by cable
pio run -e s3_ota -t upload    # after that over Wi-Fi
```

Since 1.14.0 the TestCard can move a figure over a picture by itself and play a motion sensor:

```bash
curl -X POST --data-binary @room.jpg "http://tcard.local/api/show?name=room"    # the background, a JPEG, up to 320×480
curl -X POST --data-binary @figure.png http://tcard.local/api/figure            # the figure, a PNG with transparency, up to 320×368
curl -X POST "http://tcard.local/api/move?from_x=-100&from_y=100&x=320&y=100&ms=4000"
curl http://tcard.local/api/live                                                # scene: where the figure is, when it came into sight and left
curl -X POST "http://tcard.local/api/signal?ms=3000"                            # 3.3 V on GPIO4 for 3 seconds
```

`x` and `y` are the left top corner of the figure, in pixels of the part of the screen that the camera sees, 320×368. Without `from_x` and `from_y` the figure goes on from where it stands. The signal is for the battery camera: GPIO4 of the TestCard goes to GPIO22 of the camera and GND to GND. The camera firmware does not read GPIO22 yet.

**Camera**, needs ESP-IDF v6.1.1. Plug the cable into the "USB TO UART" connector.

```bash
git clone https://github.com/che711/esp32p4-guard-camera.git ../esp32p4-guard-camera    # once, next to this repository
cd ../esp32p4-guard-camera
cp main/secrets.example.h main/secrets.h
idf.py build
idf.py -p /dev/ttyACM0 -b 921600 flash monitor
```

After that the camera can be updated over the network, on its page. For this, set `OTA_PASSWORD` in `secrets.h`. If the new firmware does not come online within 3 minutes, the camera brings back the previous one by itself.

Since 1.9.0 the camera also asks for the password of its page, `WEB_PASSWORD` from the same file. The stand takes it from there by itself. In the `curl` commands below add it by hand: `curl -u camera:<password> …`. An upload needs both passwords.

**An ML model for the camera** is a separate `.espdl` file, not a part of the firmware. The camera has two slots for models, 3.9 MB each: one is active, the other keeps the previous model or takes the next one. In `../esp32p4-guard-camera`:

```bash
MODEL=coco_detect_yolo11n_320_s8_v1
curl -LO https://raw.githubusercontent.com/espressif/esp-dl/41044a0665fdd6639f98bf08b68c999744255cae/models/coco_detect/models/p4/$MODEL.espdl
PASS=$(sed -n 's/^#define OTA_PASSWORD *"\([^"]*\)".*/\1/p' main/secrets.h)
SUM=$(sha256sum $MODEL.espdl | cut -d' ' -f1)
ANSWER=b762ef9ae2875a1044049212e5c2f4a6c4dec531c8a26722d8c418239d90cbbb   # from scenarios/detection/models.yaml
curl -H "X-OTA-Password: $PASS" --data-binary @$MODEL.espdl "http://p4cam.local/api/model?slot=0&name=$MODEL&sha256=$SUM&answer=$ANSWER"
curl -X POST "http://p4cam.local/api/model/activate?slot=0"
curl http://p4cam.local/api/model      # what is in the slots
```

`answer` is what the model must answer to a test picture that the camera draws itself. The camera compares it before the switch and at every start, so a model that counts wrong is not used. If a model crashes or hangs the camera, the camera restarts once and does not start that model again.

Since 1.8.0 the guard uses the model all the time. Turn it off before the three kinds of requests below, or they are refused: `curl -d '{"on":false}' http://p4cam.local/api/guard`.

Find objects in any photo:

```bash
ffmpeg -i photo.jpg -vf scale=640:480 -f rawvideo -pix_fmt rgb24 photo.rgb
curl --data-binary @photo.rgb "http://p4cam.local/api/detect/image?w=640&h=480"
```

Find objects in what the camera sees now, in the whole frame or in a part of it, and take the same frame without compression, RGB565:

```bash
curl -X POST http://p4cam.local/api/detect/capture                          # the answer has frame_id
curl -X POST "http://p4cam.local/api/detect/capture?x=80&y=160&w=610&h=310"
curl -o frame.rgb565 "http://p4cam.local/api/detect/frame?id=<frame_id>"    # only the last frame is kept
```

Let the camera look for people by itself, since firmware 1.7.0, and hear at once who came and who left:

```bash
curl -d '{"on":true}' http://p4cam.local/api/detect       # off again: {"on":false}; it is off after a restart
curl -N "http://p4cam.local/api/detect/events?after=0"    # one line per event, the answer does not end
```

```
{"n":1,"event":"appeared","class":"person","score":0.881,"frame_id":732,"frame_us":26336420,"event_us":26839913}
```

A person has appeared if the model is at least 0.5 certain in one frame, and has gone after two frames in a row without that. The camera searches about 1.6 frames per second. It keeps the last 256 events, and each has a number: after a break in the network ask again with `after=` the number of the last event that came. If the first line has another `session`, the camera has restarted and counts from 1 again. While the search is on, other requests to the model are refused.

The slots appeared in firmware 1.4.0 together with a new partition table, and the table is not updated over the network. If `/api/model` answers with an empty `slots` list, flash the table once by cable; the settings and the firmware stay in place:

```bash
idf.py -p /dev/ttyACM0 partition-table-flash
```

CI builds both firmwares on every pull request and every push to `develop`.

| Board | Page | State for scripts |
|---|---|---|
| camera | <http://p4cam.local/> | `/api/status` |
| TestCard | <http://tcard.local/> | `/api/status` |

Both pages have a "Commands for the terminal" block with ready-made `curl` lines.

In VS Code open `camera-qa-lab.code-workspace`: PlatformIO will find the project in `firmware/testcard`.

### How the stand gets the camera firmware

The camera firmware is a separate project, [esp32p4-guard-camera](https://github.com/che711/esp32p4-guard-camera). The stand uses it in two ways:

| What | Where from |
|---|---|
| the source code: the stand builds `motion.c` to check [the search for motion](#finding-motion-in-any-room) | `firmware/p4-camera`, a **submodule**: this repository keeps only the number of one commit of the firmware, and git downloads that commit into the folder |
| the built file `build/p4-camera.bin` for `make hil`, and the passwords from `main/secrets.h` for everything that talks to the camera | `../esp32p4-guard-camera`, the folder next to this one. `make hil` builds the firmware there with ESP-IDF v6.1.1 from `~/esp/esp-idf-v6.1.1`. Other folders: `make hil FIRMWARE=<folder> IDF=<folder>` |

The folder `firmware/p4-camera` is empty after `git clone`, and it can be out of date after `git pull` or a change of the branch. This downloads the right commit:

```bash
git submodule update --init
```

Change the firmware only in `../esp32p4-guard-camera`. When a new version is on GitHub, move the stand to it:

```bash
git submodule update --remote firmware/p4-camera
git add firmware/p4-camera
git commit -m "Camera firmware 1.8.1"
```

### The camera on guard

Since firmware 1.8.0 the camera is on guard after every start. For the first 2.5 seconds it learns the room, then it looks for motion. The same is on its page, in the blocks **Guard** and **Events**:

```bash
curl http://p4cam.local/api/guard                                    # the state: motion, the alarm, the siren
curl -d '{"on":false}' http://p4cam.local/api/guard                  # off until the next restart; on again: {"on":true}
curl "http://p4cam.local/api/guard/journal?after=0"                  # all motion and all alarms
curl -d '{"on":false}' http://p4cam.local/api/siren                  # the siren off, the alarm and the recording go on
curl -d '{"siren_for":["person"]}' http://p4cam.local/api/guard      # it sounds only for people; also "vehicle", "animal"
curl -d '{"siren_volume":80}' http://p4cam.local/api/guard           # 0: silent
curl http://p4cam.local/api/events                                   # the videos of the alarms
curl -O http://p4cam.local/sd/events/00012-person.avi                # download one
curl -X DELETE "http://p4cam.local/api/events?name=00012-person.avi"
```

- **Nothing to set for a new room.** On guard the camera always picks the exposure and the colors by the light. The fixed exposure for the stand, `fixed_color` in `/api/settings`, works only while the guard is off. Which one works now: `exposure` in the same answer.
- **Quiet** means that no person, vehicle or animal moves. A curtain that goes on swaying is written in the journal and does not keep the alarm on.
- **The video** is in the folder `events` of the card, with a number and who was there: `00012-person-animal.avi`. The camera has no clock, so the page shows the time only for the events since the last restart. 10 frames a second, about 1.9 MB a second at 800×800: a 32 GB card holds about 4 and a half hours. After 5 minutes and after a change of the resolution the event goes on in the next file.
- **When the card is almost full,** with less than 500 MB free, the oldest events are deleted. Other recordings are never touched.
- **A recording started by hand** ends when an event begins, and its file is kept.
- **The journal** keeps 256 lines and is empty after a restart. The settings of the siren are saved.
- **A firmware update** while an event is recorded is refused. The page asks first, and after you agree the video ends and the update starts. In the terminal the same is `/api/ota?confirm=1`. While you record by hand there is no update at all.
- **The `make` commands of the stand** that need the model turn the guard off by themselves and put it back at the end.

## Licenses

Copyright © 2026 che711.

- Code: [AGPL-3.0](LICENSE). You may use, change and sell it. If you pass the program on to others or let them use your modified version over a network, publish its code under the same license. The stand checks the YOLO11n model, and Ultralytics requires AGPL-3.0 from projects with its models.
- The models and the COCO photos are not in the repository, the commands download them. The photos belong to their authors on Flickr: the license and the source of each one are in [photos.csv](scenarios/detection/photos.csv), and the site shows them under every photo.
- Versions released under MIT earlier stay under MIT.
- `hardware/`: [CC BY-SA 4.0](hardware/LICENSE). You may use and rework it if you credit the author; reworked versions go under the same license.
- Third-party libraries and firmware components are under their own licenses. The self-test model of the camera, `selftest.espdl`, was made by Espressif, [MIT](https://github.com/che711/esp32p4-guard-camera/blob/develop/main/models/LICENSE); the stand has a copy of it [with the same license](stand/common/models/LICENSE).
- **There is no ready firmware file for the camera, only the source code.** The firmware contains two Espressif libraries, `esp_video` and `esp_ipa`, whose license, "ESPRESSIF MIT", allows them only on Espressif products. AGPL-3.0 does not allow such a limit in a program that is passed on. A third library with this license, `esp_new_jpeg`, is downloaded together with ESP-DL, but nothing from it gets into the firmware. You can [build the firmware](#firmware) for your own board: the build downloads the libraries by itself. Do not pass on the built file, it also has your Wi-Fi password and the password for updates inside.
