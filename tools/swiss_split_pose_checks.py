"""Check the Type A split-head joint settings and poses in the Base frame."""
import json
from math import cos, isfinite, radians, sin
from pathlib import Path

from swiss_holder_reference import holder_frames, translation
from verify_swiss_manual_b_mcp import multiply, rotate_about_center


CONTRACTS = Path(__file__).resolve().parents[1] / "contracts" / "swiss"
IDENTITY = translation(0, 0, 0)
MATRIX_TOLERANCE = 1e-8


def _contract(name):
    return json.loads((CONTRACTS / name).read_bytes())


def _check_matrix(actual, expected, label):
    if not isinstance(actual, list) or len(actual) != 16:
        raise ValueError(f"{label}: expected 16 row-major matrix entries")
    error = 0.0
    for index, (value, wanted) in enumerate(zip(actual, expected, strict=True)):
        if type(value) not in (int, float) or not isfinite(value):
            raise ValueError(f"{label}[{index}]: expected a finite number")
        delta = abs(value - wanted)
        if delta > MATRIX_TOLERANCE:
            raise ValueError(f"{label}[{index}]: matrix error {delta:g}")
        error = max(error, delta)
    return error


def _check_fields(actual, expected, label, *, exact_keys=False):
    if exact_keys and actual.keys() != expected.keys():
        raise ValueError(f"{label}: unexpected fields")
    for field, wanted in expected.items():
        value = actual.get(field)
        allowed = (int, float) if type(wanted) in (int, float) else (type(wanted),)
        if type(value) not in allowed or value != wanted:
            raise ValueError(f"{label}.{field}: differs from reference")


def _spin(angle):
    c, s = cos(radians(angle)), sin(radians(angle))
    return [c, -s, 0, 0,
            s, c, 0, 0,
            0, 0, 1, 0,
            0, 0, 0, 1]


def _world(q, center, b_zero, holders, home_angle):
    x1 = translation(q["X1"], q["Y1"], 0)
    z1 = translation(0, 0, -q["Z1"])
    z2 = translation(0, q["X2"], -q["Z2"])
    c1 = multiply(z1, _spin(q["C1"]))
    c2 = multiply(z2, _spin(-q["C2"]))
    b = rotate_about_center(q["B"], center)
    axial_delta = rotate_about_center(q["B"] - home_angle, center)
    return {
        "Base": IDENTITY,
        "Y1": translation(0, q["Y1"], 0),
        "X1": x1,
        "B": multiply(x1, multiply(b, b_zero)),
        "Z1": z1,
        "C1": c1,
        "MainSpindle": c1,
        "X2": translation(0, q["X2"], 0),
        "Z2": z2,
        "C2": c2,
        "SubSpindle": c2,
        "Y2": translation(q["Y2"], 0, 0),
        "Tool7": multiply(x1, holders["lathe7"]),
        "Tool11": multiply(x1, multiply(axial_delta, holders["axial11"])),
    }


def check_poses(nodes, cases):
    """Check all saved joint settings and matrices against the Type A contracts."""
    setup = _contract("type-a-split-head.json")["setup"]
    axes = {row["role"]: row for row in _contract("type-a-control/assemble.json")["expectedAxes"]}
    for limits in _contract("type-a-split-travel.json")["linearLimitsMm"]:
        axes[limits["role"]].update(min=limits["min"], max=limits["max"])
    axes["B"].update(home=setup["initialDeg"], design=setup["designDeg"])
    home = {role: row["home"] for role, row in axes.items()}

    center = setup["centerInX1Mm"]
    b_zero = [0, 0, 1, center[0],
              0, 1, 0, center[1],
              -1, 0, 0, center[2],
              0, 0, 0, 1]
    positions = setup["holderPositionsMm"]
    holders = holder_frames("19", home["B"], setup["designDeg"], center,
                            setup["thicknessMm"], positions["lathe7"], positions["axial11"])
    home_world = _world(home, center, b_zero, holders, home["B"])

    by_role = {row["role"]: row for row in nodes}
    if len(nodes) != len(axes) + 1 or by_role.keys() != axes.keys() | {"Base"}:
        raise ValueError("Expected Base and nine unique loaded axes")
    fields = ("axis", "connection", "control", "inverted", "limitsEnabled",
              "min", "max", "home", "design", "scale")
    max_error = 0.0
    for role, spec in axes.items():
        expected = {field: spec[field] for field in fields}
        _check_fields(by_role[role], dict(expected, parent=spec["parentRole"]), role)
    for role, node in by_role.items():
        max_error = max(max_error, _check_matrix(node["matrix"], IDENTITY,
                                                 f"{role} local matrix"))
        max_error = max(max_error, _check_matrix(node["world"], home_world[role],
                                                 f"{role} loaded world matrix"))

    expected_cases = {
        "home": {},
        "separated": {"Z1": -100, "Y2": 0},
        "contact": {"Z1": -100, "Y2": 26},
        "overlap": {"Z1": -100, "Y2": 30},
        "combined": {"X2": 10, "Z1": -71, "C2": -70, "X1": -37, "C1": 51,
                     "B": 30, "Z2": 12, "Y2": 15, "Y1": 25},
    }
    for role, spec in axes.items():
        for end in ("min", "max"):
            expected_cases[f"{role.lower()}_{end}"] = {role: spec[end]}
    by_name = {row["name"].lower(): row for row in cases}
    if len(cases) != len(expected_cases) or by_name.keys() != expected_cases.keys():
        raise ValueError("Expected all 23 unique position cases")

    matrices = 0
    for name, position in expected_cases.items():
        row = by_name[name]
        _check_fields(row["position"], position, name, exact_keys=True)
        poses = row["poses"]
        expected_world = _world(dict(home, **position), center, b_zero, holders, home["B"])
        if poses.keys() != expected_world.keys():
            raise ValueError(f"{name}: expected 14 pose matrices")
        for role, expected in expected_world.items():
            max_error = max(max_error, _check_matrix(poses[role], expected, f"{name}.{role}"))
            matrices += 1
    return dict(poses=len(cases), matrices=matrices, maxError=max_error)
