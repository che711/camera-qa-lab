# Stand: how to assemble the rail and the mounts

The camera and the TestCard screen face each other on a printed rail 300 mm long. Each device stands on its own "tower" of three parts:

- the **carriage** moves along the rail and sets the distance;
- the **upright** is screwed to the carriage;
- the **adapter** moves up and down the upright and sets the height. The case snaps onto it with magnets.

![Parts of the stand separately: two rail segments with a scale, end stops, feet, carriages, lock knobs, uprights and adapters](../../images/stand_exploded.png)

*The labels are file names without `.stl`.*

## Choose a variant first

| Variant | Feet `rail_foot` | Adapters | Height on the scale of the upright |
|---|---|---|---|
| Open stand on a table | needed | from this folder | 83–120, start with 85 |
| [Large enclosure v5](../enclosure-v5/README.md) | not needed | from this folder | 83–85 |
| [Narrow Camera Lab enclosure](../enclosure-camera-lab/README.md) | not needed | **different ones**, from the folder of the enclosure | 100 |

Without an enclosure the light in the room must be the same from run to run.

## What to print

[`full_stand_v5.3mf`](full_stand_v5.3mf) is a Bambu Studio project for the A1 mini. It holds the whole stand, the v5 enclosure and both cases on 26 plates. A plate is one print job.

| Plate | What is on it |
|---|---|
| **1** | rail `rail_segment_1`, `rail_segment_2` and two end stops `rail_end_stop` |
| **2** | two carriages `carriage`, two knobs `lock_knob`, adapters `adapter_camera` and `adapter_testcard`, a [wall pad](../extras/README.md) |
| **3** | two uprights `upright` |
| **4** | three feet `rail_foot`, only for the open stand |
| 5 | [TestCard case](../testcard/README.md) |
| 6 | [camera case](../p4-camera/README.md) |
| 7 | [photodiode holder](../extras/README.md) |
| 8–26 | [v5 enclosure](../enclosure-v5/README.md) |

For this folder you need plates 1–4. No supports are needed.

- **Start with a test piece.** In the slicer, cut off 20–30 mm of the rail, print it and one carriage. The carriage must move without effort and without play.
- **The digits on the rail** are assigned to the second filament in the project. If your printer has a single spool, assign one filament to all the parts of plate 1.
- **The adapters** are printed standing on a small base. Turn on an 8 mm brim for them.
- **If you change a part,** update both the STL and the project: the `.3mf` holds copies of the parts.

## What to buy

An insert is a knurled brass nut. It is melted into a hole in the part with a soldering iron, and the screw then holds in metal instead of plastic.

| What | Quantity | Where |
|---|---|---|
| M3 inserts for a Ø4 hole, up to 6 mm long | 8 | rail: ends 4, top 4 for the carriages |
| M4 inserts, outer Ø 5.6–6, up to 6 mm long | 14 | carriages 5 each, adapters 2 each |
| M3 × 12 screws, socket head | 4 | end stops. Not longer than 16 mm |
| M3 × 16 screws | 4 | carriages to the rail |
| M4 × 12–20 screws, countersunk head | 8 | uprights to the carriages |
| M4 × 20 screws, socket head, and M4 washers | 4 + 4 | adapters to the uprights. Not longer than 22 mm |
| M4 × 25 bolts, hex head | 2 | carriage locks |
| Magnets 6 × 2 mm | 24 | adapters, 2 per pocket |
| Zip ties 2.5 mm wide | 4–6 | cables |

**For the open stand** add six M3 inserts and six M3 × 12 screws for the feet and six self-adhesive Ø10 mm pads. **For an enclosure** you need the same six inserts at the bottom, and its README lists the screws.

## Assembly

### 1. Inserts

Melt all the inserts in flush:

- **Rail, ends:** two M3 into the outer end of each segment.
- **Rail, top:** M3 into the holes for the carriages. For the positions from step 6 these are 20 and 60 (or 30 and 70) for the camera, 180 and 220 for the TestCard.
- **Rail, bottom:** M3 into the holes 10, 30, 140, 160, 270 and 290. Both the feet and the enclosure need them.
- **Carriage:** four M4 from above and one into the side.
- **Adapter:** two M4 from the back, where the tenon sticks out.

### 2. Magnets

Put two magnets into each pocket of the adapter. First hold them to the cover of the case: they must attract, not repel.

### 3. Rail

1. Put the tenons of the first segment into the slots of the second. The digits must run in order: 20–140, then 160–280. If the joint is loose, add a drop of glue.
2. Go over the joint of the ridge with sandpaper so that the carriage does not catch on it.
3. **For the open stand:** screw three feet to the bottom at the holes 10 and 30, 140 and 160, 270 and 290. The middle foot pulls the joint together. Stick on the pads.

### 4. Carriages and end stops

1. Put the head of an M4 × 25 bolt into the knob `lock_knob`, fix it with a drop of glue and screw it into the side of the carriage. This is the lock: it presses against the ridge and holds the carriage anywhere.
2. Slide both carriages onto the ridge. The two marks on the side of the carriage must be on the side of the scale, the knob on the other side.
3. Close both ends with the end stops, two M3 × 12 screws each. For an enclosure, do this before the rail goes into the tray.

### 5. Uprights and adapters

1. Screw the uprights to the carriages with four countersunk M4 screws. The gussets face the end of the rail, the vertical slot faces the other carriage. The uprights are identical, the second one is just turned around.
2. Put the tenon of the adapter into the slot. From behind, drive two M4 × 20 screws with washers through the slots, but do not tighten them.
3. Set the mark of the adapter to the height you need on the scale of the upright and tighten. The longest mark of the scale is 85.

`adapter_camera` goes at the start of the scale, `adapter_testcard` at the end. The names are on the side faces.

### 6. Distance

Look at the mark of the carriage that faces the other device. It shows where the back of the case is.

- **Camera:** 52 or 62.
- **TestCard:** 188.

Fix each carriage with two M3 × 16 screws from above, through the holes of the upright. The rear screw goes between the gussets. The screws fit only if the mark shows a number that ends in 2 or 8. Anywhere else, fix the carriage with the lock alone.

Example: 188 − 52 = 136 mm between the backs of the cases. The cases themselves take up 35.1 + 30.5 mm, so about 70 mm are left from the camera to the screen.

### 7. Devices

1. **Camera:** bottom to the adapter, the lens **below** the middle of the case. The RJ45 ends up at the top, the buttons and the microSD card at the bottom. In the narrow Camera Lab enclosure it is the other way round: RJ45 down.
2. **TestCard:** screen toward the camera, label at the top.
3. Put each case on the ledge of its adapter, the magnets will pull it in.
4. Tie the cables to the upright and the carriage with zip ties so that they do not pull on the case.

### 8. Adjusting by the picture

Open the camera picture: <http://p4cam.local/>. The center of the TestCard screen must be in the center of the frame. If it is higher or lower, loosen the screws of the adapter and move it. The picture will be upside down: by default the camera is set up for the narrow Camera Lab enclosure, where it stands the other way up. Press "Rotate 180°" on the same page.

## Limits

- **The TestCard does not go below 83:** the ledge of the adapter runs into the upright.
- **Above 100** the top of the camera adapter sticks out over the upright, that is normal.
- **The cases are held only by magnets.** Do not carry the stand by the camera or the TestCard.

The sources `qa_stand_rail.sc` and `stand_assembly.sc` are kept only on the author's computer: `*.sc` files are not in git.

License: [CC BY-SA 4.0](../LICENSE).
