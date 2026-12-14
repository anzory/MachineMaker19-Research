"""Research prototype for an optional manifestSha256 on a saved MM-09 layout."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from verify_base_points import HEAD, SLIDE, tetrahedron
from verify_layout import EXAMPLE, compare, load, stdio_session
from verify_milling_worker import IDENTITY


FOLDER = EXAMPLE / "manifest-pin"
KEY = "manifestSha256"
FORMAT = "LAYOUT_FORMAT"
MISMATCH = "LAYOUT_MANIFEST_MISMATCH"


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(FORMAT)
    return result


def check_pin(manifest, layout):
    """Check only the proposed field on otherwise valid manifest and layout bytes."""
    try:
        plan = json.loads(layout, object_pairs_hook=unique)
    except (ValueError, UnicodeError) as error:
        raise ValueError(FORMAT) from error
    if not isinstance(plan, dict) or set(plan) - {"nodes", "bindings", KEY}:
        raise ValueError(FORMAT)
    if KEY in plan:
        pin = plan[KEY]
        if not isinstance(pin, str) or re.fullmatch("[a-f0-9]{64}", pin) is None:
            raise ValueError(FORMAT)
        if sha256(manifest).hexdigest() != pin:
            raise ValueError(MISMATCH)
    return plan


def samples():
    a, b = [(FOLDER / f"{letter}.mm.json").read_bytes() for letter in "ab"]
    return dict(a=a, b=b, bom=b"\xef\xbb\xbf" + a, crlf=a.replace(b"\n", b"\r\n"), space=a+b" ")


def cases(inputs):
    layout = (FOLDER / "layout.json").read_bytes()
    plain = json.loads(layout)
    pin = plain.pop(KEY)
    for name in inputs:
        yield name, name, layout
    for name in "ab":
        yield "legacy-" + name, name, json.dumps(plain).encode()
    for name in ("bom", "crlf", "space"):
        digest = sha256(inputs[name]).hexdigest()
        yield "matched-" + name, name, json.dumps(dict(plain, manifestSha256=digest)).encode()
    for name, value in (("zeros", "0"*64), ("uppercase", pin.upper()), ("length63", pin[:-1]),
                        ("length65", pin+"0"), ("nonhex", pin[:-1]+"g"), ("newline", pin+"\n"),
                        ("null", None), ("number", 123), ("boolean", True), ("array", []), ("object", {})):
        yield name, "a", json.dumps(dict(plain, manifestSha256=value)).encode()
    yield "duplicate", "a", b'{"manifestSha256":"' + pin.encode() + b'",' + layout[1:]
    yield "wrongKey", "a", layout.replace(b"manifestSha256", b"ManifestSha256")


def images(name):
    points = (HEAD, SLIDE) if name == "b" else (SLIDE, HEAD)
    return [tetrahedron(p, IDENTITY) for p in points]


def verify():
    inputs = samples()
    expected = load(FOLDER / "expected.json")
    compare(expected["sha256"], {name: sha256(data).hexdigest() for name, data in inputs.items()})
    results = {}
    for case, name, layout in cases(inputs):
        raw = inputs[name]
        try:
            plan = check_pin(raw, layout)
        except ValueError as error:
            results[case] = str(error)
            continue
        targets = {b["nodeId"]: b["target"] for b in plan["bindings"]}
        rows = [dict(nodeId=n["id"], target=targets[n["id"]], model=n["model"])
                for n in json.loads(raw)["nodes"] if n["model"] is not None]
        compare(expected["assignments"], rows)
        results[case] = "ok"
    compare(expected["results"], results)
    print(f"Prototype: {len(results)} cases, {len(inputs)} distinct digests")


def verify_baseline(server):
    """Measure the older MCP efe489f without assuming it supports the proposal."""
    inputs = samples()
    expected = load(FOLDER / "expected.json")["assignments"]
    plan = load(FOLDER / "layout.json")
    legacy = {key: value for key, value in plan.items() if key != KEY}
    with TemporaryDirectory() as temp, stdio_session(server, timeout=60) as send:
        for name in "ab":
            folder = Path(temp).resolve() / name
            folder.mkdir()
            path = folder / "test.mm.json"
            path.write_bytes(inputs[name])
            for layout in (plan, legacy):
                args = dict(path=str(path), layout=layout)
                result = send("tools/call", dict(name="preview_machine_layout", arguments=args))
                text = result["content"][0]["text"]
                if KEY in layout:
                    if not result.get("isError") or text.rsplit(": ", 1)[-1] != FORMAT:
                        raise ValueError("Unexpected baseline response for the proposed field")
                elif result.get("isError") or json.loads(text)["assignments"] != expected:
                    raise ValueError("Unexpected legacy preview")
            (folder / "images").mkdir()
            for index, data in enumerate(images(name)):
                (folder / f"images/{index}.osd").write_bytes(data)
            result = send("tools/call", dict(name="inspect_machine_layout", arguments=dict(path=str(path), layout=legacy)))
            if result.get("isError"):
                raise ValueError(result["content"][0]["text"][:150])
            report = json.loads(result["content"][0]["text"])
            compare([dict(row, status="ok") for row in expected], report["assignments"])
            if not report["assemblyComplete"] or not report["geometryChecked"]:
                raise ValueError("Incomplete legacy inspection")
    print("Baseline: two LAYOUT_FORMAT responses, two legacy previews and two inspections")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="Optional path to the unmodified MCP efe489f DLL")
    args = parser.parse_args()
    verify()
    if args.baseline:
        verify_baseline(args.baseline.resolve(strict=True))
