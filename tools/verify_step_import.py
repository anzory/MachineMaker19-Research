"""Verify the supervised STEP import response and digest checks for the pinned Pair."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from assembly_exchange import manifest
from audit_assembly import audit_tree, model_path
from verify_step_csharp import EXAMPLE, step_assembly, verify
from verify_layout import load, stdio_session
from verify_step_fixed_pin import call
from verify_step_supervisor import build


def summary_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate import response fields")
    return fields


def verify_response(stdout, cad, version, count=0, *, twin=False):
    if len(stdout) > 4096:
        raise ValueError(f"STEP import response is {len(stdout)} bytes")
    summary = json.loads(stdout.decode("utf-8"), object_pairs_hook=summary_object)
    manifest_path = cad.parent / "export" / "pair.mm.json"
    expected = {
        "manifestPath": str(manifest_path),
        "manifestSha256": sha256(manifest_path.read_bytes()).hexdigest(),
        "sourceSha256": sha256(cad.read_bytes()).hexdigest(),
        "temporary": True,
        "units": "unknown",
        "nodeCount": ({"19": 10, "20": 14} if twin else {"19": 4, "20": 6})[version],
        "modelCount": 4 if twin else 2,
        "diagnosticCount": count,
        "geometryChecked": False,
    }
    if summary != expected or any(type(summary[key]) is not type(value) for key, value in expected.items()):
        raise ValueError(f"Unexpected STEP import response for version {version}: {summary!r}")
    return summary


def verify_diagnostics(server, summary, count):
    raw = Path(summary["manifestPath"]).read_bytes()
    doc = json.loads(raw)
    if b"PRIVATE" in raw or len(doc["diagnostics"]) != count or any(
            item != {"code": "converter_error", "line": i}
            for i, item in enumerate(doc["diagnostics"], 1)):
        raise ValueError("Unexpected log content or missing diagnostic")
    if count == 1:
        # Pin the bytes from the import response, never a freshly computed replacement.
        leaves = [node for node in doc["nodes"] if node["model"] is not None]
        layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"],
                      bindings=[dict(nodeId=n["id"], target=t) for n, t in zip(leaves, "XZ", strict=True)],
                      manifestSha256=summary["manifestSha256"])
        with stdio_session(server, timeout=60) as send:
            args = dict(path=summary["manifestPath"], layout=layout)
            result = call(send, "inspect_machine_layout", args)
            if (not result["geometryChecked"] or result["assemblyComplete"] or result["millimetresDeclared"]
                    or result["diagnostics"] != doc["diagnostics"]):
                raise ValueError("Input diagnostic lost")
            layout["manifestSha256"] = summary["sourceSha256"]
            call(send, "inspect_machine_layout", args, "LAYOUT_MANIFEST_MISMATCH")


def exercise(server, parent, version, name, source, digest, error=None, log=None):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        job = root / "Задание Pair"
        scratch = root / "temporary"
        job.mkdir()
        if error is None:
            scratch.mkdir()
        cad = job / "pair.step"
        cad.write_bytes(source)
        env = dict(os.environ, TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
        result = subprocess.run(["dotnet", parent, "--import", version, digest] + ([log] if log else []),
                                cwd=job, env=env, capture_output=True, timeout=180)
        if cad.read_bytes() != source:
            raise ValueError(f"{name}: STEP import changed its input")
        if error is not None:
            if (result.returncode != 1 or result.stdout or error not in result.stderr
                    or set(root.iterdir()) != {job} or set(job.iterdir()) != {cad}):
                raise ValueError((name, result.returncode, result.stdout[-200:], result.stderr[-400:]))
            print(version, name, error.decode("ascii"))
            return

        if log == "log-over":
            if (result.returncode != 1 or result.stdout or b"Child exit 1" not in result.stderr
                    or set(job.iterdir()) != {cad} or any(scratch.iterdir())):
                raise ValueError("Unexpected publication beyond the diagnostic limit")
            print(version, log, "rejected before publication")
            return
        if result.returncode:
            raise ValueError((name, result.returncode, result.stdout[-200:], result.stderr[-400:]))
        ready = job / "ready"
        if (set(root.iterdir()) != {job, scratch} or set(job.iterdir()) != {cad, ready}
                or any(scratch.iterdir())):
            raise ValueError(f"{name}: unexpected STEP import leftovers")
        imported = ready / "pair.step"
        if imported.read_bytes() != source:
            raise ValueError(f"{name}: published different STEP input")
        count = {None: 0, "log-one": 1, "log-limit": 65536}[log]
        summary = verify_response(result.stdout, imported, version, count)
        if log:
            verify_diagnostics(server, summary, count)
            print(version, log, count, "diagnostics, response bytes", len(result.stdout))
        else:
            verify(server, version, imported, manifest_pin=summary["manifestSha256"])
        return summary


def check_snapshot(parent, root, version, source, digest, changed):
    # Switch the caller's file after the parent has verified and buffered the Pair.
    job = root / ("snapshot-" + version)
    scratch = root / ("tmp-" + version)
    job.mkdir()
    scratch.mkdir()
    cad = job / "pair.step"
    cad.write_bytes(source)
    env = dict(os.environ, TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
    with subprocess.Popen(["dotnet", parent, "--import", version, digest, "pause"],
                          cwd=job, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        if proc.stderr.readline().strip() != b"Snapshot ready":
            raise ValueError("Missing signal after digest check")
        cad.write_bytes(changed)
        out, err = proc.communicate(b"continue\n", timeout=180)
        if proc.returncode or err:
            raise ValueError((proc.returncode, err[-300:]))
    imported = job / "ready" / "pair.step"
    if cad.read_bytes() != changed or imported.read_bytes() != source or any(scratch.iterdir()):
        raise ValueError("Unexpected STEP snapshot")
    response = verify_response(out, imported, version)
    print(version, "source changed after snapshot, original digest preserved")
    return response


def check_missing(server, root):
    # @anzory's separate exchange control (Research #1, 7700940357). No native conversion.
    tree = root / "missing.json"
    tree.write_text(json.dumps(dict(Name="root", Items=[dict(Name=n, Model="absent.OSD")
                                                        for n in ("A", "B")])), encoding="utf-8")
    report = dict(nodes=[], logs=[], errors=[], ch=[])
    data = manifest(tree, report, audit_tree(tree, report), model_path)
    path = root / "missing.mm.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with stdio_session(server, timeout=60) as send:
        result = call(send, "inspect_assembly", dict(path=str(path)))
    if (result["complete"] or result["nodes"] != data["nodes"] or len(result["nodes"]) != 3
            or [m["path"] for m in result["models"]] != ["absent.OSD"]
            or result["diagnostics"] != [dict(code="missing_osd", line=None)] * 2):
        raise ValueError("Expected root, two references, one missing model and two diagnostics")
    print("Repeated missing model: 3 nodes, 1 model, 2 diagnostics")


def main(server):
    source = (EXAMPLE / "pair.step").read_bytes()
    if source != step_assembly():
        raise ValueError("Unexpected STEP fixture")
    digest = sha256(source).hexdigest()
    changed = source[:-1] + bytes([source[-1] ^ 1])
    changed_digest = sha256(changed).hexdigest()
    rejections = (
        ("uppercase digest", source, digest.upper(), b"STEP_DIGEST_FORMAT"),
        ("short digest", source, digest[:-1], b"STEP_DIGEST_FORMAT"),
        ("non-hex digest", source, "g" + digest[1:], b"STEP_DIGEST_FORMAT"),
        ("wrong digest", source, changed_digest, b"STEP_DIGEST_MISMATCH"),
        ("changed input", changed, digest, b"STEP_DIGEST_MISMATCH"),
        ("unpinned input", changed, changed_digest, b"STEP_FIXTURE_REQUIRED"),
    )
    with TemporaryDirectory() as temp:
        parent = build(Path(temp).resolve() / "build", False)
        for name, fixture, supplied_digest, error in rejections:
            exercise(server, parent, "19", name, fixture, supplied_digest, error)
        first = {v: exercise(server, parent, v, f"Pair {v}", source, digest) for v in ("19", "20")}
        controls = build(Path(temp).resolve() / "controls", True)
        check_missing(server, Path(temp).resolve())
        for version in ("19", "20"):
            second = check_snapshot(controls, Path(temp).resolve(), version, source, digest, changed)
            print(version, "same STEP, different manifest digest",
                  first[version]["manifestSha256"] != second["manifestSha256"])
        for log in ("log-one", "log-limit", "log-over"):
            exercise(server, controls, "19", log, source, digest, log=log)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    main(parser.parse_args().server.resolve(strict=True))
