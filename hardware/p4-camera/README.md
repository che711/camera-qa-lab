# P4 camera case: how to assemble it

A case for the Waveshare ESP32-P4-WIFI6-DEV-KIT board and the Waveshare RPi Camera (B). It has three parts: a frame and two removable covers. The camera is attached to the top lid, the board is clamped between the frame and the bottom cover. On the bottom there are six pockets with magnets: with them the case snaps onto the [stand](../stand/README.md) or the [wall pad](../extras/README.md).

The assembled case is 91.9 × 62.6 × 35.1 mm.

![Parts of the case one above another: the lid with the lens window on top, the frame with openings for the connectors in the middle, the cover with magnet pockets at the bottom](../../images/p4_camera_exploded.png)

*The labels are file names without `.stl`.*

## What to print

All three parts are on plate 6 of the project [`full_stand_v5.3mf`](../stand/full_stand_v5.3mf) for the Bambu Lab A1 mini. A plate is one print job.

| Part | Quantity | How to print |
|---|---|---|
| `case_frame`: frame | 1 | the file is already flipped with its top edge on the bed |
| `case_lid`: top lid | 1 | the file is already flipped with its outer side on the bed |
| `case_cover`: bottom cover | 1 | outer side on the bed, as in the file |

No supports are needed. Bambu Studio may warn about "floating regions", that is normal. The speaker clips on the top lid bend, so PETG is better for it than PLA.

## What to buy

An insert is a knurled brass nut. It is melted into a hole in the part with a soldering iron, and the screw then holds in metal instead of plastic.

| What | Quantity | Where |
|---|---|---|
| M2 inserts for a Ø3.2 hole, up to 5 mm long | 4 | columns of the frame, from below |
| M3 inserts for a Ø4.5 hole, up to 5.7 mm long | 4 | bosses of the frame, from above |
| M2 × 10 screws, head up to Ø4.2 | 4 | bottom cover and board |
| M3 × 12 screws | 4 | top lid. Not longer than 12.5 mm: the screw would hit the bottom |
| M2 × 4 or M2 × 5 screws | 2 | camera to the top lid |
| Magnets 6 × 2 mm | 12 | bottom cover, 2 per pocket |
| FFC cable: 15 contacts, 1 mm pitch, 100 mm, contacts on **opposite** sides | 1 | camera to the board |
| Speaker 30 × 20 × 6.8 mm | 1 | comes with the board |

## Assembly

### 1. Inserts

Melt the inserts in flush: four M2 into the columns of the frame from below and four M3 into the wide bosses from above.

### 2. Magnets

Put two magnets into each pocket of the bottom cover. Turn all six pairs outward with the same pole. Do the same on the TestCard cover, then both cases will fit one pad. If a magnet is loose, fix it with a drop of glue.

### 3. Camera into the top lid

1. Connect the flat cable to the camera.
2. Put the lens into the window of the lid from the inside. The camera connector must face the end with the buttons, the one opposite the RJ45.
3. From the outside, drive two M2 screws into the ears of the lens holder.

### 4. Board

1. Put the board into the frame from below, components up, connectors into the openings, until it stops against the columns.
2. Close it with the bottom cover. Its cutout must line up with the cutout of the frame for the microSD card.
3. Drive four M2 × 10 screws through the cover and the board into the columns.

### 5. Flat cable and speaker

1. The board must be **powered off**. Insert the flat cable from above into the **CAMERA** (CSI) connector. Next to it is an identical DSI connector, that one is for a display. The shiny contacts of the cable go to the contacts of the connector.
2. Fold the cable into a loop under the camera. The camera connector is offset by 16.5 mm from the board connector, so the cable has to be led sideways with two soft slanted bends. Do not crease it.
3. Snap the speaker into the socket of the lid, facing the grille. Plug its wire into the SPK connector of the board.

### 6. Top lid and focus

1. Put the lid on with its rim inside and drive in four M3 × 12 screws. If the lid does not sit down, do not force it with the screws: check how the flat cable lies.
2. Connect the camera and open <http://p4cam.local/> in the browser ([how to flash it](../../README.md#firmware)). Turn the lens through the window until the picture is sharp. The "Focus" block shows the sharpness in percent.

## What is where on the outside

| Side | What is there |
|---|---|
| end with three openings | RJ45 and two double USB-A |
| long side with oval windows | two USB-C, 3.5 mm jack, microphone holes |
| end with the buttons | BOOT and RST (press with a paper clip), cutout for the microSD card, place for an SMA antenna |
| top lid | lens, speaker grille, slot above the GPIO pins |

The microSD card goes in without disassembly, on the underside of the board, contacts up.

## Checks and limits

- **Height of the top lid.** The lid was recently raised by 5 mm so that it does not press on the flat cable. Before tightening the camera screws, check that the lens holder does not push against the plate.
- **An external antenna is optional.** From the factory the board works with the built-in one. For the SMA connector to work, the 0 Ohm resistor (size 0402) has to be moved from R99 to R65 before assembly, with R99 left empty. Otherwise the antenna only makes the connection worse.
- **The speaker, microphone, microSD and Wi-Fi** can be tested on the camera page, in the "Case test" block, without opening the case.

## If you need to change the model

The source `p4_camera_case.sc` is kept only on the author's computer: `*.sc` files are not in git. The script [`gen_hex_vents.py`](gen_hex_vents.py) draws the honeycomb vents for it, it is not needed for the assembly. The case dimensions that the honeycomb depends on are at the top of the script.

License: [CC BY-SA 4.0](../LICENSE).
