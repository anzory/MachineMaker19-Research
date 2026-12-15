"""Certify a constant gap for the two pinned split-head OSD meshes, without angle sampling."""
import argparse
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
import struct

CENTER = (12.5, -25.25, 37.75)
RADIUS = 8
PINS = {
    "AxisX1.osd": "4666d716d631f3ce11bfe82b12a51311ed957d13286e7c36fabf05e585335a95",
    "AxisB.osd": "00c89bbec620afd5a7412ddf79a2a606e0b1721e4599b670e3bceeb5c4a36c99",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def triangles(path):
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == PINS[path.name], f"unexpected mesh: {path.name}")
    # Column-major OSD Matrix. X1 adds CENTER. B maps (x,y,z) to (-z,y,x),
    # which the zero-angle node maps back to (x,y,z) + CENTER. Work about CENTER.
    expected = ((1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *CENTER, 1) if path.name == "AxisX1.osd"
                else (0, 0, 1, 0, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 0, 1))
    require(raw[170] == 7 and struct.unpack_from("<16d", raw, 171) == expected, "wrong local frame")
    # Only the TRIANGLES block, not the subsequent wireframe.
    end = 317 + 384 * 52
    require(raw[299:305] == bytes([0, 4, 0, 0, 0, 4]) and raw[end] == 1, "wrong primitive")
    for pos in range(317, end, 52):
        require(raw[pos:pos+52:13] == bytes([2, 3, 3, 3]), "wrong triangle record")
        yield tuple(tuple(map(Fraction, struct.unpack_from("<3f", raw, pos + k))) for k in (14, 27, 40))


def radius_range_squared(a, b):
    # All comparisons use exact binary32 values as rationals, including the closest point on an edge.
    y, z = a
    dy, dz = b[0] - y, b[1] - z
    t = min(1, max(0, -(y*dy + z*dz) / (dy*dy + dz*dz)))
    return (y + t*dy)**2 + (z + t*dz)**2, max(y*y + z*z, b[0]**2 + b[1]**2)


def certify_face(mesh, extreme):
    x = extreme(p[0] for tri in mesh for p in tri)
    edges = Counter()
    for tri in mesh:
        if all(p[0] == x for p in tri):
            a, b, c = (p[1:] for p in tri)
            edges.update([(a, b), (b, c), (c, a)])
    # Internal edges cancel. The winding number of the remaining boundary equals
    # the sum over triangles and is constant on any circle that misses that boundary.
    inner, outer = [], []
    winding = 0
    for (a, b), count in edges.items():
        excess = count - edges[b, a]
        if excess <= 0:
            continue
        require(excess == 1 and a != b, "invalid boundary")
        lo, hi = radius_range_squared(a, b)
        if hi < RADIUS**2:
            inner.append(hi)
        else:
            require(lo > RADIUS**2, "boundary reaches witness circle")
            outer.append(lo)
        # Signed crossings of the ray from (RADIUS, 0) in the +Y direction.
        y, z = a
        u, v = b
        if (z > 0) != (v > 0) and y - z * (u-y) / (v-z) > RADIUS:
            winding += 1 if v > z else -1
    require(len(inner) == len(outer) == 48 and abs(winding) == 1, "circle coverage not established")
    return dict(faceXmm=CENTER[0] + float(x), boreMaxMm=sqrt(max(inner)),
                rimMinMm=sqrt(min(outer)), winding=winding)


def verify(directory):
    fixed = certify_face(list(triangles(directory / "AxisX1.osd")), max)
    rotating = certify_face(list(triangles(directory / "AxisB.osd")), min)
    gap = rotating["faceXmm"] - fixed["faceXmm"]
    require(gap == 0.5, "unexpected axial separation")
    # Rotation about +X preserves both axial extrema and the complete circle on each face.
    points = [[face["faceXmm"], CENTER[1] + RADIUS, CENTER[2]] for face in (fixed, rotating)]
    return dict(frame="X1", angleRangeDeg=[0, 90], minimumDistanceMm=gap, witnessPointsMm=points,
                fixed=fixed, rotating=rotating, camVerified=False, motionChecked=False, chChecked=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory returned by create_swiss_osd_images")
    print(json.dumps(verify(parser.parse_args().directory), indent=2))
