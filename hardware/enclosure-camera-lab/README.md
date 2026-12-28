# Camera Lab: how to assemble the narrow enclosure

The enclosure shields the stand from the light of the room: inside, the camera and the TestCard screen face each other on one rail. It has two halves:

- the **tray**: a bottom of three sections, with the rail and the devices screwed to it and a handle at each end;
- the **hood**: walls, end panels and a roof screwed together. It goes onto the tray from above and is held by magnets in the corners.

Outside it is 318 × 110 × 173 mm without the pads; with the handles it is 366 mm long. **The enclosure has not been printed yet:** the fits have been checked only in the 3D model.

![Parts of the enclosure apart from each other: three tray sections at the bottom, two walls of three panels, light baffles, end panels, two handles and three roofs](../../images/camera_lab_exploded.png)

*The labels are file names without `.stl`. The same color means the same kind of part.*

## What to print

**From this folder**: all the parts in the table. The estimate is about 24 h and 0.68 kg of plastic on a Bambu Lab A1 mini.

> Take the end panels, `handle`, `base_camera` and `base_card` from the STL files. `camera_lab.3mf` has old versions of them: end panels without the holes for a handle, tray sections without handles, and no `handle` at all. The other parts in it are right.

| Part | Quantity |
|---|---|
| `base_camera`, `base_mid`, `base_card`: tray; the two end sections are printed in one piece with their handles | 1 each |
| `side_a`, `side_mid`, `side_b`: wall panels | 2 each |
| `shade`: light baffle | 4 |
| `roof`: roof over the ends | 2 |
| `roof_mid`: roof in the middle | 1 |
| `end_camera`, `end_card`: end panels | 1 each |
| `handle`: handles for taking off the hood | 2 |
| `cable_comb`: comb over the cables | 1 |
| `adapter_camera`, `adapter_testcard`: mounts of the devices to the uprights | 1 each |

Print the enclosure, the baffles and the comb in matte black plastic: a light one lets light in. The color of the adapters does not matter.

Print the handle on its side, as it lies in the file, or with its flat top on the bed. Print the tray sections with the bottom on the bed, as they lie in the files; the handle of the tray bends up at 45°. No supports are needed.

**From `../stand/full_stand_v5.3mf`**: plates 1 (rail and end stops), 2 (carriages and knobs), 3 (uprights), 5 (TestCard case) and 6 (camera case). The feet and the v5 enclosure are not needed.

> Plate 2 has old adapters with the same names. They do not fit here. Remove them from the plate before printing, or label the new ones.

## What to buy

An insert is a knurled brass nut. It is melted into a hole in the part with a soldering iron, and the screw then holds in metal instead of plastic.

**For the enclosure and the adapters:**

| What | Quantity | Where |
|---|---|---|
| M3 inserts for a Ø4 hole, up to 5.5 mm long | 50 | panels 24, roofs 16, baffles 8, tray 2 |
| M3 × 8 screws, button or socket head | 36 | hood 28, baffles 8 |
| M3 × 12 screws, socket head | 14 | panel joints 12, tray joints 2 |
| M3 × 8 screws, countersunk head, not longer than 9 mm | 6 | bottom to the rail |
| M4 inserts, outer Ø 5.6–6, up to 6 mm long | 8 | adapters 4, handles 4 |
| M4 × 8–16 screws, socket or button head | 4 | handles, from the inside through the end panel |
| Magnets 6 × 2 mm | 40 | corners 16, adapters 24; 2 in each pocket |
| Self-adhesive pads Ø10 mm | 8 | recesses in the bottom |

**For the rail, the carriages and the uprights:**

| What | Quantity | Where |
|---|---|---|
| M3 inserts for a Ø4 hole, up to 6 mm long | 14 | rail: bottom 6, ends 4, top 4 for the carriages |
| M4 inserts, the same as above | 10 | carriages, 5 each |
| M3 × 12 screws, socket head | 4 | end stops |
| M3 × 16 screws | 4 | carriages to the rail |
| M4 × 12–20 screws, countersunk head | 8 | uprights to the carriages |
| M4 × 20 screws, socket head, and M4 washers | 4 + 4 | adapters to the uprights |
| M4 × 25 bolts, hex head | 2 | side locks of the carriages |

You need a soldering iron, hex keys for M3 and M4 (at least one of them short, L-shaped) and a marker.

## Assembly

### 1. Inserts and magnets

1. Melt in the inserts. In the enclosure the rule is simple: a Ø4 hole is for an insert, a Ø3.4 hole is for a screw. The handles have M4 inserts, their holes are Ø5.6, on the side of the end panel. An insert must sit flush.
2. Put two magnets into each of the four corners of the tray (`base_camera` and `base_card`), with the same pole up in all the corners.
3. Put two more magnets on top of each pair: they turn the right way by themselves. Mark the side that stuck to the tray with a marker. Press these pairs into the bottom corners of `side_a` and `side_b` with the mark facing **out**, and the hood will be attracted, not repelled.
4. Match the magnets of the adapters in the same way: six pockets in each. They must be attracted to the covers of the camera and the TestCard.

### 2. Rail

1. Join the two segments by the tenons: the digits 10–140 and 160–290 run in order.
2. Screw the locks into the sides of the carriages: put the head of an M4 × 25 bolt into the printed knob and fix it with a drop of glue.
3. Slide on both carriages and close the ends of the rail with the end stops, two M3 × 12 screws each. Do it now: in the tray the end stops are out of reach.

Do not install the uprights yet, the tray is easier to turn over without them.

### 3. Tray

1. Lay the sections in a row: `base_camera` (with three slots for the cables), `base_mid`, `base_card`. The lugs with holes at the joints must be on the same side as the slots.
2. Pull each joint together with one M3 × 12 screw. The head is in the middle section, the insert in the end one.
3. Lay in the rail: the start of the scale at the slots, the digits on the same side as the slots.
4. Turn it over and screw the bottom to the rail with six countersunk M3 × 8 screws. Stick on the pads.

### 4. Two long walls

The walls are identical, assemble two.

1. Lay the panels on the table, honeycomb down, ribs up, the holes for the roof away from you. In this position the order from left to right is `side_b`, `side_mid`, `side_a`. From the outside the order is reversed: A, middle, B, as in the picture.
2. Pull each joint together with three M3 × 12 screws. The heads are on the B side: in `side_b` on one joint, in `side_mid` on the other.
3. Only now put the light baffles `shade` on `side_mid` and `side_b`, bosses toward the panel. Each one is held by two M3 × 8 screws from the outside. A baffle installed earlier would cover the middle screw of the joint.

There is no baffle on `side_a`: its honeycomb does not go through.

### 5. Hood

1. Stand the walls opposite each other, baffles inward. One is turned relative to the other, so `side_b` is opposite `side_a`.
2. Screw on the three roofs: each with four M3 × 8 screws through the top edge of the walls. `roof_mid` goes in the middle, the two `roof` at the ends, with the cross rib toward the end panel.
3. Hold a handle to an end panel under the label, with its bend down, and screw it on with two M4 screws from the inside. The inserts in the handle face the end panel. Repeat with the second end panel.
4. Screw on the end panels, eight M3 × 8 screws each: three into each wall and two into the roof. Put `end_camera` on either end: the hood is still symmetrical, and the cutout at the bottom ends up at `side_a` by itself.
5. Try the hood on the tray. The cutout must land on the slots, and the corners must pull together.

### 6. Devices

![The assembled tray with the uprights, the camera and the TestCard; the front wall, an end panel and the roof are removed](../../images/camera_lab_inside.png)

*The front wall, the end panel on the camera side and the roof are removed in the picture.*

1. Screw the uprights to the carriages, four countersunk M4 screws each. The gussets face the end panel of the enclosure, the vertical slot faces the other carriage. The camera is on the side of the slots for the cables.
2. Put the tenon of the adapter into the slot of the upright and drive in two M4 × 20 screws with washers from behind. Set the mark of the adapter to **100** on the scale of the upright and tighten. It cannot go higher: about 3 mm are left between the TestCard and the roof.
3. Fix the carriages from above, two M3 × 16 screws each. Look at the mark that faces the other device: for the camera **52** or **62** will do, for the TestCard **188**. These screws need inserts 20 mm to both sides of the middle of the carriage: for 62 in the holes 30 and 70, for 188 in 180 and 220. You can also do without the screws, with the side lock alone.
4. Snap on the camera with the RJ45 connector **down** and the USB-C ports toward the digits of the scale. The TestCard goes with its screen toward the camera, label at the top.

### 7. Cables and hood

1. Lay the cables into the slots: Ethernet into the middle one (6.2 mm), the USB cables into the outer ones (4.5 mm). Run the TestCard cable along the tray on the side of the digits.
2. Cover the slots with the comb `cable_comb`.
3. Take the hood by the handles with both hands and lower it straight down from above, the cutout onto the slots.
4. To take the hood off, free one end at a time: press the handle of the tray down with one hand and pull the handle of the hood above it up with the other. When the magnets at both ends have let go, lift the hood straight up.

The handles on the end panels are only for the hood. Carry the whole enclosure by the tray: the hood is held by magnets alone, and the tray with the devices may fall off.

## Checks and limits

- **The picture is upside down.** The camera stands upside down here, and its firmware turns the picture by 180° by default since version 1.2.1. A camera with settings saved earlier keeps them: press "Rotate 180°" on its page, <http://p4cam.local/>.
- **Camera carriage**: no further than 70 by the mark that faces the TestCard. Beyond that the USB-C plug runs into the rib at the joint of the panels.
- **USB-C plug**: straight, up to 28 mm including the strain relief. If it is longer, use an angled one.
- **Ethernet cable**: soft, without a long boot: there are about 36 mm under the camera.
- **The distance between the devices** is 5 mm less than the difference between the readings at the marks, because the new camera adapter is thicker.
- **Check the light and the heat** in the same way as for the [large enclosure](../enclosure-v5/README.md#checks-and-limits).

The rail, the carriages and the uprights are described in the [README of the stand](../stand/README.md).

License: [CC BY-SA 4.0](../LICENSE).
