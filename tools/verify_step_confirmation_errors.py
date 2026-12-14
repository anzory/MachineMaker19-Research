"""Verify STEP confirmation rejections and EOF cleanup through MCP stdio."""
import argparse
import json
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from step_confirmation import digest, read_checked
from step_pair import step_assembly
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_step_confirmation import controls
from verify_step_fixed_pin import call
from verify_step_import import summary_object
from verify_step_import_mcp import VERSIONS, import_step, read_package, stdio_session


CONFIRM = "confirm_step_units"


def reject(send, scratch, args, expected):
    entries = set(scratch.rglob("*"))
    files = snapshot(scratch)
    if expected is None:
        # An absent required argument can be rejected by SDK binding or by JSON-RPC.
        # Match the error envelope without depending on the SDK's wording.
        try:
            reply = send("tools/call", dict(name=CONFIRM, arguments=args))
        except RuntimeError as exc:
            if not exc.args or not isinstance(exc.args[0], dict) or type(exc.args[0].get("code")) is not int:
                raise
        else:
            if reply.get("isError") is not True:
                raise ValueError("Confirmation accepted a request without units")
    else:
        call(send, CONFIRM, args, expected)
    if set(scratch.rglob("*")) != entries or snapshot(scratch) != files:
        raise ValueError(f"Confirmation rejection changed temporary files: {expected}")


def verify_tampering(send, scratch, args, manifest, data, models):
    original = read_checked(manifest)
    changed = original + b"\n"
    manifest.write_bytes(changed)
    try:
        reject(send, scratch, args, "STEP_MANIFEST_MISMATCH")
        reject(send, scratch, dict(args, manifestSha256=digest(changed)), "STEP_MANIFEST_MISMATCH")
    finally:
        manifest.write_bytes(original)

    a, b = [node["model"] for node in data["nodes"] if node["model"] is not None]
    original_a, replacement = models[a], models[b]
    if len(original_a) != len(replacement) or original_a == replacement:
        raise ValueError("Expected distinct A and B OSD files of equal size")
    target = manifest.parent / a
    compare(original_a, read_checked(target))
    target.write_bytes(replacement)
    try:
        reject(send, scratch, args, "OSD_DIGEST_MISMATCH")

        # Re-pin both layers after the A/B swap (issuecomment-7702069285).
        # Self-consistent hashes still differ from the server's import receipt.
        forged = dict(data, models=[
            dict(model, sha256=digest(replacement)) if model["path"] == a else model
            for model in data["models"]
        ])
        previous = digest(original_a).encode("ascii")
        if original.count(previous) != 1:
            raise ValueError("Expected one hash for A")
        forged_bytes = original.replace(previous, digest(replacement).encode("ascii"), 1)
        compare(forged, json.loads(forged_bytes, object_pairs_hook=summary_object))
        if len(forged_bytes) != len(original) or digest(forged_bytes) == args["manifestSha256"]:
            raise ValueError("Unexpected manifest change")
        manifest.write_bytes(forged_bytes)
        reject(send, scratch, dict(args, manifestSha256=digest(forged_bytes)), "STEP_MANIFEST_MISMATCH")
    finally:
        manifest.write_bytes(original)
        target.write_bytes(original_a)

    extra = manifest.parent / "unexpected.txt"
    with extra.open("xb") as stream:
        stream.write(b"Added by the test")
    try:
        reject(send, scratch, args, "STEP_OUTPUT_INVALID")
    finally:
        extra.unlink()

    target.unlink()
    try:
        reject(send, scratch, args, "STEP_OUTPUT_INVALID")
    finally:
        with target.open("xb") as stream:
            stream.write(original_a)


def confirm(send, scratch, args, manifest, data, models, source_sha):
    entries = set(scratch.iterdir())
    reply = send("tools/call", dict(name=CONFIRM, arguments=args))
    content = reply["content"]
    if reply.get("isError") or len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"Confirmation failed: {reply}")
    result = json.loads(content[0]["text"], object_pairs_hook=summary_object)
    path = Path(result["manifestPath"])
    if (path.parent in entries or path.parent.parent != scratch or path.name != manifest.name
            or path.resolve(strict=True) != path or not path.is_file()
            or set(scratch.iterdir()) != entries | {path.parent}):
        raise ValueError(f"Unexpected confirmation path: {path}")
    raw = path.read_bytes()
    pin = digest(raw)
    compare(dict(sourceSha256=source_sha, inputManifestSha256=args["manifestSha256"],
                 manifestSha256=pin, manifestPath=str(path), units="mm", temporary=True), result)
    compare(dict(data, units="mm"), json.loads(raw, object_pairs_hook=summary_object))
    compare({name: digest(osd) for name, osd in models.items()} | {path.name: pin},
            snapshot(path.parent))
    return path, pin


def verify(server, root, version):
    work, scratch = root / "inputs", root / "server temp"
    work.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    source = step_assembly("mm")
    source_sha = digest(source)
    step = work / "Pair STEP confirmation errors.step"
    step.write_bytes(source)

    with stdio_session(server, installation, work, scratch) as send:
        schema = next(tool["inputSchema"] for tool in send("tools/list", {})["tools"]
                      if tool["name"] == CONFIRM)
        parameters = {"path", "manifestSha256", "units"}
        if set(schema["required"]) != parameters or set(schema["properties"]) != parameters:
            raise ValueError(f"Unexpected confirmation schema: {schema}")

        summary = import_step(send, step, source_sha)
        manifest, data, models = read_package(summary, scratch, source, version, "Pair")
        original_files = snapshot(manifest.parent)
        _, layout = controls(send, version, "mm", summary, scratch, source)
        pin = summary["manifestSha256"]
        args = dict(path=layout["path"], manifestSha256=pin, units="mm")

        reject(send, scratch, dict(path=args["path"], manifestSha256=pin), None)
        for units in ("unknown", "cm", "m", "MM", ""):
            reject(send, scratch, dict(args, units=units), "STEP_UNITS_REQUIRED")
        for malformed in (pin.upper(), pin[:-1], "g" + pin[1:]):
            reject(send, scratch, dict(args, manifestSha256=malformed), "STEP_DIGEST_FORMAT")
        wrong_pin = ("1" if pin[0] == "0" else "0") + pin[1:]
        reject(send, scratch, dict(args, manifestSha256=wrong_pin), "STEP_MANIFEST_MISMATCH")

        unknown = copytree(manifest.parent, scratch / "unregistered copy") / manifest.name
        reject(send, scratch, dict(args, path=str(unknown)), "STEP_IMPORT_REQUIRED")
        with stdio_session(server, installation, work, scratch) as foreign:
            reject(foreign, scratch, args, "STEP_IMPORT_REQUIRED")
        compare(original_files, snapshot(manifest.parent))

        # The imported Pair is a disposable synthetic export under this test's private TEMP.
        verify_tampering(send, scratch, args, manifest, data, models)
        compare(original_files, snapshot(manifest.parent))
        reviewed, reviewed_pin = confirm(send, scratch, args, manifest, data, models, source_sha)
        reject(send, scratch, dict(args, path=str(reviewed), manifestSha256=reviewed_pin),
               "STEP_IMPORT_REQUIRED")
        compare(original_files, snapshot(manifest.parent))

        edited = reviewed.parent / next(iter(models))
        compare(models[edited.name], read_checked(edited))
        kept = {edited.name: b"Modified confirmed OSD", "note.txt": b"Added after confirmation"}
        edited.write_bytes(kept[edited.name])
        with (reviewed.parent / "note.txt").open("xb") as stream:
            stream.write(kept["note.txt"])

    if manifest.parent.exists():
        raise ValueError(f"Unchanged import survived stdin EOF: {manifest.parent}")
    compare(kept, {file.name: file.read_bytes() for file in reviewed.parent.iterdir()})
    compare(original_files, snapshot(unknown.parent))
    if set(scratch.iterdir()) != {unknown.parent, reviewed.parent}:
        raise ValueError("Unexpected temporary folders after stdin EOF")
    if set(work.iterdir()) != {step} or step.read_bytes() != source:
        raise ValueError("STEP input directory changed")
    print(version, "STEP confirmation rejected invalid inputs and preserved edited/added files after EOF")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    options = parser.parse_args()
    with TemporaryDirectory(prefix="mm-step-confirm-errors-") as temp:
        for selected in (options.version,) if options.version else VERSIONS:
            verify(options.server.resolve(strict=True), Path(temp).resolve() / selected, selected)
