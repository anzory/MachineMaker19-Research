"""Replay synthetic changes to two fresh native exports. The test-only reader never invokes Load."""
import argparse
from contextlib import contextmanager, nullcontext
import ctypes
from ctypes import wintypes
import json
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from assembly_exchange import manifest
from audit_assembly import audit_logs, audit_tree, model_path
from verify_exchange import stdio_session
from verify_fixed_transfer import snapshot
from verify_layout import EXAMPLE, load
from verify_milling_worker import IDENTITY
from verify_step_csharp import build, run, verify
from verify_step_fixed_pin import call
from verify_step_pair import step_assembly


@contextmanager
def locked(path):
    """Deny even a read open on a synthetic file for the duration of one replay."""
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = api.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        try:
            path.read_bytes()
        except PermissionError:
            yield
        else:
            raise ValueError("Expected exclusive lock")
    finally:
        api.CloseHandle(handle)


def replay(worker, folder, failure=None, lock=None):
    before = snapshot(folder)
    path = folder / "export/pair.mm.json"
    with locked(lock) if lock else nullcontext():
        result = subprocess.run(["dotnet", *worker], cwd=folder, capture_output=True, timeout=15)
    after = snapshot(folder)
    if failure:
        if result.returncode != 1 or failure.encode() not in result.stderr or after != before or path.exists():
            raise ValueError((folder.name, failure, result.returncode, result.stderr[:180]))
        return
    if result.returncode or not path.is_file():
        raise ValueError((folder.name, result.returncode, result.stderr[:180]))
    del after["export/pair.mm.json"]
    if after != before:
        raise ValueError("Replay changed inputs")
    return path


def clone(parent, folder):
    shutil.copytree(parent, folder, ignore=shutil.ignore_patterns("pair.mm.json"))
    return folder / "export"


def positive(worker, send, source, root, name, logs, lines):
    folder = root / name
    out = clone(source, folder)
    for filename, data in logs.items():
        with (folder / filename).open("xb") as file:
            file.write(data)
    path = replay(worker, folder)
    raw = path.read_bytes()
    if any(token in raw for token in (b"PRIVATE", b"LogSTEP", b"ERR:", b"file:", b"C:")):
        raise ValueError("Log content or path leaked")
    doc = json.loads(raw)
    tree = out / "pair.step.JSON"
    audit = dict(nodes=[], logs=[], errors=[], ch=[])
    audit_logs(folder / "pair.step", out, audit)
    models = audit_tree(tree, audit)
    expected = manifest(tree, audit, models, model_path)
    diagnostics = [dict(code="converter_error", line=i) for i in lines]
    if doc != expected or doc["diagnostics"] != diagnostics or len(audit["logs"]) != len(logs):
        raise ValueError((name, doc["diagnostics"], expected["diagnostics"]))
    # Only this pinned mm fixture has already passed verify() against the known STEP corners.
    # Keep the native exchange unchanged. The separate control retains every diagnostic.
    reviewed = out / "reviewed.mm.json"
    with reviewed.open("xb") as file:
        file.write(json.dumps(dict(doc, units="mm")).encode("utf-8"))
    nodes = [node for node in doc["nodes"] if node["model"] is not None]
    bindings = [dict(nodeId=n["id"], target=t) for n, t in zip(nodes, "XZ", strict=True)]
    layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"], bindings=bindings,
                  manifestSha256=sha256(raw).hexdigest())
    before = snapshot(folder)
    report = call(send, "inspect_assembly", dict(path=str(path)))
    if (report["complete"] is not (not lines) or report["diagnostics"] != diagnostics
            or report["nodes"] != doc["nodes"] or report["units"] != "unknown"
            or [m["status"] for m in report["models"]] != ["ok", "ok"]
            or before != snapshot(folder)):
        raise ValueError(f"Unexpected inspection for {name}")
    view = call(send, "inspect_machine_layout", dict(path=str(path), layout=layout))
    if (view["assemblyComplete"] is not (not lines) or not view["geometryChecked"]
            or view["millimetresDeclared"] or view["diagnostics"] != diagnostics):
        raise ValueError(f"Unexpected layout for {name}")
    coords = dict(frame="Base", units="mm",
                  placements=[dict(nodeId=n["id"], matrixRowMajor=IDENTITY) for n in nodes])
    pin = dict(layout, manifestSha256=sha256(reviewed.read_bytes()).hexdigest())
    args = dict(path=str(reviewed), layout=pin)
    poses = call(send, "localize_milling_poses", dict(args, basePoses=coords))["poses"]
    plan = call(send, "check_milling_export", dict(args, poses=poses))
    if (plan["inputsAccepted"] is not (not lines) or plan["diagnostics"] != diagnostics
            or plan["blockers"] != (["SOURCE_DIAGNOSTICS"] if lines else [])
            or [a["status"] for a in plan["assignments"]] != ["ok", "ok"]
            or plan["chChecked"] or plan["kinematicsChecked"] or snapshot(folder) != before):
        raise ValueError(f"Unexpected export decision for {name}")


def negative(worker, source, root):
    def setup(name):
        out = clone(source, root / name)
        first, second = sorted(out.glob("*.OSD"))
        return out, out / "pair.step.JSON", first, second

    for index, value in enumerate(("../outside.OSD", "C:/outside.OSD", "nested/x.OSD", "a.OSD:stream", "")):
        out, tree, first, second = setup(f"model-{index}")
        data = tree.read_text(encoding="utf-8-sig")
        if data.count(first.name) != 1:
            raise ValueError("Missing fixture model")
        tree.write_text(data.replace(first.name, value), encoding="utf-8")
        replay(worker, out.parent, "Unmatched OSD" if value else "Unexpected pair shape", lock=first)
    out, tree, first, second = setup("duplicate")
    data = tree.read_text(encoding="utf-8-sig")
    tree.write_text(data.replace("{", '{"Name":"duplicate",', 1), encoding="utf-8")
    replay(worker, out.parent, "Json", lock=first)
    out, tree, first, second = setup("extra")
    extra = out / "unexpected.txt"
    extra.write_bytes(b"PRIVATE")
    replay(worker, out.parent, "Unexpected converter output", lock=extra)
    out, tree, first, second = setup("directory")
    (out / "unplanned").mkdir()
    replay(worker, out.parent, "Unexpected directory", lock=tree)
    out, tree, first, second = setup("missing")
    first.rename(root / "absent.OSD")
    replay(worker, out.parent, "Incomplete pair", lock=second)
    out, tree, first, second = setup("duplicate-use")
    data = tree.read_text(encoding="utf-8-sig")
    tree.write_text(data.replace(first.name, second.name), encoding="utf-8")
    replay(worker, out.parent, "Unmatched OSD", lock=first)
    for name in ("model", "tree", "log"):
        out, tree, first, second = setup("hardlink-" + name)
        log = out / "LogSTEP.txt"
        log.write_bytes(b"PRIVATE")
        os.link({"model": first, "tree": tree, "log": log}[name], root / ("alias-" + name))
        replay(worker, out.parent, "Unsafe file")
    out, tree, first, second = setup("large-log")
    (out / "LogSTEP.txt").write_bytes(b"ERR:\n"*65537)
    replay(worker, out.parent, "Too many diagnostics", lock=second)
    out, tree, first, second = setup("large-tree")
    tree.write_bytes(b" " * (4194304 + 1))
    replay(worker, out.parent, "Unexpected file", lock=first)


def controls(worker, server, version, source, root):
    before = snapshot(source)
    root.mkdir()
    worker = (worker, "replay" + version)
    negative(worker, source, root)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    with stdio_session(server, installation, timeout=60) as send:
        positive(worker, send, source, root, "clean", {}, [])
        positive(worker, send, source, root, "warnings", {"LogSTEP.txt": b" WARN:\r\n ERR:\nerr:ignored"}, [])
        positive(worker, send, source, root, "source-log",
                 {"pair.step (LogSTEP).txt": "ERR:PRIVATE\r\n\r\nWARN:\nERR:PRIVATE".encode("utf-8-sig")}, [1, 4])
        positive(worker, send, source, root, "export-log",
                 {"export/(LogSTEP).txt": "Текст\rERR:PRIVATE\r\nERR:PRIVATE".encode("cp1251")}, [2, 3])
        positive(worker, send, source, root, "both", {
            "pair(LogSTEP).txt": b"one\n\nERR:PRIVATE C:/PRIVATE",
            "export/pair.step(LogSTEP).txt": b"ERR:PRIVATE\nERR:PRIVATE",
            "export/LogSTEP.txt": "ok\u2028ERR:PRIVATE".encode("utf-8"),
        }, [3, 2, 1, 2])
        positive(worker, send, source, root, "recovery", {}, [])
    if snapshot(source) != before:
        raise ValueError("Native fixture changed")
    print(version, "6 replay reports, 15 rejections, original export unchanged")


def main(server):
    source = (EXAMPLE / "pair.step").read_bytes()
    if source != step_assembly():
        raise ValueError("Unexpected STEP fixture")
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        worker = build(root / "build", controls=True)
        run(worker, "19", root / "bad", source[:-1] + bytes([source[-1] ^ 1]), invalid=True)
        for version in ("19", "20"):
            cad = run(worker, version, root / version, source)
            verify(server, version, cad)
            controls(worker, server, version, cad.parent, root / ("controls-" + version))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    main(parser.parse_args().server.resolve(strict=True))
