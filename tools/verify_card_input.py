"""Research-only input checks for a pinned, uncompressed machine-card bitmap."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import struct
from tempfile import TemporaryDirectory


EXAMPLE = Path(__file__).resolve().parents[1] / "contracts/layout"
LIMIT = 4 * 1024 * 1024
MAX_SIDE = 2048
FORMAT = "CARD_FORMAT"
PATH = "CARD_PATH"
INVALID = "CARD_BMP_INVALID"
DIGEST = "CARD_DIGEST_MISMATCH"
LARGE = "CARD_TOO_LARGE"


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(FORMAT)
    return result


def parse_card(raw):
    try:
        card = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError) as error:
        raise ValueError(FORMAT) from error
    if not isinstance(card, dict) or set(card) != {"image", "sha256"}:
        raise ValueError(FORMAT)
    name, digest = card["image"], card["sha256"]
    if not isinstance(name, str) or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError(FORMAT)
    if (not name.lower().endswith(".bmp") or name[0] in " ." or len(name.encode("utf-16-le", "surrogatepass")) > 510
            or any(not c.isprintable() or c in '<>:"/\\|?*' for c in name)
            or re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                            name.split(".", 1)[0].rstrip(" ").upper())):
        raise ValueError(PATH)
    return name, digest


def dimensions(data):
    if len(data) < 54:
        raise ValueError(INVALID)
    magic, size, reserved, offset = struct.unpack_from("<2sIII", data)
    header, w, h, planes, depth, compression, pixels, _, _, used, important = struct.unpack_from(
        "<IiiHHIIiiII", data, 14)
    if ((magic, size, reserved, offset, header, planes, depth, compression, used, important)
            != (b"BM", len(data), 0, 54, 40, 1, 24, 0, 0, 0)
            or not (1 <= w <= MAX_SIDE and 1 <= h <= MAX_SIDE)):
        raise ValueError(INVALID)
    required = ((3 * w + 3) // 4) * 4 * h
    if pixels not in (0, required) or offset + required != len(data):
        raise ValueError(INVALID)
    return w, h


def read_card(folder, raw):
    """The test controls the parent folder. Check the same bytes that will be written."""
    name, digest = parse_card(raw)
    path = folder / name
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(PATH)
        if info.st_size > LIMIT:
            raise ValueError(LARGE)
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(info, opened) or opened.st_nlink != 1:
                raise ValueError(PATH)
            data = stream.read(LIMIT + 1)
    except FileNotFoundError as error:
        raise ValueError("CARD_NOT_FOUND") from error
    except OSError as error:
        raise ValueError("CARD_READ_FAILED") from error
    if len(data) > LIMIT:
        raise ValueError(LARGE)
    if sha256(data).hexdigest() != digest:
        raise ValueError(DIGEST)
    dimensions(data)
    return data


def write_copy(folder, raw, destination):
    data = read_card(folder, raw)
    with (destination / "Preview.bmp").open("xb") as stream:
        stream.write(data)


def verify():
    spec = json.loads((EXAMPLE / "card-input.json").read_text(encoding="utf-8"))
    data = (EXAMPLE / "card-selective20/Preview.bmp").read_bytes()
    card = spec["card"]
    if sha256(data).hexdigest() != card["sha256"] or dimensions(data) != (16, 16):
        raise ValueError("Reference bitmap changed")
    with TemporaryDirectory() as temp:
        folder = Path(temp).resolve()
        source = folder / card["image"]
        destination = folder / "out"
        destination.mkdir()
        for case in spec["cases"]:
            variant = bytearray(data)
            for offset, value in case.get("setBytes", []):
                variant[offset] = value
            source.write_bytes(variant)
            plan = dict(card, **case.get("replace", {}))
            if case.get("rehash"):
                plan["sha256"] = sha256(variant).hexdigest()
            try:
                read_card(folder, json.dumps(plan))
                actual = "ok"
            except ValueError as error:
                actual = str(error)
            if actual != case["expected"]:
                raise ValueError(f"{case['id']}: got {actual}")
        raw = json.dumps(card)
        source.write_bytes(data)
        read_card(folder, raw)
        source.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        try:
            write_copy(folder, raw, destination)
        except ValueError as error:
            if str(error) != DIGEST or list(destination.iterdir()):
                raise
        else:
            raise ValueError("A changed bitmap was copied")
        source.write_bytes(data)
        write_copy(folder, raw, destination)
        if (destination / "Preview.bmp").read_bytes() != data:
            raise ValueError("Copy differs")
    print(f"{len(spec['cases'])} input cases, replacement rejected, exact copy verified")


if __name__ == "__main__":
    verify()
