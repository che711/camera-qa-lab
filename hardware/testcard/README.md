# TestCard case: how to assemble it

The TestCard is the screen that the camera films. Inside the case are a 3.5" ILI9488 display and an ESP32-S3 DevKitC-1 board. The board lies in a separate drawer, and the drawer is held by magnets to the inside of the back cover. On the outside the same magnets snap the case onto the [stand](../stand/README.md) or the [wall pad](../extras/README.md).

![Parts of the case one above another: the case face down at the bottom, the drawer for the board above it, the back cover with six magnet pockets on top](../../images/testcard_exploded.png)

*The case lies with its screen down, this is also how it is assembled. The labels are file names without `.stl`.*

## What to print

Everything is on plate 5 of the project [`full_stand_v5.3mf`](../stand/full_stand_v5.3mf) for the Bambu Lab A1 mini. A plate is one print job.

| Part | Quantity | What it is |
|---|---|---|
| `case_v2` | 1 | case with a window for the screen, printed face down |
| `case_v2_letters` | 1 | letters of the TestCard label, an inlay for a second color |
| `back_cover_v2` | 1 | back cover |
| `esp32_drawer` | 1 | drawer for the board |

No supports are needed. Bambu Studio may warn about "floating regions", that is normal.

**Color.** In the project the case and the letters are now assigned to one filament, so the label can hardly be seen. To make it stand out, assign another one to the letters. The drawer is on the second filament, its color does not matter. If your printer has a single spool, assign one filament to all the parts.

## What to buy

An insert is a knurled brass nut. It is melted into a hole in the part with a soldering iron, and the screw then holds in metal instead of plastic.

| What | Quantity | Where |
|---|---|---|
| M2 inserts for a Ø2.7 hole | 4 | posts of the display |
| M2 screws, not longer than 7.5 mm | 4 | display board. Longer ones would come out on the front |
| M3 inserts for a Ø4.3 hole | 4 | corner columns |
| M3 × 10 screws | 4 | back cover |
| Magnets 6 × 2 mm | 15 | cover 12, 2 per pocket; drawer 3, one each |

Before printing, compare your M2 inserts with the hole: there are similar ones for Ø3.2, they will not go into Ø2.7. The posts can be drilled out for them.

## Assembly

### 1. Test the electronics on the table

Solder the display and the board together following the table and [flash the firmware](../../README.md#firmware). Solder the wires straight to the board: with pin headers it will not fit into the drawer. Assemble the case once the screen and touch already work.

| Module pin | ESP32-S3 | Note |
|---|---|---|
| VCC | **5V** | not 3V3 |
| GND | GND | |
| CS | GPIO10 | |
| RESET | GPIO14 | |
| DC/RS | GPIO9 | |
| SDI(MOSI) | GPIO11 | together with T_DIN |
| SCK | GPIO12 | together with T_CLK |
| LED | GPIO8 | backlight |
| SDO(MISO) | **do not connect** | otherwise the touch screen gives random values |
| T_CLK | GPIO12 | together with SCK |
| T_CS | GPIO18 | |
| T_DIN | GPIO11 | together with SDI(MOSI) |
| T_DO | GPIO13 | |
| T_IRQ | GPIO17 | |

The four pins on the other side of the module are needed only for a microSD card: SD_CS to GPIO42, SD_MOSI to GPIO41, SD_MISO to GPIO40, SD_SCK to GPIO39. The stand works without a card too.

- **Check the labels on your own board:** on DevKitC-1 copies the order of the pins sometimes differs.
- **Do not use GPIO35, 36 and 37:** on the N16R8 board they are taken by the memory.
- The same numbers are in [`pins.h`](../../firmware/testcard/src/pins.h), they can be changed there.

### 2. Inserts

Melt the inserts in flush: M2 into the four low posts, M3 into the four corner columns.

### 3. Magnets

1. Put two magnets into each pocket of the cover, flush with the outer side. Turn all six pairs outward with the same pole, as on the camera case.
2. Put three magnets into the drawer, one in each place. First hold each one to the inside of the cover and make sure that it attracts.

### 4. Display

Lay the case face down. Lower the display with its glass into the window and its board onto the four posts, and fix it with the M2 screws. The window is shifted toward one edge, because the glass is not centered on the module. If the glass does not go in, turn the display around.

### 5. ESP32-S3 board

1. Slide the board into the drawer from the side with the tab: components toward the bottom of the drawer, USB-C connectors first. When it reaches the stop, the tab clicks and locks it from behind.
2. Lay the cover with its outer side down. Put the drawer on either of the two rows of magnets.
3. The end of the drawer without the tab must point toward the bottom end of the case. The other way round the drawer will not fit: it runs into the corner columns.

### 6. Cable and cover

1. Lead the USB cable out through the hole in the bottom end, that is the one **without** the label. This is where the stand leaves room for the cable.
2. Check which way the cover is turned. The magnet pockets are not in the middle: they must be **closer to the bottom end**. There it is 32.5 mm from the edge to the center of the nearest pocket, at the end with the label it is 38.5 mm. The screws fit in the reversed position too, but then the case will not sit on the ledge of the adapter on the stand: it is 6 mm short.
3. Fix the cover with four M3 screws.

## Power

Plug the cable into the **COM** connector (UART on some boards). On this board the display gets no power from the **USB** connector: the backlight is on, but the screen is gray. If you need the USB connector in particular, feed 5 V to the 5V and GND pins from a separate source. Do not solder the IN-OUT pad on the board closed in that case: 5 V would get into the USB port of the computer.

## More

Only the files for printing are in git. The source of the cover, `back_cover.sc`, is kept on the author's computer.

License: [CC BY-SA 4.0](../LICENSE).
