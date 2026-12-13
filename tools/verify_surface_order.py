"""Rebuild CH after swapping only the order of complete OSD surface blocks on copies."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from compare_assembly_geometry import OSD_FORMATS, matched_reports, read_osd, records


def spans(data):
    """Offsets include Begin and End. read_osd validates the stream before extraction."""
    mode = None
    for code, values, pos in records(data, OSD_FORMATS):
        if code == 0:
            start, mode = pos - 1, values[0]
        elif code == 1:
            if mode >= 4:
                yield start, pos
            mode = None
        elif mode is not None and mode >= 4 and code not in (2, 3, 4):
            raise ValueError("Unexpected non-surface command inside a surface block")


def permute(original, pattern):
    before, target = read_osd(original), read_osd(pattern)
    if before[2] == target[2]:
        return None
    cuts = list(spans(original))
    blocks = [pattern[i:j] for i, j in spans(pattern)]
    if Counter(original[i:j] for i, j in cuts) != Counter(blocks):
        raise ValueError("Surface blocks differ in content or multiplicity")
    data = bytearray()
    last = 0
    for (start, end), block in zip(cuts, blocks, strict=True):
        data.extend(original[last:start])
        data.extend(block)
        last = end
    data.extend(original[last:])
    result = read_osd(bytes(data))
    if result[:2] != before[:2] or result[2] != target[2] or result[3] != before[3]:
        raise ValueError("Permutation changed the mesh, lines or snap counts")
    return bytes(data)


def rebuild(folder, names, tool, machine_maker):
    tree = folder / "test.json"
    tree.write_text(json.dumps({"Items": [{"Model": name} for name in names]}), encoding="utf-8")
    cmd = [sys.executable, "-B", str(tool.resolve(strict=True)), str(tree),
           "--machine-maker", str(machine_maker.resolve(strict=True)), "--ch-all"]
    env = dict(os.environ, TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder), PYTHONUTF8="1")
    run = subprocess.run(cmd, stdout=subprocess.PIPE, check=True, env=env)
    outputs = {}
    for entry in json.loads(run.stdout)["ch"]:
        path = Path(entry["path"]).resolve(strict=True)
        if entry["status"] != "ok" or not path.is_relative_to(folder) or path.suffix.lower() != ".ch":
            raise ValueError("Expected CH in the temporary directory")
        outputs[entry["Model"]] = path.read_bytes()
    if set(outputs) != set(names):
        raise ValueError("Incomplete CH generation")
    return outputs


def verify(left, right, folder, tool, machine_maker):
    cases = []
    names = []
    for key in left.files:
        for label, src, dst in (("left_to_right", left, right), ("right_to_left", right, left)):
            source, baseline = src.files[key]
            pattern, target = dst.files[key]
            original = source.read_bytes()
            changed = permute(original, pattern.read_bytes())
            if changed is None:
                continue
            control, trial = f"original{len(cases)}.osd", f"trial{len(cases)}.osd"
            (folder / control).write_bytes(original)
            (folder / trial).write_bytes(changed)
            names.extend([control, trial])
            cases.append((key, label, control, trial, baseline.read_bytes(), target.read_bytes()))
    if not cases:
        raise ValueError("No changed surface sequences to test")
    outputs = rebuild(folder, names, tool, machine_maker)
    return [dict(node_id=key, direction=label, baseline_reproduced=outputs[control] == baseline,
                 changed=outputs[control] != outputs[trial], target_reproduced=outputs[trial] == target)
            for key, label, control, trial, baseline, target in cases]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    parser.add_argument("--machine-maker", type=Path, required=True, help="Local trusted MachineMaker installation")
    parser.add_argument("--audit-tool", type=Path, default=Path(__file__).with_name("audit_assembly.py"),
                        help="Trusted local audit_assembly.py with --ch-all support")
    args = parser.parse_args()
    left, right = matched_reports(args.left, args.right)
    with tempfile.TemporaryDirectory(prefix="mm-order-") as tmp:
        rows = verify(left, right, Path(tmp).resolve(), args.audit_tool, args.machine_maker)
    print(json.dumps(rows, indent=2))
    return 0 if all(row["baseline_reproduced"] and row["target_reproduced"] and row["changed"]
                    for row in rows) else 2


if __name__ == "__main__":
    raise SystemExit(main())
