#!/usr/bin/env python3
"""Generate the SolidCraft batch that cuts the honeycomb vents of display_case_v2.sc.

Writes a JSON list of SolidCraft commands (for the MCP `batch` tool's `path`):
one sketch of pointy hexagons per face, each cut by one extrude.
  - back cover: honeycomb over the whole plate inside the lip, except a solid strip
    along the magnets (through holes: they hold the case to the outside pad); hexagons
    are clipped by the strip, so its edges are straight
  - side walls (±X) and end walls (±Y): 3 rows, vertex up along Z (prints without supports)
  - left wall (-X): no hexes around the DC jack hole (DcJackHole); back cover: none under
    the jack clamp (DcClampPad / DcClampStop)

Frame: case centred in XY, Z = 0 front face, Z = D rear rim. Positions are numbers,
so rerun this after changing D or the cable hole, and replace the Hex* features.

usage: python3 gen_hex_vents.py OUT.json
"""
import json
import math
import sys

S = 5.0            # hexagon across flats
WEB = 1.6          # bar between hexagons
PX = S + WEB       # pitch along a row
PY = PX * math.sqrt(3) / 2   # row pitch
R = S / math.sqrt(3)         # circumradius (vertex distance)

D, COV_T, WALL = 24.0, 1.5, 2.0

# back cover
COVER_XL, COVER_YL = 25.6, 48.8          # hexes stay inside the lip
ESP_Y, MAG_PITCH = 3.0, 20.0                       # magnet bosses at x 0, r 5
BOSS_R, BOSS_KEEP = 5.0, 1.2
STRIP_X = 7.4                                     # = flat of the hexes at x ±9.9: straight edge
STRIP_Y = (ESP_Y - MAG_PITCH - BOSS_R - BOSS_KEEP, ESP_Y + MAG_PITCH + BOSS_R + BOSS_KEEP)
MIN_PIECE = 2.0                                   # mm2: smaller clipped pieces are left solid

# walls: rows between the front plate and the cover lip
Z_LO, Z_HI = 3.0, 21.0
ZC = (2.5 + 21.0) / 2
SIDE_YL = 46.0                     # clear of the corner columns (|y| >= 47.5)
END_XL = 23.0                      # clear of the corner columns (|x| >= 24)
KH_Z, KH_R, KH_W, KH_KEEP = D - 10.5, 2.5, 1.0, 1.5   # cable keyhole on the end walls
# DC jack 5.5x2.1 on the left wall (-X): hole r = dc_hole/2 at (Y dc_y, Z dc_z)
DC_Y, DC_Z, DC_R, DC_KEEP = -42.0, 16.0, 5.15, 1.5
# jack clamp on the cover (x, y box): hexes touching it are left solid (dc_len 7 needs x up to -20.7; -13 leaves room up to dc_len 14.5)
CLAMP_X, CLAMP_Y = (-30.0, -13.0), (-48.0, -37.5)


def hexagon(cx, cy):
    return [(cx + R * math.cos(math.radians(90 + 60 * i)),
             cy + R * math.sin(math.radians(90 + 60 * i))) for i in range(6)]


def seg_dist(p, a, b):
    ax, ay = a; bx, by = b; px, py = p
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def dist_to_hex(p, cx, cy):
    """Distance from point p to the hexagon at (cx, cy); 0 inside."""
    h = hexagon(cx, cy)
    inside = all(((h[(i + 1) % 6][0] - h[i][0]) * (p[1] - h[i][1])
                  - (h[(i + 1) % 6][1] - h[i][1]) * (p[0] - h[i][0])) >= 0 for i in range(6))
    return 0.0 if inside else min(seg_dist(p, h[i], h[(i + 1) % 6]) for i in range(6))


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
    """poly minus the solid strip, as disjoint convex pieces."""
    y0, y1 = STRIP_Y
    pieces = [clip(poly, 1, 0, STRIP_X), clip(poly, -1, 0, STRIP_X)]
    mid = clip(clip(poly, -1, 0, -STRIP_X), 1, 0, -STRIP_X)
    if len(mid) >= 3:
        pieces += [clip(mid, 0, 1, y1), clip(mid, 0, -1, -y0)]
    return [p for p in pieces if len(p) >= 3 and area(p) >= MIN_PIECE]


def grid(rows, cols_half):
    for k in rows:
        off = 0.0 if k % 2 == 0 else PX / 2
        for j in range(-cols_half, cols_half + 1):
            yield j * PX + off, k


def cover_polys():
    """Hexagon outlines (clipped by the magnet strip) for the back cover."""
    out = []
    for cx, k in grid(range(-10, 11), 6):
        cy = k * PY
        if abs(cx) + S / 2 > COVER_XL or abs(cy) + R > COVER_YL:
            continue
        if (cx + S / 2 > CLAMP_X[0] and cx - S / 2 < CLAMP_X[1]
                and cy + R > CLAMP_Y[0] and cy - R < CLAMP_Y[1]):
            continue
        out += minus_strip(hexagon(cx, cy))
    return out


def wall_centres(half_len, keyhole, dc_jack=False):
    """(u, z) centres on a wall; u runs along the wall."""
    out = []
    for u, k in grid((-1, 0, 1), 8):
        z = ZC + k * PY
        if z - R < Z_LO or z + R > Z_HI or abs(u) + S / 2 > half_len:
            continue
        if dc_jack and dist_to_hex((DC_Y, DC_Z), u, z) < DC_R + DC_KEEP:
            continue
        if keyhole:
            if dist_to_hex((0.0, KH_Z), u, z) < KH_R + KH_KEEP:
                continue
            # slot from the hole up to the rim
            if abs(u) - S / 2 < KH_W + KH_KEEP and z + R > KH_Z:
                continue
        out.append((u, z))
    return out


def sketch_cut(name, plane, offset, centres, distance, direction, target, polys=()):
    cmds = [{"command": "sketch.create",
             "params": {"plane": plane, "offset": offset, "name": name + "Sketch"}}]
    for x, y in centres:
        cmds.append({"command": "sketch.polygon.inscribed",
                     "params": {"center": [round(x, 4), round(y, 4)], "radius": round(R, 5),
                                "sides": 6, "angle": 90}})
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
    side = wall_centres(SIDE_YL, keyhole=False)
    side_l = wall_centres(SIDE_YL, keyhole=False, dc_jack=True)
    end = wall_centres(END_XL, keyhole=True)
    cmds = []
    cmds += sketch_cut("HexCover", "XY", "D + cov_t", [], "cov_t + 0.1", "negative", "Cover",
                       polys=cover)
    # YZ plane: sketch x = +Y, y = +Z
    cmds += sketch_cut("HexSideR", "YZ", "W/2", side, "wall + 0.2", "negative", "Case")
    cmds += sketch_cut("HexSideL", "YZ", "-W/2", side_l, "wall + 0.2", "positive", "Case")
    # XZ plane: sketch x = +X, y = -Z
    end_xz = [(u, -z) for u, z in end]
    cmds += sketch_cut("HexEndB", "XZ", "L/2", end_xz, "wall + 0.2", "negative", "Case")
    cmds += sketch_cut("HexEndF", "XZ", "-L/2", end_xz, "wall + 0.2", "positive", "Case")
    with open(sys.argv[1], "w") as f:
        json.dump(cmds, f)
    removed_cover = sum(area(p) for p in cover) * COV_T
    removed_walls = (len(side) + len(side_l) + 2 * len(end)) * hex_area * WALL
    print(f"cover {len(cover)} pieces, side walls {len(side)} / {len(side_l)} (left, DC jack), "
          f"end wall {len(end)} each")
    print(f"removed: cover {removed_cover:.2f} mm3, walls {removed_walls:.2f} mm3")


if __name__ == "__main__":
    main()
