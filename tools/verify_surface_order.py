"""Rebuild CH after swapping only the order of complete OSD surface blocks on copies."""
import argparse
from collections import Counter, defaultdict, deque
from graphlib import CycleError, TopologicalSorter
import json
import math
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


def validate_tolerance(tolerance_mm):
    if not math.isfinite(tolerance_mm) or tolerance_mm < 0:
        raise ValueError("Tolerance must be finite and nonnegative")


def geometry(block):
    # records() expects commands to start at offset 105.
    commands = records(bytes(105) + block, OSD_FORMATS)
    _, (mode,), _ = next(commands)
    points = tuple(values for code, values, _ in commands if code == 3)
    return (mode, len(points)), points


def unique_matching(candidates, tolerance_mm):
    """Return a bijection from target slots to source indices, rejecting a second solution."""
    owners = {}
    assignment = {}
    for target in candidates:
        pending = deque([target])
        visited = {target}
        previous = {}
        while pending:
            current = pending.popleft()
            for source in candidates[current]:
                if source in previous:
                    continue
                previous[source] = current
                if source not in owners:
                    break
                owner = owners[source]
                if owner not in visited:
                    visited.add(owner)
                    pending.append(owner)
            else:
                continue
            break
        else:
            raise ValueError(f"No one-to-one surface block match within {tolerance_mm:g} mm "
                             "with matching primitive modes and vertex counts and order")

        # Flip the assignments along the alternating path to the free source.
        while source is not None:
            current = previous[source]
            owners[source] = current
            assignment[current], source = source, assignment.get(current)

    # An alternating cycle would allow a second complete assignment.
    alternatives = {target: [owners[source] for source in sources if source != assignment[target]]
                    for target, sources in candidates.items()}
    try:
        TopologicalSorter(alternatives).prepare()
    except CycleError as exc:
        raise ValueError(f"Ambiguous surface block matching within {tolerance_mm:g} mm") from exc
    return assignment


def tolerant_order(source_blocks, target_blocks, tolerance_mm):
    if len(source_blocks) != len(target_blocks):
        raise ValueError("Surface block count differs")
    exact = defaultdict(deque)
    for index, block in enumerate(source_blocks):
        exact[block].append(index)
    order = {}
    remaining = []
    for index, block in enumerate(target_blocks):
        if exact.get(block):
            order[index] = exact[block].popleft()
        else:
            remaining.append(index)

    by_shape = defaultdict(list)
    for block, indices in exact.items():
        if indices:
            shape, points = geometry(block)
            by_shape[shape].extend((index, points) for index in indices)
    candidates = {}
    for index in remaining:
        shape, target = geometry(target_blocks[index])
        if not by_shape[shape]:
            raise ValueError(f"No source block with mode {shape[0]} and {shape[1]} vertices "
                             f"for target block {index} within {tolerance_mm:g} mm")
        candidates[index] = [source_index for source_index, source in by_shape[shape]
                             if all(math.dist(a, b) <= tolerance_mm for a, b in zip(source, target, strict=True))]
        if not candidates[index]:
            raise ValueError(f"No ordered vertex match within {tolerance_mm:g} mm for target block {index}")
    order.update(unique_matching(candidates, tolerance_mm))
    return [source_blocks[order[index]] for index in range(len(target_blocks))]


def permute(original, pattern, tolerance_mm=0):
    validate_tolerance(tolerance_mm)
    before, target = read_osd(original), read_osd(pattern)
    if not tolerance_mm and before[2] == target[2]:
        return None
    cuts = list(spans(original))
    source_blocks = [original[i:j] for i, j in cuts]
    blocks = [pattern[i:j] for i, j in spans(pattern)]
    if tolerance_mm:
        blocks = tolerant_order(source_blocks, blocks, tolerance_mm)
        if blocks == source_blocks:
            return None
    elif Counter(source_blocks) != Counter(blocks):
        raise ValueError("Surface blocks differ in content or multiplicity")
    data = bytearray()
    last = 0
    for (start, end), block in zip(cuts, blocks, strict=True):
        data.extend(original[last:start])
        data.extend(block)
        last = end
    data.extend(original[last:])
    result = read_osd(bytes(data))
    if (result[:2] != before[:2] or result[3] != before[3]
            or (not tolerance_mm and result[2] != target[2])):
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


def verify(left, right, folder, tool, machine_maker, tolerance_mm=0):
    validate_tolerance(tolerance_mm)
    cases = []
    names = []
    for key in left.files:
        for label, src, dst in (("left_to_right", left, right), ("right_to_left", right, left)):
            source, baseline = src.files[key]
            pattern, target = dst.files[key]
            original = source.read_bytes()
            try:
                changed = permute(original, pattern.read_bytes(), tolerance_mm)
            except ValueError as exc:
                raise ValueError(f"node_id={key!r} ({label}): {exc}") from exc
            if changed is None:
                continue
            control, trial = f"original{len(cases)}.osd", f"trial{len(cases)}.osd"
            (folder / control).write_bytes(original)
            (folder / trial).write_bytes(changed)
            names.extend([control, trial])
            cases.append((key, label, control, trial, baseline.read_bytes(), target.read_bytes()))
    if not cases:
        if tolerance_mm:
            return []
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
    parser.add_argument("--tolerance-mm", type=float, default=0,
                        help="Maximum distance in mm between corresponding surface vertices (default: exact)")
    args = parser.parse_args()
    try:
        validate_tolerance(args.tolerance_mm)
        left, right = matched_reports(args.left, args.right)
        with tempfile.TemporaryDirectory(prefix="mm-order-") as tmp:
            rows = verify(left, right, Path(tmp).resolve(), args.audit_tool, args.machine_maker, args.tolerance_mm)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    print(json.dumps(rows, indent=2))
    return 0 if all(row["baseline_reproduced"] and row["target_reproduced"] and row["changed"]
                    for row in rows) else 2


if __name__ == "__main__":
    raise SystemExit(main())
