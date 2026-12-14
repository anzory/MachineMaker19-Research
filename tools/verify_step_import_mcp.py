"""Verify fixture-only STEP import, pinned layout and cleanup over MCP stdio."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copytree
import subprocess
from tempfile import TemporaryDirectory
from threading import Timer

from step_pair import step_assembly
from verify_layout import compare
from verify_step_csharp import inspect_exchange, inspect_layout
from verify_step_csharp_twin import compare as compare_twin_layouts
from verify_step_fixed_pin import call
from verify_step_import import summary_object
from verify_step_nested import check_tree, identify
from verify_step_pair import geometry
from verify_step_reorder import Case


IMPORT = "import_step_assembly"
VERSIONS = {
    "19": (4, 10, (536, 12, 0, 4), (12, 0)),
    "20": (6, 14, (3587, 24, 28, 10), (24, 28)),
}


@contextmanager
def stdio_session(server, installation, workdir, scratch):
    env = dict(os.environ, MM19_HOME=str(installation), TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
    with subprocess.Popen(["dotnet", server], cwd=workdir, env=env, text=True, encoding="utf-8",
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        timer = Timer(300, proc.kill)
        timer.start()
        request_id = 0

        def send(method, params, *, notify=False):
            nonlocal request_id
            request_id += 1
            request = dict(jsonrpc="2.0", method=method, params=params)
            if not notify:
                request["id"] = request_id
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            if notify:
                return
            for line in proc.stdout:
                reply = json.loads(line)
                if reply.get("id") == request_id:
                    if "error" in reply:
                        raise RuntimeError(reply["error"])
                    return reply["result"]
            raise RuntimeError(f"Server stopped before responding to {method}")

        try:
            send("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                                    clientInfo=dict(name="mm-step-import-test", version="1")))
            send("notifications/initialized", {}, notify=True)
            yield send
        finally:
            timer.cancel()
            try:
                # communicate closes stdin and waits for the server to handle EOF and clean up.
                proc.communicate(timeout=30)
            except subprocess.TimeoutExpired as exc:
                proc.kill()
                proc.communicate()
                raise RuntimeError("Server did not exit after stdin EOF") from exc
        if proc.returncode != 0:
            raise RuntimeError(f"Server exited with code {proc.returncode} after stdin EOF")


def import_step(send, source, digest):
    reply = send("tools/call", dict(name=IMPORT, arguments=dict(path=str(source), sourceSha256=digest)))
    text = reply["content"][0]["text"]
    if reply.get("isError") or len(text.encode("utf-8")) > 4096 or len(reply["content"]) != 1:
        raise ValueError(f"Unexpected import response for {source.name}: {text[:160]}")
    return json.loads(text, object_pairs_hook=summary_object)


def read_package(summary, scratch, source, version, order):
    pair_nodes, twin_nodes, _, _ = VERSIONS[version]
    node_count, model_count = (pair_nodes, 2) if order == "Pair" else (twin_nodes, 4)
    path = Path(summary["manifestPath"])
    if not path.is_absolute() or path.name != "pair.mm.json" or not path.is_relative_to(scratch):
        raise ValueError(f"Unexpected temporary manifest path: {path}")
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"Expected a regular manifest file: {path}")
    raw = path.read_bytes()
    compare(dict(manifestPath=str(path), manifestSha256=sha256(raw).hexdigest(),
                 sourceSha256=sha256(source).hexdigest(), temporary=True, units="unknown", nodeCount=node_count,
                 modelCount=model_count, diagnosticCount=0, geometryChecked=False), summary)

    data = json.loads(raw, object_pairs_hook=summary_object)
    if (data["schema"] != "mm.assembly/1" or data["units"] != "unknown" or data["diagnostics"]
            or len(data["nodes"]) != node_count or len(data["models"]) != model_count):
        raise ValueError(f"Unexpected manifest for {version} {order}")

    models, expected_paths = {}, {path}
    for model in data["models"]:
        name = model["path"]
        relative = Path(name)
        if (relative.anchor or ".." in relative.parts or relative.as_posix() != name
                or relative.suffix.lower() != ".osd" or name in models):
            raise ValueError(f"Unexpected relative model path: {name!r}")
        model_path = path.parent / relative
        if model_path.resolve(strict=True) != model_path or not model_path.is_file():
            raise ValueError(f"Expected a regular OSD file: {model_path}")
        mesh = model_path.read_bytes()
        if sha256(mesh).hexdigest() != model["sha256"] or model["ch"] != "not_requested":
            raise ValueError(f"Unexpected OSD digest or CH: {name}")
        models[name] = mesh
        expected_paths.add(model_path)
        expected_paths.update(path.parent / parent for parent in relative.parents if parent != Path("."))
    if set(path.parent.rglob("*")) != expected_paths:
        raise ValueError(f"Unexpected files beside the manifest for {version} {order}")
    return path, data, models


def verify_fixture(send, summary, scratch, source, version, order, *, twin_scale=1):
    path, data, models = read_package(summary, scratch, source, version, order)
    nodes = data["nodes"]
    leaves = [node for node in nodes if node["model"] is not None]
    if len(leaves) != len(models) or {node["model"] for node in leaves} != set(models):
        raise ValueError(f"Expected one OSD per occurrence for {version} {order}")

    _, _, pair_mesh, twin_mesh = VERSIONS[version]
    labels = {}
    if order == "Pair":
        for index, node in enumerate(leaves):
            mesh = models[node["model"]]
            if (len(mesh), *geometry(mesh, index)[:3]) != pair_mesh:
                raise ValueError(f"Unexpected Pair geometry for {version}")
        rows = [dict(nodeId=node["id"], model=node["model"], target=target)
                for node, target in zip(leaves, "XZ", strict=True)]
    else:
        for node in leaves:
            label, surface, lines = identify(models[node["model"]], twin_scale)
            if (surface, lines) != twin_mesh:
                raise ValueError(f"Unexpected Twin geometry for {version} {label}")
            labels[node["id"]] = label
        if list(labels.values()) != [parent + leaf for parent in order for leaf in "AB"]:
            raise ValueError(f"Unexpected Twin order for {version} {order}: {labels}")
        rows = check_tree(nodes, labels)

    pin = summary["manifestSha256"]
    inspect_exchange(send, path, data)
    args = inspect_layout(send, path, rows, fixed=order != "Pair", manifest_pin=pin)
    model_hashes = {model["path"]: model["sha256"] for model in data["models"]}
    hashes = {node["id"]: model_hashes[node["model"]] for node in leaves}
    return Case(path, pin, nodes, labels, hashes, rows), args


def verify_rejections(send, path, source, digest):
    def reject(expected, supplied):
        call(send, IMPORT, dict(path=str(path), sourceSha256=supplied), expected)

    for malformed in (digest.upper(), digest[:-1], "g" + digest[1:]):
        reject("STEP_DIGEST_FORMAT", malformed)
    reject("STEP_DIGEST_MISMATCH", "0" * 64)
    if path.read_bytes() != source:
        raise ValueError("Import modified the rejected input")
    changed = source[:-1] + bytes([source[-1] ^ 1])
    path.write_bytes(changed)
    try:
        reject("STEP_DIGEST_MISMATCH", digest)
        reject("STEP_FIXTURE_REQUIRED", sha256(changed).hexdigest())
        if path.read_bytes() != changed:
            raise ValueError("Import modified the rejected input")
    finally:
        path.write_bytes(source)


def verify_version(server, version, root, sources):
    workdir = root / "STEP inputs"
    scratch = root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    paths = {"Pair": workdir / "Pair.step", "CD": workdir / "Twin CD.stp", "DC": workdir / "Twin DC.step"}
    digests = {order: sha256(source).hexdigest() for order, source in sources.items()}
    for order, path in paths.items():
        path.write_bytes(sources[order])

    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    cases, summaries = {}, {}
    with stdio_session(server, installation, workdir, scratch) as send:
        schemas = {tool["name"]: tool["inputSchema"] for tool in send("tools/list", {})["tools"]}
        schema = schemas[IMPORT]
        parameters = {"path", "sourceSha256"}
        if set(schema["required"]) != parameters or set(schema["properties"]) != parameters:
            raise ValueError(f"Unexpected import schema: {schema}")

        verify_rejections(send, paths["Pair"], sources["Pair"], digests["Pair"])
        for order, path in paths.items():
            if order != "Pair":
                call(send, IMPORT, dict(path=str(path), sourceSha256=digests[order[::-1]]), "STEP_DIGEST_MISMATCH")
            summary = import_step(send, path, digests[order])
            summaries[order] = summary
            cases[order] = verify_fixture(send, summary, scratch, sources[order], version, order)

        compare_twin_layouts(send, cases["CD"], cases["DC"])
        compare_twin_layouts(send, cases["DC"], cases["CD"])
        if len({case.manifest for case, _ in cases.values()}) != len(cases):
            raise ValueError("Imports did not receive independent output paths")
        for order, summary in summaries.items():
            path, data, _ = read_package(summary, scratch, sources[order], version, order)
            if order == "Pair":
                inspect_exchange(send, path, data)
                saved = copytree(path.parent, root / "saved") / path.name
        # A fourth result is deliberately edited after import in a separate directory.
        extra = import_step(send, paths["Pair"], digests["Pair"])
        manifest, _, models = read_package(extra, scratch, sources["Pair"], version, "Pair")
        removed, edited = [manifest.parent / name for name in models]
        if manifest.parent in {case.manifest.parent for case, _ in cases.values()}:
            raise ValueError("Repeated import replaced an existing package")
        removed.unlink()
        edited.write_bytes(b"edited")
        (manifest.parent / "note.txt").write_bytes(b"keep")

    for case, _ in cases.values():
        if case.manifest.parent.exists():
            raise ValueError(f"Temporary export survived stdin EOF: {case.manifest.parent}")
    if {p.name: p.read_bytes() for p in manifest.parent.iterdir()} != {edited.name: b"edited", "note.txt": b"keep"}:
        raise ValueError("Unexpected cleanup after user edits")
    if list(scratch.glob("MachineMakerStepJob-*")):
        raise ValueError("Import staging left behind")
    with stdio_session(server, installation, workdir, scratch) as send:
        _, args = cases["Pair"]
        report = call(send, "inspect_machine_layout", dict(args, path=str(saved)))
        if not report["geometryChecked"] or not report["assemblyComplete"] or report["units"] != "unknown":
            raise ValueError("Relocated Pair failed in a second session")
    with stdio_session(server, root / "absent", workdir, scratch) as send:
        call(send, IMPORT, dict(path=str(paths["Pair"]), sourceSha256=digests["Pair"]),
             "STEP_INSTALLATION_REQUIRED")
    if set(workdir.iterdir()) != set(paths.values()) or any(
            path.read_bytes() != sources[order] for order, path in paths.items()):
        raise ValueError(f"The server modified the STEP input directory for {version}")
    print(version, "Pair, Twin CD/DC, digest guards, EOF cleanup, retained edits and relocated package verified")


def main(server, version=None):
    sources = {"Pair": step_assembly(), "CD": step_assembly(nested=True),
               "DC": step_assembly(nested=True, reverse_root=True)}
    with TemporaryDirectory(prefix="mm-step-import-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected, sources)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
