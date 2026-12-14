"""Verify native STEP unit confirmation and package cleanup through MCP stdio."""
import argparse
import json
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from step_confirmation import TOKEN, digest
from step_pair import step_assembly
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_step_confirmation import LOCALIZE, controls, local_args, reviewed, stale
from verify_step_fixed_pin import call
from verify_step_import import summary_object
from verify_step_import_mcp import VERSIONS, import_step, stdio_session
from verify_step_mcp_units import PINS


CONFIRM = "confirm_step_units"
CONFIRMED_TOKEN = b'"units":"mm"'


def confirm(send, summary, before, scratch, allocated):
    original = Path(summary["manifestPath"])
    pin = summary["manifestSha256"]
    arguments = dict(path=str(original), manifestSha256=pin, units="mm")
    reply = send("tools/call", dict(name=CONFIRM, arguments=arguments))
    content = reply["content"]
    if reply.get("isError") or len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"Unexpected confirmation response: {str(content)[:160]}")
    receipt = json.loads(content[0]["text"], object_pairs_hook=summary_object)
    path = Path(receipt["manifestPath"])
    if (not path.is_absolute() or path.name != "pair.mm.json" or not path.is_relative_to(scratch)
            or path.parent == scratch or path.parent in allocated
            or any(path.parent.is_relative_to(folder) or folder.is_relative_to(path.parent)
                   for folder in allocated)
            or path.resolve(strict=True) != path or not path.is_file()):
        raise ValueError(f"Unexpected confirmation path: {path}")
    raw = path.read_bytes()
    new_pin = digest(raw)
    compare(dict(sourceSha256=summary["sourceSha256"], inputManifestSha256=pin,
                 manifestSha256=new_pin, manifestPath=str(path), units="mm", temporary=True), receipt)
    if (new_pin == pin or raw.count(CONFIRMED_TOKEN) != 1
            or raw.replace(CONFIRMED_TOKEN, TOKEN, 1) != original.read_bytes()):
        raise ValueError(f"Confirmation changed bytes outside the units declaration: {path}")
    assets = set(before) - {original.name}
    if (snapshot(path.parent) != {**before, path.name: new_pin}
            or {item.relative_to(path.parent) for item in path.parent.rglob("*")}
            != {item.relative_to(original.parent) for item in original.parent.rglob("*")}
            or any((path.parent / name).read_bytes() != (original.parent / name).read_bytes()
                   for name in assets)):
        raise ValueError(f"Confirmation changed the package contents: {path}")
    allocated.add(path.parent)
    return path, new_pin


def verify(server, version, root):
    work, scratch, saved = (root / name for name in ("STEP inputs", "server temp", "saved"))
    for folder in (work, scratch, saved):
        folder.mkdir(parents=True)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {unit: step_assembly(unit) for unit in PINS}
    sources.update(CD=step_assembly(nested=True), DC=step_assembly(nested=True, reverse_root=True))
    inputs = {}
    for kind, source in sources.items():
        pin = digest(source)
        if kind in PINS and (len(source), pin) != PINS[kind]:
            raise ValueError(f"Unexpected Pair STEP fixture: {kind}")
        path = work / f"{kind}.step"
        path.write_bytes(source)
        inputs[kind] = path, pin

    originals, receipts, plans = {}, {}, {}
    with stdio_session(server, installation, work, scratch) as send:
        schemas = {tool["name"]: tool["inputSchema"] for tool in send("tools/list", {})["tools"]}
        schema = schemas[CONFIRM]
        parameters = {"path", "manifestSha256", "units"}
        if set(schema["required"]) != parameters or set(schema["properties"]) != parameters:
            raise ValueError(f"Unexpected confirmation schema: {schema}")

        for kind, (source_path, pin) in inputs.items():
            summary = import_step(send, source_path, pin)
            folder = Path(summary["manifestPath"]).parent
            rows, args = controls(send, version, kind, summary, scratch, sources[kind])
            if folder in originals:
                raise ValueError(f"Imports shared a directory: {folder}")
            originals[folder] = snapshot(folder)
            receipts[kind] = summary, rows, args

        allocated = set(originals)
        for kind, (summary, rows, args) in receipts.items():
            old = Path(args["path"])
            path, pin = confirm(send, summary, originals[old.parent], scratch, allocated)
            updated = dict(path=str(path), layout=dict(args["layout"], manifestSha256=pin))
            stale(send, dict(args, path=str(path)), rows)
            stale(send, dict(updated, path=str(old)), rows)
            reviewed(send, updated, rows)
            call(send, LOCALIZE, local_args(args, rows), "POSE_UNITS")
            plans[kind] = updated, rows

        for first, second in (("CD", "DC"), ("DC", "CD")):
            args, rows = plans[first]
            stale(send, dict(args, path=plans[second][0]["path"]), rows)

        summary, rows, args = receipts["mm"]
        old = Path(args["path"])
        path, pin = confirm(send, summary, originals[old.parent], scratch, allocated)
        first = plans["mm"][0]
        if pin != first["layout"]["manifestSha256"]:
            raise ValueError("Repeated confirmation produced a different manifest hash")
        reviewed(send, first, rows)
        repeated = dict(first, path=str(path))
        reviewed(send, repeated, rows)
        plans["mm repeated"] = repeated, rows

        relocated = []
        for kind, (args, rows) in plans.items():
            path = Path(args["path"])
            copied = copytree(path.parent, saved / kind) / path.name
            if snapshot(copied.parent) != snapshot(path.parent):
                raise ValueError(f"Relocated confirmation changed: {copied}")
            relocated.append((dict(args, path=str(copied)), rows))
        if any(snapshot(folder) != before for folder, before in originals.items()):
            raise ValueError("An original import changed before EOF")

    remaining = [folder for folder in allocated if folder.exists()]
    if remaining or list(scratch.glob("MachineMakerStepJob-*")):
        raise ValueError(f"Temporary imports or confirmations survived EOF: {remaining}; scratch: {scratch}")
    if set(work.iterdir()) != {path for path, _ in inputs.values()} or any(
            path.read_bytes() != sources[kind] for kind, (path, _) in inputs.items()):
        raise ValueError("The source STEP files changed")
    with stdio_session(server, root / "no-installation", work, scratch) as send:
        for args, rows in relocated:
            reviewed(send, args, rows, reader=False)
    with stdio_session(server, installation, work, scratch) as send:
        for args, rows in relocated:
            reviewed(send, args, rows)
    print(version, "5 STEP fixtures, 6 native confirmations, stale pins, EOF cleanup and relocated packages verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    options = parser.parse_args()
    server = options.server.resolve(strict=True)
    with TemporaryDirectory(prefix="mm-step-confirm-mcp-") as temp:
        for selected in (options.version,) if options.version else VERSIONS:
            verify(server, selected, Path(temp).resolve() / selected)
