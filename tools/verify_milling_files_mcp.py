"""Cross-check a relocated synthetic draft over MCP without loading MachineCore or parsing its XML."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_layout import stdio_session
from verify_milling_files import FORMAT, UNSAFE, compare, materialize, pinned, verify as controls

TOOL = "check_milling_files"


def check(send, root, inventory, expected=None, error=None):
    reply = send("tools/call", dict(name=TOOL, arguments=dict(path=str(root), inventory=inventory)))
    text = reply["content"][0]["text"]
    if error and reply.get("isError") and text.rsplit(": ", 1)[-1] == error:
        return
    if error or reply.get("isError"):
        raise ValueError(f"Expected {error}, got {text[:160]}")
    report = json.loads(text)
    if (expected is None or report["schema"] != "mm.milling-files-check/1"
            or report["matches"] is not expected["matches"]
            or any(report[k] != expected[k] for k in ("missing", "changed", "extra"))
            or any(report[k] is not False for k in ("authenticityChecked", "camVerified", "motionChecked", "chChecked"))):
        raise ValueError(f"Unexpected result for {root.name}")


def balanced_copy(send, root, inventory, files):
    """Reproduce @anzory's equal-total control, Research #1 comment 7699542919."""
    part = "Images/XPartC713CF9B4B007470.osd"
    base = files["Images/Base.osd"]
    missing = ["Images/X.osd", "Preview.bmp"]
    copy = {k: v for k, v in files.items() if k not in missing}
    copy[part] = copy["Images/Extra.osd"] = base
    copy["extra.txt"] = b"A" * 610
    if any(len(d) != 10 or sum(map(len, d.values())) != 12046 for d in (files, copy)):
        raise ValueError("Expected equal counts and lengths")
    if len(base) != 448 or sum(a != b for a, b in zip(files[part], base, strict=True)) != 88:
        raise ValueError("Unexpected byte differences")
    materialize(root, copy)
    expected = dict(matches=False, missing=missing, changed=[part], extra=["Images/Extra.osd", "extra.txt"])
    if compare(root, inventory) != expected:
        raise ValueError("Unexpected balanced comparison")
    check(send, root, inventory, expected)
    if {k: (root / k).read_bytes() for k in copy} != copy:
        raise ValueError("Balanced copy changed")


def verify(server, installation):
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=90) as send:
        spec, = [t for t in send("tools/list", {})["tools"] if t["name"] == TOOL]
        schema = spec["inputSchema"]
        if (spec["annotations"]["readOnlyHint"] is not True or set(schema["required"]) != {"path", "inventory"}
                or set(schema["properties"]) != {"path", "inventory"}):
            raise ValueError("Unexpected tool declaration")
        controls(lambda root, inventory, expected: check(send, root, inventory, expected))

        folder = Path(temp).resolve()
        inventory, files = pinned()
        balanced_copy(send, folder / "Одинаковый размер", inventory, files)
        changed_case = files.copy()
        changed_case["Images/x.osd"] = changed_case.pop("Images/X.osd")
        root = folder / "Регистр"
        materialize(root, changed_case)
        check(send, root, inventory, dict(matches=False, missing=["Images/X.osd"], changed=[], extra=["Images/x.osd"]))
        root = folder / "Проверка"
        materialize(root, files)
        for override, error in ((dict(path="Images/../x.osd"), UNSAFE), (dict(size=True), FORMAT),
                                (dict(size=0), FORMAT), (dict(sha256="A"*64), FORMAT), (dict(extra=0), FORMAT)):
            bad = deepcopy(inventory)
            bad["files"][0].update(override)
            check(send, root, bad, error=error)
        check(send, root, dict(inventory, files=inventory["files"][::-1]), error=FORMAT)
        check(send, root, dict(inventory, files=inventory["files"]*2), error=FORMAT)
        check(send, folder / "absent", inventory, error="FILES_NOT_FOUND")
        linked = folder / "links"
        materialize(linked, files)
        os.link(linked / "Images/X.osd", folder / "alias.osd")
        check(send, linked, inventory, error=UNSAFE)
        unknown = folder / "nested"
        materialize(unknown, files)
        (unknown / "unplanned").mkdir()
        check(send, unknown, inventory, error=UNSAFE)
        check(send, root, inventory, dict(matches=True, missing=[], changed=[], extra=[]))
        if not compare(root, inventory)["matches"]:
            raise ValueError("Recovery changed the copy")
        print("13 copy comparisons including equal totals, 10 rejections and successful recovery")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path, nargs="?")
    args = parser.parse_args()
    verify(args.server.resolve(strict=True), args.installation.resolve(strict=True) if args.installation else None)
