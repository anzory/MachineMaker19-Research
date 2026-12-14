"""Verify supervised STEP import and layout pins for both Twin STEP orders."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from verify_fixed_transfer import snapshot
from verify_layout import stdio_session
from verify_step_csharp_twin import compare, verify
from verify_step_import import exercise, verify_response
from verify_step_nested import step_assembly
from verify_step_supervisor import build


def invoke(parent, root, version, source, digest=None):
    job = root / "Задание Twin"
    scratch = root / "temporary"
    job.mkdir(parents=True)
    cad = job / "pair.step"
    cad.write_bytes(source)
    env = dict(os.environ, TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
    command = ["dotnet", parent, version]
    if digest is not None:
        scratch.mkdir()
        command = ["dotnet", parent, "--import", version, digest]
    result = subprocess.run(command, cwd=job, env=env, capture_output=True, timeout=180)
    if cad.read_bytes() != source:
        raise ValueError(f"{root.name}: supervisor changed the STEP input")
    if digest is None:
        if (result.returncode != 1 or result.stdout or b"STEP_FIXTURE_REQUIRED" not in result.stderr
                or set(root.iterdir()) != {job} or set(job.iterdir()) != {cad}):
            raise ValueError((root.name, result.returncode, result.stdout[-200:], result.stderr[-400:]))
        print(version, root.name, "STEP_FIXTURE_REQUIRED")
        return

    if result.returncode:
        raise ValueError((root.name, result.returncode, result.stdout[-200:], result.stderr[-400:]))
    ready = job / "ready"
    if (set(root.iterdir()) != {job, scratch} or set(job.iterdir()) != {cad, ready}
            or any(scratch.iterdir())):
        raise ValueError(f"{root.name}: unexpected STEP import leftovers")
    imported = ready / "pair.step"
    if imported.read_bytes() != source:
        raise ValueError(f"{root.name}: supervisor published a different STEP input")
    summary = verify_response(result.stdout, imported, version, twin=True)
    if not Path(summary["manifestPath"]).is_absolute():
        raise ValueError(f"{root.name}: STEP import returned a relative manifest path")
    return imported, summary


def main(server):
    orders = ("CD", "DC")
    sources = {order: step_assembly(nested=True, reverse_root=order == "DC") for order in orders}
    digests = {order: sha256(source).hexdigest() for order, source in sources.items()}
    if len(set(digests.values())) != len(orders):
        raise ValueError("Expected distinct Twin STEP inputs")

    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        parent = build(root / "build", False)
        for order, other in (orders, orders[::-1]):
            source = sources[order]
            exercise(server, parent, "19", f"Twin {order} with {other} STEP digest",
                     source, digests[other], b"STEP_DIGEST_MISMATCH")
            changed = source[:-1] + bytes([source[-1] ^ 1])
            exercise(server, parent, "19", f"Twin {order} changed STEP",
                     changed, sha256(changed).hexdigest(), b"STEP_FIXTURE_REQUIRED")

        for version in ("19", "20"):
            jobs = {}
            for order in orders:
                invoke(parent, root / f"{version}-{order}-legacy", version, sources[order])
                jobs[order] = invoke(parent, root / f"{version}-{order}", version, sources[order], digests[order])

            folders = [root / f"{version}-{order}" for order in orders]
            before = [snapshot(folder) for folder in folders]
            installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
            cases = {}
            with stdio_session(server, installation, timeout=60) as send:
                for order, (cad, summary) in jobs.items():
                    pin = summary["manifestSha256"]
                    case, args = verify(send, version, order, cad, manifest_pin=pin)
                    if args["path"] != summary["manifestPath"] or args["layout"]["manifestSha256"] != pin:
                        raise ValueError(f"{version} {order}: layout did not use the CLI manifest path and pin")
                    cases[order] = case, args
                # Each order must have the same tree paths, a different manifest hash, and a rejected stale layout.
                compare(send, cases["CD"], cases["DC"])
                compare(send, cases["DC"], cases["CD"])
            if before != [snapshot(folder) for folder in folders]:
                raise ValueError(f"{version}: MCP verification changed STEP import files")
            print(version, "Twin STEP import verified in both orders, both stale layouts rejected")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    main(parser.parse_args().server.resolve(strict=True))
