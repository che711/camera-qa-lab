# Extra parts

This folder holds two independent things. The ordinary assembly of the [stand](../stand/README.md) does not need them.

- **Wall pad** `wall_pad_v3`: to hang the camera or the TestCard on a wall.
- **Photodiode holder** `photodiode_clip`, `photodiode_pad`, `photodiode_cap`: to measure the video latency with an oscilloscope.

![On the left the wall pad, in the middle the TestCard case wearing the photodiode clip, on the right the pad for the monitor; two caps next to them](../../images/extras_parts.png)

*The labels are file names without `.stl`. The gray TestCard case is shown as an example, it is in [its own folder](../testcard/README.md).*

## Wall pad

A plate of 32 × 73 × 6 mm with six pockets for magnets. It fits both the [camera case](../p4-camera/README.md) and the [TestCard case](../testcard/README.md).

**Print:** one `wall_pad_v3` per device, flat side on the bed, without supports. One is already on plate 2 of the project [`full_stand_v5.3mf`](../stand/full_stand_v5.3mf).

**Buy:** 12 magnets 6 × 2 mm, two countersunk wood screws of about 4 mm and wall plugs for them.

**Assemble:**

1. Put two magnets into each pocket. First hold them to the cover of the case: they must attract.
2. Screw the pad to the wall with the two screws, pockets facing **away from the wall**.
3. Snap the case on. Two rows of magnets keep it from turning.

## Photodiode holder

A photodiode is a sensor that gives a current when light falls on it. One looks at the TestCard screen, the other at the monitor that shows the camera video. The oscilloscope shows how far the second signal is behind the first. That is the full latency of the video.

> For now this is a preparation: the TestCard firmware does not have the blinking square yet that the photodiode should look at.

### What to print

Plate 7 of the project [`full_stand_v5.3mf`](../stand/full_stand_v5.3mf), in black plastic, without supports.

| Part | Quantity | What it is |
|---|---|---|
| `photodiode_clip` | 1 | clip, goes onto the TestCard case from the side. Better in PETG: it has to be springy |
| `photodiode_pad` | 1 | pad for the monitor |
| `photodiode_cap` | 2 | caps, shield the photodiodes from light from behind |

### What to buy

| What | Quantity |
|---|---|
| BPW34 photodiode, **clear**. The BPW34F, FA and FS versions do not fit: they hardly see ordinary light | 2 and one spare |
| 100 kOhm resistor | 2 |
| Soft black foam, 3–4 mm | a small piece |
| Thin shielded cable | 2 lengths |
| Rubber band or hook-and-loop strap | 1, to hold the pad on the monitor |

Measure the photodiode before printing. The socket is made for a 4.8 × 5.6 × 2.2 mm body, the size varies between sellers.

### How to assemble

1. Solder the cable to the photodiode. Find the cathode with a multimeter in diode test mode.
2. Put the photodiode into the socket, clear side toward the round hole. Lead the cable out through the side window.
3. Close the socket with the cap `photodiode_cap`. Fix it with a drop of hot glue or black tape.
4. Stick foam with a Ø4 mm hole to the side that presses against the screen: a 9 × 9 mm piece on the clip, a piece the size of the pad on the pad, leaving the slots free.
5. If you are going to hold the clip's cable with a zip tie, put the tie into the groove now, before the clip goes onto the case.
6. Put the clip onto the TestCard case from the side, at any corner of the screen. Press the pad to the monitor with a rubber band or a hook-and-loop strap through the slots.

### How to connect it

The circuit is the same for both photodiodes:

- the **cathode** goes to +5 V;
- the **anode** goes to the oscilloscope input and through the 100 kOhm resistor to ground.

Set the TestCard brightness to 100 %. At a lower brightness the backlight blinks fast, and that would show in the signal.

Take the clip off after the measurement: it covers a corner of the screen and gets in the way of the ordinary tests.

## More

The sources `photodiode_holder.sc` and `wall_pad_v3.sc` are kept only on the author's computer: `*.sc` files are not in git.

License: [CC BY-SA 4.0](../LICENSE).
