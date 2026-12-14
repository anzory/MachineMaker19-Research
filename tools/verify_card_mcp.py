"""MM-09 card checks over stdio on private X/Z copies. No CAM launch."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_card_input import EXAMPLE
from verify_fixed_empty import SHARED, DIRECT, EMPTY, SLIDE, tetrahedron
from verify_fixed_transfer import snapshot
from verify_layout import load, stdio_session
from verify_manifest_pin import FOLDER, images, samples
from verify_manifest_swap import request, read_draft


def verify(server, installation, cam):
    check, write = "check_milling_export", "create_milling_draft"
    spec = load(EXAMPLE / "card-input.json")
    original = (EXAMPLE / "card-selective20/Preview.bmp").read_bytes()
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / "input"
        (source / "images").mkdir(parents=True)
        path = source / "pair.mm.json"
        path.write_bytes(samples()["a"])
        for i, data in enumerate(images("a")):
            (source / f"images/{i}.osd").write_bytes(data)
        args = request(path)
        args["layout"] = load(FOLDER / "layout.json")
        image = source / spec["card"]["image"]
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=110) as send:
            def call(tool, job, code="ok"):
                response = send("tools/call", dict(name=tool, arguments=job))
                text = response["content"][0]["text"]
                if response.get("isError"):
                    if code != "ok" and text.rsplit(": ", 1)[-1] == code:
                        return
                    raise ValueError(f"{tool} expected {code}, got {text[:180]}")
                if code != "ok":
                    raise ValueError(f"{tool} accepted {code}")
                return json.loads(text)

            tools = {t["name"]: t["inputSchema"] for t in send("tools/list", {})["tools"]}
            for name in (check, write):
                if ("card" not in tools[name]["properties"] or "context" in tools[name]["properties"]
                        or "card" in tools[name].get("required", [])):
                    raise ValueError("Missing optional card")
            baseline = call(check, args)
            if not baseline["inputsAccepted"] or "card" in baseline:
                raise ValueError("Changed baseline")
            for case in spec["cases"]:
                data = bytearray(original)
                for offset, value in case.get("setBytes", []):
                    data[offset] = value
                image.write_bytes(data)
                card = dict(spec["card"], **case.get("replace", {}))
                if case.get("rehash"):
                    card["sha256"] = sha256(data).hexdigest()
                job = dict(args, card=card)
                report = call(check, job, case["expected"])
                if report is None:
                    call(write, job, case["expected"])
                else:
                    summary = dict(image="Preview.bmp", group="Milling", sha256=card["sha256"], width=16, height=16)
                    if report != dict(baseline, card=summary):
                        raise ValueError(case["id"])
            image.write_bytes(original)
            alias = source / "alias.bmp"
            alias.hardlink_to(image)
            call(check, dict(args, card=dict(spec["card"], image=alias.name)), "CARD_PATH")
            alias.unlink()
            for name in (check, write):
                call(name, dict(args, card=None), "CARD_FORMAT")
                bad = dict(args["layout"], manifestSha256="0"*64)
                call(name, dict(args, layout=bad, card={}), "LAYOUT_MANIFEST_MISMATCH")
                dumps = json.dumps
                wire = '{"image":"other.bmp",' + dumps(spec["card"])[1:]
                with patch("verify_exchange.json.dumps",
                           side_effect=lambda obj: dumps(obj).replace('"DUPLICATE_CARD"', wire)):
                    call(name, dict(args, card="DUPLICATE_CARD"), "CARD_FORMAT")
            # Preflight a valid sibling, then replace one pixel at the same path.
            sibling = source / "Картинка 1.BMP"
            sibling.write_bytes(original)
            job = dict(args, card=dict(spec["card"], image=sibling.name))
            call(check, job)
            sibling.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            call(write, job, "CARD_DIGEST_MISMATCH")
            if set(root.iterdir()) != {source}:
                raise ValueError("Rejected drafts left artifacts")
            sibling.write_bytes(original)
            before, hashes = read_draft(root, call(write, args), False)
            after, checked = read_draft(root, call(write, job), False)
            if hashes != checked or sibling.read_bytes() != original:
                raise ValueError("Adding the card changed a model or the input")
            for xml, present in ((before, False), (after, True)):
                machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
                for key, value in (("Image", "Preview.bmp"), ("Group", "Milling")):
                    values = [n.get("DefaultValue") for n in machine.findall(key)]
                    if values != ([value] if present else []):
                        raise ValueError(key)
                if machine.findall("Developer") or machine.findall("ToolChangeMachineState"):
                    raise ValueError("Unexpected metadata")
                bmp = xml.parent / "Preview.bmp"
                if bmp.exists() != present or (present and bmp.read_bytes() != original):
                    raise ValueError("Incorrect preview")
            fixture = load(EXAMPLE / "fixed-example.json")
            doc = load(EXAMPLE / "example.mm.json")
            doc["diagnostics"] = []
            for model in doc["models"]:
                data = {SHARED: tetrahedron(SLIDE), DIRECT: EMPTY}[model["path"]]
                model["sha256"] = sha256(data).hexdigest()
                (source / model["path"]).write_bytes(data)
            path.write_bytes(json.dumps(doc).encode())
            for binding in fixture["layout"]["bindings"]:
                binding["target"] = "X"
            fixture["layout"]["manifestSha256"] = sha256(path.read_bytes()).hexdigest()
            fixed = dict(path=str(path), layout=fixture["layout"], poses=load(EXAMPLE / "poses.json"),
                         fixedNodeIds=fixture["fixedNodeIds"], allowEmptyAxes=["X"], card=job["card"])
            report = call(check, fixed)
            if not report["inputsAccepted"] or [a["status"] for a in report["assignments"]].count("EMPTY_AXIS") != 1:
                raise ValueError("Unexpected empty-axis plan")
            result = call(write, fixed)
            xml = Path(result["xml"]).resolve(strict=True)
            if xml.parent.parent.parent != root or not result["readBack"] or result["imageCount"] != 3:
                raise ValueError("Unexpected fixed draft")
            actual = snapshot(xml.parent)
            del actual[xml.name]
            expected = {p: h for p, h in snapshot(EXAMPLE / "card-selective20").items() if not p.endswith(".xml")}
            if actual != expected:
                raise ValueError("Expected the same three OSD files and preview as Selective")
            print("16 input cases, null, duplicate, priority, link, swap, clean rejection and three drafts verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("server", "installation", "cam"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
