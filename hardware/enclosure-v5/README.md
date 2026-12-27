# Enclosure v5: how to assemble the large closed enclosure of the stand

The enclosure shields the whole [stand](../stand/README.md) from the light of the room, only the cables come out. It has two halves:

- the **tray**: a bottom of three sections with the rail screwed to it;
- the **hood**: walls, end panels and a roof screwed together. It goes onto the tray from above and is held by magnets in the corners.

Outside it is 322 × 136 × 196 mm without the pads. **The enclosure has not been printed yet:** the fits have been checked only in the 3D model.

There is also a [narrow variant, Camera Lab](../enclosure-camera-lab/README.md), 318 × 110 × 173 mm (366 mm long with the handles on the end panels). It needs different adapters, and the camera stands there with the RJ45 connector down.

![Parts of the enclosure apart from each other: three tray sections at the bottom, two walls of three panels, baffles, end panels, cable glands and three roofs](../../images/enclosure_v5_exploded.png)

*The labels are file names without `enclosure_` and `.stl`. The same color means the same kind of part. The ninth baffle is not shown, it is under the middle roof.*

## What to print

The whole enclosure is on plates 8–26 of the project [`full_stand_v5.3mf`](../stand/full_stand_v5.3mf) for the Bambu Lab A1 mini. The estimate is about 29 h and 0.9 kg of plastic.

| Part | Quantity | Plates |
|---|---|---|
| `enclosure_gland`: half of a cable gland | 4 | 8 |
| `enclosure_shade`: light baffle | 9 | 8–12 |
| `enclosure_base`: tray, end section | 2 | 13, 14 |
| `enclosure_base_mid`: tray, middle section | 1 | 15 |
| `enclosure_roof`: roof over the ends | 2 | 16, 17 |
| `enclosure_roof_mid`: roof in the middle | 1 | 18 |
| `enclosure_side_a`, `enclosure_side_b`, `enclosure_side_mid`: wall panels | 2 each | 19–24 |
| `enclosure_end`: end panel | 2 | 25, 26 |

- **The plastic is matte black** for all the parts. A light one lets light in and reflects it.
- **Start with plate 8.** It has the glands and one baffle: check whether the holes fit your cables and inserts.
- **Thin panels** lift off the bed at the corners. Wash the bed and keep the window closed while printing.

Besides the enclosure you need plates 1–3, 5 and 6: the rail, the carriages, the uprights and the cases of the devices. The feet from plate 4 are not needed.

## What to buy

An insert is a knurled brass nut. It is melted into a hole in the part with a soldering iron, and the screw then holds in metal instead of plastic.

| What | Quantity | Where |
|---|---|---|
| M3 inserts for a Ø4 hole, up to 5.5 mm long | 68 | tray 8, roofs 22, walls 20, baffles 18 |
| M3 × 8 screws, button or socket head | 42 | hood 24, baffles 18 |
| M3 × 12 screws, socket head | 26 | joints: tray 8, walls 12, roofs 6 |
| M3 × 10 screws, countersunk head, not longer than 12 mm | 6 | bottom to the rail |
| Magnets 6 × 2 mm | 16 | corners, 2 per pocket |
| Self-adhesive pads Ø10 mm | 8 | recesses in the bottom |
| Black foam or tape | — | empty holes of the glands |

The fasteners of the rail itself, the carriages and the uprights are listed in the [README of the stand](../stand/README.md#what-to-buy).

You need a soldering iron, hex keys for M3 and M4 (one of them short, L-shaped) and a marker.

## Assembly

### 1. Inserts and magnets

1. Melt the inserts in flush. The rule is simple: a Ø4 hole is for an insert, a Ø3.4 hole is for a screw.
2. Put two magnets into each of the four corners of the tray, with the same pole up in all the corners.
3. Put two more magnets on top of each pair: they turn the right way by themselves. Mark the side that stuck to the tray with a marker. Press these pairs into the bottom corners of `side_a` and `side_b` with the mark facing **out**, and the hood will be attracted, not repelled.

### 2. Rail

Assemble it following steps 1–4 of the [README of the stand](../stand/README.md#assembly), but without the feet. Put on both carriages and the end stops **now**: in the tray the end stops are out of reach.

### 3. Tray

1. Lay the sections in a row: `base`, `base_mid`, `base`. The end sections are identical, the second one is turned around. The cutouts for the cables must be on the outside, at the ends.
2. Pull each joint together with four M3 × 12 screws. Two go in from one side of the joint, two from the other. You need an L-shaped hex key: the neighboring wall is in the way of a straight screwdriver.
3. Lay the rail on the supports in the middle of the bottom.
4. Turn it over and screw the bottom to the rail with six countersunk M3 × 10 screws. Stick on the pads.

### 4. Two long walls

The walls are identical, assemble two.

1. Lay the panels on the table, honeycomb down, ribs up, the roof edge away from you. In this position the order from left to right is `side_b`, `side_mid`, `side_a`. From the outside the order is reversed: A, middle, B, as in the picture.
2. Check the middle panel: the edge with the inserts faces `side_b`, the edge with the holes faces `side_a`.
3. Pull each joint together with three M3 × 12 screws. The heads are in `side_b` on one joint and in `side_mid` on the other.

### 5. Roof

Lay the roofs on the table with the outer side down: `roof`, `roof_mid`, `roof`. Pull each joint together with three M3 × 12 screws.

### 6. Light baffles

Put the baffles on from the inside, bosses toward the panel. Each one is held by two M3 × 8 screws from the outside:

- six on the side panels;
- two on the end panels;
- one under `roof_mid`.

Do this only after the joints: a baffle covers their middle screws.

### 7. Hood

1. Screw the long walls to the roof, six M3 × 8 screws per wall. The baffles face inward. The walls are turned relative to each other, so `side_b` is opposite `side_a`.
2. Screw on the end panels, six screws each as well: four into the walls and two into the roof.
3. Try the hood on the tray. The corners must pull together.

### 8. Devices

![The stand inside the enclosure: the camera on the left, the TestCard on the right; the front wall and the roof are removed](../../images/stand.png)

*The front wall and the roof are removed in the picture. The TestCard wears the photodiode holder, the ordinary tests do not need it.*

Install the uprights, adapters and cases following steps 5–7 of the [README of the stand](../stand/README.md#assembly). For this enclosure:

- **height**: both marks at **85**, the longest mark on the upright;
- **camera**: carriage at **52** or **62**, RJ45 connector at the top;
- **TestCard**: carriage at **188**, label at the top.

### 9. Cables and hood

1. Put the lower half of the `gland` into the cutout at the end of the tray.
2. Lay in the cables: Ethernet into the Ø6.2 hole, USB cables into the Ø4.5 holes. The camera cables come out on its side, the TestCard cable on its own.
3. Cover them with the upper half of the gland. Close the empty holes with black foam or tape.
4. Lower the hood straight down from above.

Carry the enclosure only by the tray: the hood is held by magnets alone.

## Checks and limits

- **Height.** The TestCard does not go below 83. Above 85, check whether the Ethernet plug fits above the camera: at a height of 85 there are 38 mm.
- **Joints of the sections.** Do not place the camera so that its connectors are at 91–103 mm on the scale. Ribs stick out inward there, and a plug would run into them.
- **USB-C plug**: straight, up to 28 mm including the strain relief. If it is longer, use an angled one.
- **Light.** Open the black picture on the TestCard and compare the camera frame with the light in the room on and off. There must be no difference.
- **Heat.** Let the camera and the TestCard run for an hour under the hood and look at `chip_temp_c` on the page <http://p4cam.local/api/status>. Compare it with the value without the hood.
- **Wi-Fi.** Compare `rssi_avg` with and without the hood: <http://p4cam.local/api/test/wifi>.

The source `stand_enclosure.sc` is kept only on the author's computer: `*.sc` files are not in git.

License: [CC BY-SA 4.0](../LICENSE).
