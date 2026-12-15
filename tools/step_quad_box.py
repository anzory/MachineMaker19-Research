"""Reconstruct the synthetic MM-09 box described by @anzory and verify both source digests."""
from pathlib import Path

from verify_step_facet_package_mcp import digest

# https://github.com/Dizory/MachineMaker19-Research/pull/1#issuecomment-7709932778
BASE = "006edad1a086443c8f3d8beaaafaa94179ff38bb3ccbf4635ecda5735ff142b5"
BOX = "f1beca11d92403cfad851d55fc3934f715d72c69cc1878a2089dccb6f7e1ff1b"
CROSSED = "63d081adbc732a658cf4a199d1e254d659a45cb254e43cece055c5c4458b9980"
LOOPS = {
    36: (32, 34, 78, 33), 43: (32, 33, 79, 35), 50: (32, 35, 80, 34),
    57: (35, 79, 81, 80), 82: (34, 80, 81, 78), 89: (33, 78, 81, 79),
}


def box_sources():
    base = (Path(__file__).resolve().parents[1] / "contracts/layout/pair-distinct.step").read_bytes()
    if digest(base) != BASE:
        raise ValueError("Unexpected pair-distinct source")
    rows = base.decode("ascii").replace("Wedge", "Block").replace("pair.step", "pair-quad.step").splitlines()
    data = rows.index("DATA;")
    result = rows[:data + 36]
    result[data + 30] = result[data + 30].replace(",#182", "")
    for number, (x, y, z) in enumerate(((6, 9, 3), (6, 2, 14), (1, 9, 14), (6, 9, 14)), 78):
        result.append(f"#{number}=CARTESIAN_POINT('',({x}.0,{y}.0,{z}.0));")
    for index, (first, ids) in enumerate(LOOPS.items()):
        normal = ["0.0"] * 3
        normal[2 - index % 3] = "-1.0" if index < 3 else "1.0"
        axis = ["0.0"] * 3
        axis[(1 - index) % 3] = "1.0"
        loop = ",".join(f"#{key}" for key in ids)
        result.extend((
            f"#{first}=POLY_LOOP('',({loop}));",
            f"#{first+1}=FACE_OUTER_BOUND('',#{first},.T.);",
            f"#{first+2}=DIRECTION('',({','.join(normal)}));",
            f"#{first+3}=DIRECTION('',({','.join(axis)}));",
            f"#{first+4}=AXIS2_PLACEMENT_3D('',#{ids[0]},#{first+2},#{first+3});",
            f"#{first+5}=PLANE('',#{first+4});",
            f"#{first+6}=FACE_SURFACE('',(#{first+1}),#{first+5},.T.);",
        ))
    result.append("#64=CLOSED_SHELL('',(#42,#49,#56,#63,#88,#95));")
    result.extend(rows[data + 65:data + 78])
    raw = ("\n".join(result) + "\nENDSEC;\nEND-ISO-10303-21;\n").encode("ascii")
    crossed = raw.replace(b"#32,#34,#78,#33", b"#32,#34,#33,#78")
    if len(raw) != 4334 or digest(raw) != BOX or digest(crossed) != CROSSED:
        raise ValueError(f"Unexpected box sources {len(raw)} {digest(raw)} {digest(crossed)}")
    return raw, crossed


def expected_boxes():
    # Each named corner is checked in both occurrences against its position in root mm.
    points = {
        32: (1, 2, 3), 33: (6, 2, 3), 34: (1, 9, 3), 35: (1, 2, 14),
        78: (6, 9, 3), 79: (6, 2, 14), 80: (1, 9, 14), 81: (6, 9, 14),
    }
    parts = []
    for path in (68, 73):
        vertices = {key: (10 + x, 20 + y, 30 + z) if path == 68 else (-12 - y, 8 + x, 41 + z)
                    for key, (x, y, z) in points.items()}
        triangles = []
        for loop, (a, b, c, d) in LOOPS.items():
            for ids in ([a, b, c], [a, c, d]):
                triangles.append(dict(faceId=loop + 6, pointIds=ids, points=[vertices[key] for key in ids]))
        parts.append(dict(path=[path], definitionId=16, solidId=65, triangles=triangles))
    return parts
