"""Run a pinned STEP pair in a private C# process and verify its exchange via Python and MCP."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from assembly_exchange import manifest
from audit_assembly import audit_logs, audit_tree, model_path
from audit_osd import decode
from verify_exchange import stdio_session
from verify_fixed_transfer import snapshot
from verify_layout import EXAMPLE, load
from verify_milling_worker import IDENTITY
from verify_step_fixed_pin import call
from verify_step_pair import geometry, step_assembly

PROJECT = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>net10.0</TargetFramework>
    <OutputType>Exe</OutputType>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
    <NuGetAudit>false</NuGetAudit>
  </PropertyGroup>
</Project>"""


def build(root, *, controls=False):
    root.mkdir()
    shutil.copyfile(Path(__file__).with_name("StepPairProbe.cs"), root / "Program.cs")
    (root / "PairProbe.csproj").write_text(PROJECT, encoding="utf-8")
    (root / "NuGet.Config").write_text(
        "<configuration><packageSources><clear/></packageSources></configuration>", encoding="utf-8")
    extra = ["-p:DefineConstants=PAIR_TEST"] if controls else []
    subprocess.run(["dotnet", "build", "-c", "Release", "--disable-build-servers", "-v:q", *extra], cwd=root,
                   check=True, timeout=90)
    return (root / "bin/Release/net10.0/PairProbe.dll").resolve(strict=True)


def run(worker, version, root, source, invalid=False, *, twin=False):
    root.mkdir()
    scratch = root / "tmp"
    scratch.mkdir()
    folder = root / "job"
    folder.mkdir()
    cad = folder / "pair.step"
    cad.write_bytes(source)
    command = ["dotnet", worker, version] + (["twin"] if twin else [])
    result = subprocess.run(command, cwd=folder, capture_output=True, timeout=60,
                            env=dict(os.environ, TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch)))
    if cad.read_bytes() != source:
        raise ValueError("Input changed")
    if invalid:
        if result.returncode != 1 or b"Expected private pair fixture" not in result.stderr or list(folder.iterdir()) != [cad]:
            raise ValueError("Unexpected response to wrong digest")
        return
    if result.returncode:
        print("Output extensions", [p.suffix for p in folder.rglob("*")])
        raise ValueError((version, result.returncode, result.stderr.decode("utf-8", "replace")[-350:]))
    return cad


def read_export(cad, count):
    out = cad.parent / "export"
    tree = out / "pair.step.JSON"
    path = out / "pair.mm.json"
    data = json.loads(path.read_bytes())
    report = dict(nodes=[], logs=[], errors=[], ch=[])
    audit_logs(cad, out, report)
    files = audit_tree(tree, report)
    if (len(files) != count or data != manifest(tree, report, files, model_path) or data["diagnostics"]
            or data["units"] != "unknown" or data["schema"] != "mm.assembly/1"):
        raise ValueError("Different interpretations of the same native export")
    return path, data, report


def inspect_exchange(send, path, data):
    out = path.parent
    inspection = call(send, "inspect_assembly", dict(path=str(path)))
    if (inspection["schema"] != "mm.inspection/1" or not inspection["complete"]
            or inspection["diagnostics"] or inspection["nodes"] != data["nodes"] or inspection["units"] != "unknown"
            or [(r["path"], r["status"], r["ch"]) for r in inspection["models"]]
            != [(r["path"], "ok", "not_requested") for r in data["models"]]):
        raise ValueError("MCP inspection failed")
    for item in inspection["models"]:
        decoded, _, _ = decode((out / item["path"]).read_bytes())
        for key in ("vertices", "normals", "groups", "lines", "snaps"):
            if item["mesh"][key] != decoded[key.capitalize()]:
                raise ValueError(f"Different MCP mesh count for {key}")


def inspect_layout(send, path, rows, *, fixed=False, manifest_pin=None):
    layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"],
                  bindings=[dict(nodeId=r["nodeId"], target=r["target"]) for r in reversed(rows)],
                  manifestSha256=sha256(path.read_bytes()).hexdigest() if manifest_pin is None else manifest_pin)
    args = dict(path=str(path), layout=layout)
    if call(send, "preview_machine_layout", args)["assignments"] != rows:
        raise ValueError("Incorrect preview")
    inspected = call(send, "inspect_machine_layout", args)
    if (inspected["units"] != "unknown" or inspected["millimetresDeclared"] or inspected["diagnostics"]
            or not inspected["assemblyComplete"] or not inspected["geometryChecked"]
            or inspected["assignments"] != [dict(r, status="ok") for r in rows]):
        raise ValueError("Incorrect layout or units")
    base = dict(frame="Base", units="mm",
                placements=[dict(nodeId=r["nodeId"], matrixRowMajor=IDENTITY) for r in rows])
    poses = dict(args, basePoses=base)
    if fixed:
        poses["fixedNodeIds"] = [r["nodeId"] for r in rows]
    call(send, "localize_milling_poses", poses, "POSE_UNITS")
    return args


def verify(server, version, cad, *, manifest_pin=None):
    before = snapshot(cad.parent)
    path, data, report = read_export(cad, 2)
    out = path.parent
    expected = {"19": (4, 536, 12, 0, 4), "20": (6, 3587, 24, 28, 10)}[version]
    nodes = [node for node in data["nodes"] if node["model"] is not None]
    if len(nodes) != 2:
        raise ValueError("Incomplete pair")
    for index, (node, item) in enumerate(zip(nodes, data["models"], strict=True)):
        if node["model"] != item["path"] or item["ch"] != "not_requested":
            raise ValueError("Unexpected link")
        raw = (out / item["path"]).read_bytes()
        if sha256(raw).hexdigest() != item["sha256"] or (len(data["nodes"]), len(raw), *geometry(raw, index)[:3]) != expected:
            raise ValueError("Wrong content or geometry")
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    with stdio_session(server, installation, timeout=60) as send:
        inspect_exchange(send, path, data)
        rows = [dict(nodeId=n["id"], target=t, model=n["model"]) for n, t in zip(nodes, "XZ", strict=True)]
        args = inspect_layout(send, path, rows, manifest_pin=manifest_pin)
        wrong = dict(args["layout"], manifestSha256=sha256(cad.read_bytes()).hexdigest())
        call(send, "preview_machine_layout", dict(args, layout=wrong), "LAYOUT_MANIFEST_MISMATCH")
    if before != snapshot(cad.parent):
        raise ValueError("Verification changed files")
    print(version, "nodes / bytes / surface / lines / distinct", expected,
          "logs", len(report["logs"]), "C# = Python, MCP X/Z complete, units and digest guards passed")


def main(server):
    source = (EXAMPLE / "pair.step").read_bytes()
    if source != step_assembly():
        raise ValueError("Unexpected STEP fixture")
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        worker = build(root / "build")
        run(worker, "19", root / "invalid", source[:-1] + bytes([source[-1] ^ 1]), invalid=True)
        for version in ("19", "20"):
            verify(server, version, run(worker, version, root / version, source))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    main(parser.parse_args().server.resolve(strict=True))
