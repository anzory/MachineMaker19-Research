"""Read-only comparison of synthetic Z/YX draft copies. Never loads XML or follows model references."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG
import struct
from tempfile import TemporaryDirectory

from verify_layout import EXAMPLE
from verify_milling_worker import split_pose

SOURCE = EXAMPLE / "reference-mcp20"
LIST = EXAMPLE / "reference-mcp20.files.json"
PINS = "1435046d5ad6b8667a511dcb21cb505dc797b1d3ed3732067fe30935f81a9e0c"
SCHEMA = "mm.milling-files/1"
XML = re.compile(r"MM_[a-f0-9]{32}\.xml")
IMAGE = re.compile(r"Images/(?:Base|[XYZ](?:Part[A-F0-9]{16})?)\.osd")
MIB = 1024 * 1024
FORMAT = "FILES_FORMAT"
UNSAFE = "FILES_UNSAFE_PATH"


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(FORMAT)
        result[key] = value
    return result


def validate(document):
    if (not isinstance(document, dict) or set(document) != {"schema", "files"} or document["schema"] != SCHEMA
            or not isinstance(document["files"], list) or not 2 <= len(document["files"]) <= 66):
        raise ValueError(FORMAT)
    last = ""
    images = total = xml = 0
    for row in document["files"]:
        if not isinstance(row, dict) or set(row) != {"path", "size", "sha256"}:
            raise ValueError(FORMAT)
        key, size, digest = row["path"], row["size"], row["sha256"]
        if (not isinstance(key, str) or type(size) is not int or size <= 0 or not isinstance(digest, str)
                or not re.fullmatch("[0-9a-f]{64}", digest)):
            raise ValueError(FORMAT)
        if IMAGE.fullmatch(key):
            images += 1
            total += size
            limit = 32 * MIB
        elif XML.fullmatch(key):
            xml += 1
            limit = 4 * MIB
        elif key == "Preview.bmp":
            limit = 4 * MIB
        else:
            raise ValueError(UNSAFE)
        if key <= last or size > limit:
            raise ValueError(FORMAT)
        last = key
    if xml != 1 or not 1 <= images <= 64 or total > 128 * MIB:
        raise ValueError(FORMAT)
    return document


def parse(raw):
    if len(raw) > 65536:
        raise ValueError(FORMAT)
    try:
        doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise ValueError(FORMAT) from exc
    return validate(doc)


def checked(path, directory=False):
    st = path.lstat()
    if (getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
            or not (S_ISDIR(st.st_mode) if directory else S_ISREG(st.st_mode) and st.st_nlink == 1)):
        raise ValueError(UNSAFE)
    return st


def entries(root):
    # Only the root and its one Images folder. Unknown files are reported without opening them.
    if not root.is_absolute() or ".." in root.parts or root.drive.startswith("\\\\"):
        raise ValueError(UNSAFE)
    for folder in reversed(root.parents):
        checked(folder, True)
    checked(root, True)
    found = {}
    seen = set()

    def scan(folder):
        for item in folder.iterdir():
            key = item.relative_to(root).as_posix()
            if key == "Images":
                checked(item, True)
                scan(item)
                continue
            if (key.casefold() in seen or any(c in item.name for c in "/\\:") or item.name.endswith((" ", "."))
                    or any(ord(c) < 32 for c in key) or len(key) > 270):
                raise ValueError(UNSAFE)
            seen.add(key.casefold())
            if len(seen) > 256:
                raise ValueError("FILES_LIMIT")
            found[key] = (item, checked(item))
    scan(root)
    return found


def read_exact(item, st):
    with item.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(opened, st) or opened.st_nlink != 1:
            raise ValueError(UNSAFE)
        raw = stream.read(st.st_size + 1)
        if len(raw) != st.st_size or os.fstat(stream.fileno()).st_mtime_ns != st.st_mtime_ns:
            raise ValueError("FILES_CHANGED_DURING_READ")
    return raw


def compare(root, saved):
    expected = {r["path"]: r for r in validate(saved)["files"]}
    actual = entries(root)
    missing = sorted(expected.keys() - actual.keys())
    extra = sorted(actual.keys() - expected.keys())
    changed = []
    for key in sorted(expected.keys() & actual.keys()):
        item, st = actual[key]
        row = expected[key]
        if st.st_size != row["size"] or sha256(read_exact(item, st)).hexdigest() != row["sha256"]:
            changed.append(key)
    return dict(matches=not (missing or changed or extra), missing=missing, changed=changed, extra=extra)


def verify_inventory(draft, images, card):
    """Cross-check a private worker output against both the assignment plan and the actual bytes."""
    xml = Path(draft["xml"])
    inventory = validate(draft["inventory"])
    expected = {xml.name, *images}
    if card:
        expected.add("Preview.bmp")
    if (xml.name != draft["id"] + ".xml" or draft["readBack"] is not True
            or len(expected) != 1 + draft["imageCount"] + int(card)
            or [r["path"] for r in inventory["files"]] != sorted(expected)
            or not compare(xml.parent, inventory)["matches"]):
        raise ValueError("Unexpected draft inventory")


def pinned():
    raw = (EXAMPLE / "reference-mcp20.sha256").read_bytes()
    if sha256(raw).hexdigest() != PINS:
        raise ValueError("Unknown checksum list")
    pins = {line[66:]: line[:64] for line in raw.decode("ascii").splitlines()}
    source = entries(SOURCE)
    if len(pins) != 10 or source.keys() != pins.keys():
        raise ValueError("Unexpected source set")
    payloads = {}
    for key, (item, st) in source.items():
        if not 0 < st.st_size <= 32 * MIB:
            raise ValueError("Unexpected size")
        data = read_exact(item, st)
        if sha256(data).hexdigest() != pins[key]:
            raise ValueError("Source file changed")
        payloads[key] = data
    rows = [dict(path=k, size=len(payloads[k]), sha256=pins[k]) for k in sorted(pins)]
    return validate(dict(schema=SCHEMA, files=rows)), payloads


def shifted(data):
    body, pose, start = split_pose(data)
    if start is None:
        raise ValueError("Expected explicit Matrix")
    # New synthetic payload only. The v2 stream stores translation X at column 3, row 0.
    copy = bytearray(data)
    struct.pack_into("<d", copy, start + 12 * 8, pose[3] + 1)
    pose[3] += 1
    if split_pose(bytes(copy)) != (body, pose, start):
        raise ValueError("Unexpected change outside pose")
    return bytes(copy)


def materialize(root, payloads):
    # Synthetic test names only. Do not write to paths supplied by a comparison document.
    if any(not re.fullmatch(r"(?:Images/)?[a-zA-Z0-9_]+\.(?:osd|bmp|xml|txt)", key) for key in payloads):
        raise ValueError(UNSAFE)
    root.mkdir()
    (root / "Images").mkdir()
    for key, data in payloads.items():
        with (root / key).open("xb") as stream:
            stream.write(data)


def verify(check_copy=None):
    baseline, payloads = pinned()
    raw = LIST.read_bytes()
    if parse(raw) != baseline:
        raise ValueError("Published file list differs from the pinned source")
    xml, = (key for key in payloads if XML.fullmatch(key))
    x, bmp, part = "Images/X.osd", "Preview.bmp", "Images/XPartC713CF9B4B007470.osd"
    variants = [
        ("copy", (), {}, ()),
        ("without-X", (x,), {}, ()),
        ("zero-length-X", (), {x: b""}, ()),
        ("X-pose", (), {x: shifted(payloads[x])}, ()),
        ("part-pose", (), {part: shifted(payloads[part])}, ()),
        ("without-card", (bmp,), {}, ()),
        ("changed-card", (), {bmp: bytes(len(payloads[bmp]))}, ()),
        ("without-xml", (xml,), {}, ()),
        ("wrong-xml", (), {xml: bytes(len(payloads[xml]))}, ()),
        ("extra-file", (), {}, ("Images/Extra.osd",)),
        ("mixed", (x, bmp), {part: payloads["Images/Base.osd"]}, ("extra.txt", "Images/Extra.osd")),
    ]
    with TemporaryDirectory() as temp:
        for name, absent, replacements, additions in variants:
            root = Path(temp).resolve() / name
            data = {k: v for k, v in payloads.items() if k not in absent}
            data.update(replacements)
            data.update({k: b"extra" for k in additions})
            materialize(root, data)
            result = compare(root, parse(raw))
            expected = dict(matches=name == "copy", missing=sorted(absent), changed=sorted(replacements),
                            extra=sorted(additions))
            if check_copy is not None:
                check_copy(root, parse(raw), expected)
            if result != expected or entries(root).keys() != data.keys() or any(
                    (root / k).read_bytes() != v for k, v in data.items()):
                raise ValueError(name)
            print(name, json.dumps(result))
    if pinned() != (baseline, payloads) or LIST.read_bytes() != raw:
        raise ValueError("Original changed")


if __name__ == "__main__":
    verify()
