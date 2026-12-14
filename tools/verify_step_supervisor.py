"""Exercise supervised Pair exports in normal and fault-injection builds on Windows."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from verify_fixed_transfer import snapshot
from verify_step_csharp import EXAMPLE, PROJECT, step_assembly, verify


def build(root, controls):
    root.mkdir()
    for name in ("StepPairProbe.cs", "StepPairSupervisor.cs"):
        shutil.copyfile(Path(__file__).with_name(name), root / name)
    project = PROJECT.replace("<PropertyGroup>", "<PropertyGroup><StartupObject>StepPairSupervisor</StartupObject>")
    (root / "Parent.csproj").write_text(project, encoding="utf-8")
    (root / "NuGet.Config").write_text(
        "<configuration><packageSources><clear/></packageSources></configuration>", encoding="utf-8")
    extra = ["-p:DefineConstants=PAIR_SUPERVISOR_TEST"] if controls else []
    subprocess.run(["dotnet", "build", "-c", "Release", "--disable-build-servers", "-v:q", *extra],
                   cwd=root, check=True, timeout=90)
    return (root / "bin/Release/net10.0/Parent.dll").resolve(strict=True)


def exercise(server, parent, root, version, controls):
    job, scratch = root / "Задание Pair", root / "temporary"
    job.mkdir(parents=True)
    scratch.mkdir()
    original = (EXAMPLE / "pair.step").read_bytes()
    if original != step_assembly():
        raise ValueError("Unexpected input")
    (job / "pair.step").write_bytes(original)
    env = dict(os.environ, TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
    proc = subprocess.run(["dotnet", parent, version], cwd=job, env=env, capture_output=True, timeout=180)
    expected = ["Rejected " + name for name in ("exit", "stall", "missing", "partial", "empty", "image")]
    if proc.returncode or proc.stdout.decode().splitlines() != (expected if controls else []) + ["Ready"]:
        raise ValueError((proc.returncode, proc.stdout[-200:], proc.stderr[-400:]))
    folders = ["first", "ready"] if controls else ["ready"]
    if (set(p.name for p in job.iterdir()) != {"pair.step", *folders}
            or (job / "pair.step").read_bytes() != original or list(scratch.iterdir())):
        raise ValueError("Unexpected leftovers")
    before = snapshot(job)
    for folder in folders:
        cad = job / folder / "pair.step"
        if cad.read_bytes() != original:
            raise ValueError("Published different input")
        verify(server, version, cad)
    if before != snapshot(job):
        raise ValueError("Verification changed files")
    print(version, "six failures, recovery" if controls else "ordinary build", "no leftovers")


def main(server):
    with TemporaryDirectory() as temp:
        for mode in ("normal", "controls"):
            root = Path(temp).resolve() / mode
            root.mkdir()
            controls = mode == "controls"
            parent = build(root / "build", controls)
            for version in ("19", "20"):
                exercise(server, parent, root / version, version, controls)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    main(parser.parse_args().server.resolve(strict=True))
