"""Cross-check a local MachineMakerMcp build against audit_assembly and MachineCore."""
import argparse
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Timer

from audit_osd import decode


def check_logstep(source, result):
    """Regression profile for the two LogSTEP errors in the training assembly."""
    diagnostics = [dict(code="converter_error", line=i) for i in (6, 8)]
    if (result["schema"] != "mm.inspection/1" or result["complete"] is not False
            or result["diagnostics"] != diagnostics or source["diagnostics"] != diagnostics
            or result["units"] != source["units"] or result["nodes"] != source["nodes"]
            or len(result["nodes"]) != 112):
        raise ValueError("Unexpected tree, units, completion flag or LogSTEP diagnostics")
    expected = {m["path"]: m["ch"] for m in source["models"]}
    actual = {m["path"]: m["ch"] for m in result["models"]}
    if (len(source["models"]) != 34 or len(result["models"]) != 34 or len(actual) != 34
            or actual != expected or "error" in actual.values()
            or any(m["status"] != "ok" or not m["mesh"] for m in result["models"])):
        raise ValueError("Expected 34 readable models with preserved CH statuses")


@contextmanager
def stdio_session(server, installation=None, timeout=300):
    env = os.environ.copy()
    if installation is not None:
        env["MM19_HOME"] = str(installation)
    proc = subprocess.Popen(["dotnet", server], text=True, encoding="utf-8",
                            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    timer = Timer(timeout, proc.kill)
    timer.start()
    seq = 0

    def send(method, params, notify=False):
        nonlocal seq
        seq += 1
        msg = dict(jsonrpc="2.0", method=method, params=params)
        if not notify:
            msg["id"] = seq
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
        if notify:
            return
        for line in proc.stdout:
            response = json.loads(line)
            if response.get("id") == seq:
                if "error" in response:
                    raise RuntimeError(response["error"])
                return response["result"]
        raise RuntimeError("Server stopped before responding")

    try:
        send("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                                clientInfo=dict(name="mm-contract-test", version="1")))
        send("notifications/initialized", {}, notify=True)
        yield send
    finally:
        timer.cancel()
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()
    if proc.returncode:
        raise RuntimeError(f"Server exited with code {proc.returncode}")


def verify(server, installation, manifest=None, library=False, endeffector=None):
    base = installation.parent / "Machines/Schemas"
    working = base / "Abstract/Images/LowerEDMHead.osd"
    mira = base / "Milling/5-axis (AB)/Mira2/Images/AxisY.osd"

    def invoke(tool, path):
        result = send("tools/call", dict(name=tool, arguments=dict(path=str(path))))
        return result.get("isError", False), result["content"][0]["text"]

    def success(tool, path):
        error, text = invoke(tool, path)
        if error:
            raise RuntimeError((path, text))
        return json.loads(text)

    def check_model(path, model):
        expected, _, _ = decode(path.read_bytes())
        for key in ("vertices", "normals", "groups", "lines", "snaps"):
            if model[key] != expected[key.capitalize()]:
                raise ValueError((path, key, model[key], expected[key.capitalize()]))

    def verify_logstep(path, label):
        report = success("inspect_assembly", path)
        check_logstep(json.loads(path.read_text(encoding="utf-8-sig")), report)
        for model in report["models"]:
            check_model(path.parent / model["path"], model["mesh"])
        print(label, "112 nodes, 34 ok, complete=false, converter_error lines 6 and 8", flush=True)

    with stdio_session(server, installation) as send:
        example = Path(__file__).resolve().parents[1] / "contracts/example.mm.json"
        result = success("inspect_assembly", example)
        if (result["complete"] or len(result["nodes"]) != 3 or len(result["models"]) != 1
                or result["models"][0]["status"] != "MISSING_AT_EXPORT"):
            raise ValueError("Shared example did not match mm.assembly/1")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "metadata.osd"
            content = mira.read_bytes()
            target.write_bytes(content)
            err, text = invoke("inspect_osd", target)
            if not err or "OSD_NO_PRIMITIVES" not in text:
                raise ValueError("Missing Mira2 diagnostic")
            target.write_bytes(content[:-1])
            err, text = invoke("inspect_osd", target)
            if not err or "OSD_NO_PRIMITIVES" in text:
                raise ValueError("Truncated stream classified as empty")
            check_model(working, success("inspect_osd", working))
            print("Mira2, truncated stream and normal mesh passed", flush=True)

            target.write_bytes(content)
            shutil.copyfile(working, root / "part.osd")
            # MM-07: isolate the empty model from other errors and visit a good mesh after it.
            first = root / "metadata-first.step.JSON"
            refs = ["metadata.osd", "part.osd", "metadata.osd"]
            first.write_text(json.dumps({"Items": [{"Model": name} for name in refs]}), "utf-8")
            run = subprocess.run([sys.executable, "-B", Path(__file__).with_name("audit_assembly.py"),
                                  first, "--exchange"], stdout=subprocess.PIPE, timeout=30, check=True)
            report = success("inspect_assembly", Path(json.loads(run.stdout)["exchange_path"]))
            if (report["complete"] is not False or report["diagnostics"] != []
                    or [node["model"] for node in report["nodes"]] != [None, *refs]
                    or [(m["path"], m["status"]) for m in report["models"]] !=
                    [("metadata.osd", "OSD_NO_PRIMITIVES"), ("part.osd", "ok")]
                    or report["models"][0]["mesh"] is not None):
                raise ValueError("Expected both metadata references and the following mesh")
            check_model(working, report["models"][1]["mesh"])
            print("Metadata-only first model, repeated reference and following mesh passed", flush=True)

            tree = root / "case.step.JSON"
            tree.write_text(json.dumps(dict(Name="Сборка", Items=[
                dict(Name="A", Model="part.osd"), dict(Name="B", Model="part.osd"),
                dict(Name="C", Model="missing.osd"), dict(Name="D", Model="metadata.osd")])),"utf-8")
            (root / "LogSTEP.txt").write_text("ERR: test diagnostic", "utf-8")
            run = subprocess.run([sys.executable, "-B", Path(__file__).with_name("audit_assembly.py"),
                                  tree, "--exchange"], stdout=subprocess.PIPE, timeout=30)
            if run.returncode != 2:
                raise ValueError("Expected incomplete assembly")
            path = Path(json.loads(run.stdout)["exchange_path"])
            report = success("inspect_assembly", path)
            if (report["complete"] or len(report["nodes"]) != 5 or
                    [m["status"] for m in report["models"]] != ["ok","MISSING_AT_EXPORT","OSD_NO_PRIMITIVES"] or
                    {d["code"] for d in report["diagnostics"]} != {"converter_error","missing_osd"}):
                raise ValueError(report)
            check_model(working, report["models"][0]["mesh"])
            (root / "part.osd").write_bytes(content)
            if success("inspect_assembly", path)["models"][0]["status"] != "OSD_DIGEST_MISMATCH":
                raise ValueError("Changed model accepted")
            print("Repeated references, missing model, logs, digest and empty model passed", flush=True)

            # Match the reported counts, not the shape or hierarchy of endeffector.step.
            names = [f"copy{i}.osd" for i in range(34)]
            for name in names:
                shutil.copyfile(working, root / name)
            groups = [dict(Name=f"Group {i}", Items=[
                dict(Name=f"Part {j}", Model=names[j % len(names)])
                for j in range(i * 36, (i + 1) * 36)]) for i in range(3)]
            tree = root / "synthetic.step.JSON"
            tree.write_text(json.dumps(dict(Name="Synthetic", Items=groups)), "utf-8")
            (root / "LogSTEP.txt").write_text("\n" * 5 + "ERR: schema\ninfo\nERR: unicode\n", "utf-8")
            run = subprocess.run([sys.executable, "-B", Path(__file__).with_name("audit_assembly.py"),
                                  tree, "--exchange"], stdout=subprocess.PIPE, timeout=30)
            if run.returncode != 2:
                raise ValueError("Expected LogSTEP diagnostics")
            verify_logstep(Path(json.loads(run.stdout)["exchange_path"]), "Synthetic")

        if endeffector:
            verify_logstep(endeffector, "Endeffector")
        if manifest:
            report = success("inspect_assembly", manifest)
            if not report["complete"] or any(m["status"] != "ok" for m in report["models"]):
                raise ValueError(report["diagnostics"])
            for model in report["models"]:
                check_model(manifest.parent / model["path"], model["mesh"])
            print("Export verified", len(report["nodes"]), len(report["models"]), flush=True)
        if library:
            counts = Counter()
            for osd in base.rglob("*.osd"):
                err, text = invoke("inspect_osd", osd)
                if err:
                    if osd != mira or "OSD_NO_PRIMITIVES" not in text:
                        raise ValueError((osd, text))
                    counts["metadata"] += 1
                else:
                    check_model(osd, json.loads(text))
                    counts["mesh"] += 1
            print(dict(counts), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--manifest", type=Path)
    mode.add_argument("--endeffector-manifest", type=Path,
                      help="check the training export with two known LogSTEP errors")
    parser.add_argument("--library", action="store_true")
    args = parser.parse_args()
    verify(args.server.resolve(strict=True), args.installation.resolve(strict=True),
           args.manifest.resolve(strict=True) if args.manifest else None, args.library,
           args.endeffector_manifest.resolve(strict=True) if args.endeffector_manifest else None)
