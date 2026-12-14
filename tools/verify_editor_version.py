"""Verify the installed MachineMaker PlayerSettings before writing new temporary test machines."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from verify_machine_card import EXAMPLE, verify


def identify(installation):
    # Draft checks reuse check_version without reading Unity PlayerSettings.
    from decompile_install import CACHE

    unity_path = str(CACHE / "tools/unity-python")
    if unity_path not in sys.path:
        sys.path.insert(0, unity_path)
    import UnityPy

    folder = installation / "MachineMaker_Data"
    raw = (folder / "globalgamemanagers").read_bytes()
    hashes = {"globalManagersSha256": sha256(raw).hexdigest(),
              "assemblySha256": sha256((folder / "Managed/Assembly-CSharp.dll").read_bytes()).hexdigest(),
              "coreSha256": sha256((folder / "Managed/MachineCore.dll").read_bytes()).hexdigest()}
    builds = json.loads((EXAMPLE / "editor-builds.json").read_text(encoding="utf-8"))
    matches = [item for item in builds if all(item[k] == v for k, v in hashes.items())]
    if len(matches) != 1:
        raise ValueError("Unreviewed editor build")
    build = matches[0]
    environment = UnityPy.load(raw)
    obj, = [item for item in environment.objects if item.type.name == "PlayerSettings"]
    doc = obj.read_typetree()
    if (doc["productName"] != "MachineMaker" or doc["bundleVersion"] != build["bundleVersion"]
            or build["isNightBuildVersion"] is not False):
        raise ValueError("Unexpected editor metadata")
    print(f"PlayerSettings path ID {obj.path_id}, {obj.byte_size} bytes, bundleVersion {doc['bundleVersion']}")
    return build


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("server", "installation", "cam"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    server, installation, cam = (path.resolve(strict=True) for path in vars(args).values())
    verify(server, installation, cam, editor=identify(installation))
