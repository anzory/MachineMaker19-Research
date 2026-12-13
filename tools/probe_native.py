"""Windows x64. Exercise the installed CAD and convex-hull exporters on a private copy."""
import argparse
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import shutil
import tempfile


def bind(dll, name, returns, *args):
    func = getattr(dll, name)
    func.restype = returns
    func.argtypes = args
    return func


def default_machine_maker():
    return Path(os.environ["ProgramData"]) / "Sprut Technology/SprutCAM/Version 19/MachineMaker"


@contextmanager
def native_environment(root):
    native = root / "OSDMaker/bin"
    previous_dir = Path.cwd()
    previous_path = os.environ.get("PATH", "")
    try:
        os.chdir(root)
        os.environ["PATH"] = os.pathsep.join((previous_path, str(native), str(root / "CHMaker")))
        yield
    finally:
        os.environ["PATH"] = previous_path
        os.chdir(previous_dir)


def export_cad(root, cad, out):
    native = root / "OSDMaker/bin"
    wide = ctypes.c_wchar_p
    with native_environment(root), os.add_dll_directory(str(native)):
        dll = ctypes.WinDLL(str(native / "OSDMaker.dll"))
        start = bind(dll, "Initialize", None, ctypes.c_int)
        load = bind(dll, "Load", ctypes.c_int, wide)
        export = bind(dll, "ConvertToExplorer", ctypes.c_int, wide, wide, ctypes.c_uint8)
        stop = bind(dll, "Finalize", None)
        start(0)
        try:
            if not load(str(cad)):
                raise RuntimeError("Load failed")
            if not export(str(out), "", 0):
                raise RuntimeError("ConvertToExplorer failed")
        finally:
            stop()


def generate_ch(root, osd):
    ch_dir = root / "CHMaker"
    wide = ctypes.c_wchar_p
    with native_environment(root), os.add_dll_directory(str(ch_dir)):
        ch = ctypes.WinDLL(str(ch_dir / "CHMaker.dll"))
        decompose = bind(ch, "ConvexDecomposeMeshFromOSDFile", ctypes.c_uint8, wide,
                         ctypes.c_int, ctypes.POINTER(ctypes.c_wchar), ctypes.c_int)
        result = ctypes.create_unicode_buffer(32767)
        if not decompose(str(osd), 1, result, len(result)):
            raise RuntimeError("Convex decomposition failed")
        hull = Path(result.value)
        if not hull.is_file():
            raise ValueError("Missing convex hull file")
        return hull.absolute()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cad", type=Path)
    parser.add_argument("--machine-maker", type=Path, default=default_machine_maker())
    args = parser.parse_args()
    root = args.machine_maker.resolve()
    source = args.cad.resolve(strict=True)
    work = Path(tempfile.mkdtemp(prefix="mm19-cad-"))
    cad = Path(shutil.copy2(source, work / source.name))
    out = work / "export"
    out.mkdir()
    print(work, flush=True)
    export_cad(root, cad, out)
    tree = json.loads((out / (cad.name + ".JSON")).read_text(encoding="utf-8-sig"))

    def models(node):
        if node.get("Model"):
            yield out / node["Model"]
        for child in node.get("Items") or []:
            yield from models(child)

    parts = list(models(tree))
    if not parts or not all(p.is_file() for p in parts):
        raise ValueError("Incomplete CAD geometry tree")
    hull = generate_ch(root, parts[0])
    print(json.dumps({"models": len(parts), "first_osd_bytes": parts[0].stat().st_size,
                      "hull_bytes": hull.stat().st_size, "hull_path": str(hull)}))


if __name__ == "__main__":
    main()
