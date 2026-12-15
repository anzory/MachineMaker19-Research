"""Reference joint values for the synthetic Swiss Type A fixture."""

from collections import Counter
from copy import deepcopy
from operator import itemgetter

from verify_layout import compare


AXES = (
    "Y1", "X1", "B", "Z1", "C1", "X2", "Z2", "C2", "Y2",
)
JOINT_OVERRIDES = {
    "B": {"home": 0, "design": 0},
    "C2": {"inverted": False, "scale": 2},
    "Y2": {"home": 1},
}


def _joint_values(role, initial, design):
    return {
        "home": initial if role == "B" else 0,
        "design": design if role == "B" else 0,
        "scale": 1,
        "inverted": role == "C2",
    }


def joint_spec(axes, initial, design, *, mismatch=False):
    """Extend the nine expected-axis rows with synthetic joint values."""
    compare(Counter(AXES), Counter(row["role"] for row in axes), "expectedAxes roles")
    rows = deepcopy(axes)
    for row in rows:
        role = row["role"]
        row.update(_joint_values(role, initial, design))
        if mismatch:
            row.update(JOINT_OVERRIDES.get(role, {}))
    return rows


def _check_value(expected, actual, path):
    if type(expected) is bool:
        compare(expected, actual, path)
    elif type(actual) not in (int, float) or actual != expected:
        raise ValueError(f"{path}: expected {expected}, got {actual!r}")


def check_joint_result(assembly, initial, design, *, mismatch=False):
    """Check all moving nodes and the expected-axes comparison independently."""
    reference = {role: _joint_values(role, initial, design) for role in AXES}
    visits = Counter()
    for name, chain in assembly["skeleton"]["kinematicChains"].items():
        for index, node in enumerate(chain):
            if node["joint"] is None:
                continue
            role = node["role"]
            path = f"skeleton.kinematicChains.{name}[{index}]"
            if role not in reference:
                raise ValueError(f"{path}: unexpected axis {role!r}")
            compare(role, node["axis"], f"{path}.axis")
            visits[role] += 1
            joint = node["joint"]
            units = "deg" if role in {"B", "C1", "C2"} else "mm"
            compare(units, joint["units"], f"{path}.joint.units")
            for field, expected in reference[role].items():
                _check_value(expected, joint[field], f"{path}.joint.{field}")

    expected_visits = Counter(AXES)
    # Both tool chains pass through Y1 and X1.
    expected_visits.update(("Y1", "X1"))
    compare(expected_visits, visits, "skeleton.kinematicChains axis visits")

    comparison = assembly["axisComparison"]
    compare(
        dict(matches=not mismatch, actualCount=len(AXES), expectedCount=len(AXES),
             missingFromSpec=[], missingFromSkeleton=[]),
        {key: value for key, value in comparison.items() if key != "differences"},
        "axisComparison",
    )
    expected_differences = []
    if mismatch:
        for role, overrides in JOINT_OVERRIDES.items():
            for field, value in overrides.items():
                actual = reference[role][field]
                if value != actual:
                    expected_differences.append(dict(
                        role=role, field=field, expected=value, actual=actual,
                    ))

    differences = comparison["differences"]
    path = "axisComparison.differences"
    compare(len(expected_differences), len(differences), f"{path} count")
    key = itemgetter("role", "field")
    for expected, actual in zip(
        sorted(expected_differences, key=key), sorted(differences, key=key), strict=True
    ):
        field_path = f"{path}.{expected['role']}.{expected['field']}"
        compare(expected.keys(), actual.keys(), field_path)
        compare(key(expected), key(actual), field_path)
        for field in ("expected", "actual"):
            _check_value(expected[field], actual[field], f"{field_path}.{field}")
