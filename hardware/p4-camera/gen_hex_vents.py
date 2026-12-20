#!/usr/bin/env python3
"""Generate the SolidCraft batch that cuts the honeycomb vents of p4_camera_case.sc.

Writes a JSON list of SolidCraft commands (for the MCP `batch` tool's `path`):
one sketch of hexagons per face, each cut by one extrude.
  - bottom cover: honeycomb over the plate inside the lip, except a solid strip along the
    magnets and round the board standoffs. The grid is placed against the magnets exactly
    as on the testcard back cover, so the testcard wall pad (wall_pad_v2.stl) fits: its
    four hexagonal pegs go into cells of this grid
  - front wall (+Y, by the GPIO header) and left wall (-X): rows between the cover lip and
    the face plate, vertex up along Z (prints without supports); the left wall keeps clear
    of the BOOT/RST holes and the microSD slot

Frame: board coordinates. The board's lower-left corner is the origin, Z = 0 the outer
face of the bottom cover, Z up. Positions are numbers: rerun this after moving the
magnets, the walls or the face plate, and replace the Hex* features.

usage: python3 gen_hex_vents.py OUT.json
"""
import json
import math
import sys

S = 5.0            # hexagon across flats
WEB = 1.6          # bar between hexagons
PX = S + WEB       # pitch between neighbours across the flats
PY = PX * math.sqrt(3) / 2   # row pitch
R = S / math.sqrt(3)         # circumradius (vertex distance)

# case (see the parameters in p4_camera_case.sc)
IX0, IX1, IY0, IY1 = -0.6, 87.3, -5.4, 57.0   # inner walls
WALL, COV_T, LIP_H = 2.0, 1.5, 2.5
ZF = 28.6                                      # underside of the face plate
PCBZ = 8.6                                     # top of the P4 board

# bottom cover: magnets along X, as the testcard magnets along Y
MX, MY, MAG_PITCH = 43.35, 27.0, 20.0
BOSS_R, BOSS_KEEP = 5.0, 1.2
STRIP_Y = 7.4                       # = flat of the hexes at y = MY +- 9.9: straight edge
STRIP_X = MAG_PITCH + BOSS_R + BOSS_KEEP
GRID_X0 = -3.0                      # rows at x = MX + k*PY - 3 (testcard: y = k*PY, magnet at 3)
LIP_IN = (IX0 + 0.25 + 1.2, IX1 - 0.25 - 1.2, IY0 + 0.25 + 1.2, IY1 - 0.25 - 1.2)
COVER_MARGIN = 0.8
STANDOFFS = [(3.5, 3.5), (61.5, 3.5), (3.5, 52.5), (61.5, 52.5)]
STANDOFF_KEEP = 3.0 + 1.0
MIN_PIECE = 2.0                     # mm2: smaller clipped pieces are left solid
# where the wall pad's pegs go: these cells must stay whole
PEGS = [(MX + 25.58, MY + 9.9), (MX + 25.58, MY - 9.9),
        (MX - 20.15, MY + 9.9), (MX - 20.15, MY - 9.9)]

# walls: rows between the cover lip and the face plate
Z_LO, Z_HI = COV_T + LIP_H + 1.0, ZF - 1.0
N_ROWS = int((Z_HI - Z_LO - 2 * R) // PY) + 1
ZC = (Z_LO + Z_HI) / 2
FRONT_U0, FRONT_HALF = (IX0 + IX1) / 2, (IX1 - IX0) / 2 - 3.0 - 1.0
LEFT_U_MIN, LEFT_U_MAX = IY0 + 3.0 + 1.0, IY1 - 3.0 - 1.0
BUTTONS = [(9.2, PCBZ + 1.5), (14.8, PCBZ + 1.5)]   # (y, z), hole r 1.5
BUTTON_KEEP = 1.5 + 1.5
TF_SLOT = (21.7 - 1.4 - 1.5, 35.7 + 1.4 + 1.5, 4.7 - 1.5, 7.5 + 1.5)  # y0, y1, z0, z1


def hexagon(cx, cy, angle):
    return [(cx + R * math.cos(math.radians(angle + 60 * i)),
             cy + R * math.sin(math.radians(angle + 60 * i))) for i in range(6)]


def seg_dist(p, a, b):
    ax, ay = a; bx, by = b; px, py = p
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def dist_to_poly(p, h):
    """Distance from point p to the convex polygon h; 0 inside."""
    n = len(h)
    inside = all(((h[(i + 1) % n][0] - h[i][0]) * (p[1] - h[i][1])
                  - (h[(i + 1) % n][1] - h[i][1]) * (p[0] - h[i][0])) >= 0 for i in range(n))
    return 0.0 if inside else min(seg_dist(p, h[i], h[(i + 1) % n]) for i in range(n))


def clip(poly, nx, ny, c):
    """Part of a convex polygon where nx*x + ny*y >= c (Sutherland-Hodgman)."""
    out = []
    for i, p in enumerate(poly):
        q = poly[(i + 1) % len(poly)]
        fp, fq = nx * p[0] + ny * p[1] - c, nx * q[0] + ny * q[1] - c
        if fp >= 0:
            out.append(p)
        if fp * fq < 0:
            t = fp / (fp - fq)
            out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
    return out


def area(poly):
    return abs(sum(poly[i][0] * poly[(i + 1) % len(poly)][1]
                   - poly[(i + 1) % len(poly)][0] * poly[i][1] for i in range(len(poly)))) / 2


def minus_strip(poly):
    """poly minus the solid strip along the magnets, as disjoint convex pieces."""
    pieces = [clip(poly, 0, 1, MY + STRIP_Y), clip(poly, 0, -1, -(MY - STRIP_Y))]
    mid = clip(clip(poly, 0, -1, -(MY + STRIP_Y)), 0, 1, MY - STRIP_Y)
    if len(mid) >= 3:
        pieces += [clip(mid, 1, 0, MX + STRIP_X), clip(mid, -1, 0, -(MX - STRIP_X))]
    return [p for p in pieces if len(p) >= 3 and area(p) >= MIN_PIECE]


def cover_polys():
    """Hexagon outlines (vertex along X, clipped by the magnet strip) for the cover."""
    x_lo, x_hi, y_lo, y_hi = LIP_IN
    out, centres = [], set()
    for k in range(-12, 13):
        cx = MX + k * PY + GRID_X0
        off = PX / 2 if k % 2 else 0.0
        for j in range(-8, 9):
            cy = MY + j * PX + off
            if (cx - R < x_lo + COVER_MARGIN or cx + R > x_hi - COVER_MARGIN
                    or cy - S / 2 < y_lo + COVER_MARGIN or cy + S / 2 > y_hi - COVER_MARGIN):
                continue
            h = hexagon(cx, cy, 0)
            if any(dist_to_poly(s, h) < STANDOFF_KEEP for s in STANDOFFS):
                continue
            centres.add((round(cx, 2), round(cy, 2)))
            out += minus_strip(h)
    for px, py in PEGS:
        if not any(abs(px - cx) < 0.1 and abs(py - cy) < 0.1 for cx, cy in centres):
            sys.exit(f"no whole cell for a wall-pad peg at ({px:.2f}, {py:.2f})")
    return out


def wall_centres(u0, u_min, u_max, keep):
    """(u, z) centres on a wall, vertex up; u runs along the wall."""
    out = []
    for k in range(N_ROWS):
        z = ZC + (k - (N_ROWS - 1) / 2) * PY
        off = 0.0 if k % 2 == 0 else PX / 2
        for j in range(-20, 21):
            u = u0 + j * PX + off
            if z - R < Z_LO or z + R > Z_HI or u - S / 2 < u_min or u + S / 2 > u_max:
                continue
            if keep(u, z):
                continue
            out.append((u, z))
    return out


def left_keep(u, z):
    h = hexagon(u, z, 90)
    if any(dist_to_poly(b, h) < BUTTON_KEEP for b in BUTTONS):
        return True
    y0, y1, z0, z1 = TF_SLOT
    return u + S / 2 > y0 and u - S / 2 < y1 and z - R < z1 and z + R > z0


def sketch_cut(name, plane, offset, centres, angle, distance, direction, target, polys=()):
    cmds = [{"command": "sketch.create",
             "params": {"plane": plane, "offset": offset, "name": name + "Sketch"}}]
    for x, y in centres:
        cmds.append({"command": "sketch.polygon.inscribed",
                     "params": {"center": [round(x, 4), round(y, 4)], "radius": round(R, 5),
                                "sides": 6, "angle": angle}})
    for poly in polys:
        cmds.append({"command": "sketch.line",
                     "params": {"points": [[round(x, 4), round(y, 4)] for x, y in poly],
                                "closed": True, "infer": False}})
    cmds.append({"command": "sketch.finish", "params": {}})
    cmds.append({"command": "solid.extrude",
                 "params": {"sketch": name + "Sketch", "distance": distance,
                            "direction": direction, "operation": "cut",
                            "targets": [target], "name": name}})
    return cmds


def main():
    hex_area = 1.5 * math.sqrt(3) * R * R
    cover = cover_polys()
    front = wall_centres(FRONT_U0, FRONT_U0 - FRONT_HALF, FRONT_U0 + FRONT_HALF,
                         lambda u, z: False)
    left = wall_centres((LEFT_U_MIN + LEFT_U_MAX) / 2, LEFT_U_MIN, LEFT_U_MAX, left_keep)
    cmds = []
    cmds += sketch_cut("HexCover", "XY", -0.1, [], 0, "cov_t + 0.2", "positive", "Cover",
                       polys=cover)
    # XZ plane: sketch x = +X, y = -Z, normal +Y
    cmds += sketch_cut("HexFront", "XZ", IY1 + WALL + 0.1, [(u, -z) for u, z in front], 90,
                       "wall + 0.2", "negative", "Shell")
    # YZ plane: sketch x = +Y, y = +Z, normal +X
    cmds += sketch_cut("HexLeft", "YZ", IX0 - WALL - 0.1, left, 90,
                       "wall + 0.2", "positive", "Shell")
    with open(sys.argv[1], "w") as f:
        json.dump(cmds, f)
    removed_cover = sum(area(p) for p in cover) * COV_T
    removed_walls = (len(front) + len(left)) * hex_area * WALL
    print(f"cover {len(cover)} pieces, front wall {len(front)}, left wall {len(left)}, "
          f"{N_ROWS} rows")
    print(f"removed: cover {removed_cover:.2f} mm3, walls {removed_walls:.2f} mm3")


if __name__ == "__main__":
    main()
