"""Audit a ConvertToExplorer assembly tree and optionally export CAD or build CH."""
import argparse
import json
import ntpath
from pathlib import Path, PureWindowsPath
import shutil
import tempfile

from probe_native import default_machine_maker, export_cad, generate_ch


def model_path(folder, value):
    if not isinstance(value, str) or not value:
        raise ValueError("Expected a relative OSD path")
    path = PureWindowsPath(value)
    if path.anchor or ".." in path.parts or path.suffix.lower() != ".osd":
        raise ValueError("Expected a relative OSD path inside the export folder")
    if hasattr(ntpath, "isreserved"):
        reserved = ntpath.isreserved(value)
    else:  # Python 3.12 and earlier
        reserved = any(part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                       or any(ord(char) < 32 or char in '<>:"|?*' for char in part) for part in path.parts)
    if reserved:
        raise ValueError("Invalid Windows path component")
    resolved = folder.joinpath(*path.parts).resolve()
    if not resolved.is_relative_to(folder) or resolved.suffix.lower() != ".osd":
        raise ValueError("Expected an OSD file inside the export folder")
    return resolved


def audit_tree(tree_path, report):
    tree = json.loads(tree_path.read_text(encoding="utf-8-sig"))
    if not isinstance(tree, dict):
        raise ValueError("Expected an assembly object at the root")

    nodes, errors = report["nodes"], report["errors"]
    models = {}
    pending = [(tree, "", None, None)]
    while pending:
        node, path, parent, index = pending.pop()
        if not isinstance(node, dict):
            errors.append(dict(code="invalid_node", path=path))
            continue
        model = node.get("Model")
        entry = dict(path=path, parent=parent, child_index=index, Name=node.get("Name"), Model=model)
        metadata = {key: value for key, value in node.items() if key not in ("Name", "Model", "Items")}
        if metadata:
            entry["metadata"] = metadata
        nodes.append(entry)
        if model is not None and model != "":
            try:
                target = model_path(tree_path.parent, model)
                models.setdefault(target, model)
                entry["model_status"] = "present" if target.is_file() else "missing"
            except (OSError, ValueError, RuntimeError) as exc:
                entry["model_status"] = "invalid"
                errors.append(dict(code="invalid_model_path", path=path, Model=model, message=str(exc)))
            if entry["model_status"] == "missing":
                errors.append(dict(code="missing_osd", path=path, Model=model))

        children = node.get("Items")
        if children is None or children == "":
            continue
        if not isinstance(children, list):
            errors.append(dict(code="invalid_items", path=path))
            continue
        pending.extend((children[i], f"{path}/Items/{i}", path, i)
                       for i in reversed(range(len(children))) if children[i] != "")

    statuses = [node.get("model_status") for node in nodes]
    if not any(statuses):
        errors.append(dict(code="no_models"))
    report["counts"] = dict(nodes=len(nodes), model_references=sum(status is not None for status in statuses),
                            distinct_osd=len(models), present_osd=sum(path.is_file() for path in models),
                            missing_references=statuses.count("missing"),
                            invalid_references=statuses.count("invalid"))
    return models


def audit_logs(cad, folder, report):
    names = {name.casefold() for name in (
        "(LogSTEP).txt", "LogSTEP.txt", f"{cad.name}(LogSTEP).txt", f"{cad.stem}(LogSTEP).txt",
        f"{cad.name} (LogSTEP).txt", f"{cad.stem} (LogSTEP).txt",
    )}
    for location in dict.fromkeys((cad.parent, folder)):
        if not location.is_dir():
            continue
        for path in sorted(location.iterdir()):
            if path.name.casefold() not in names or not path.is_file():
                continue
            try:
                data = path.read_bytes()
            except OSError as exc:
                report["errors"].append(dict(code="log_read_failed", path=str(path), message=str(exc)))
                continue
            try:
                message = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                message = data.decode("cp1251", errors="replace")
            lines = [dict(line=index, message=line) for index, line in enumerate(message.splitlines(), 1)
                     if line.startswith("ERR:")]
            report["logs"].append(dict(path=str(path), errors=lines))
            report["errors"].extend(dict(code="converter_error", path=str(path), **line) for line in lines)


def audit_ch(root, folder, models, work, selection, report):
    targets = dict(models) if selection is None else {}
    for value in selection or []:
        try:
            path = model_path(folder, value)
            if path not in models:
                raise ValueError("Model is absent from the assembly tree")
            targets.setdefault(path, models[path])
        except (OSError, ValueError, RuntimeError) as exc:
            ch_error(report, value, exc)

    for index, (path, model) in enumerate(targets.items()):
        try:
            part = work / f"{index:04d}"
            part.mkdir()
            copy = Path(shutil.copy2(path, part / path.name))
            hull = generate_ch(root, copy).resolve(strict=True)
            if (not hull.is_relative_to(part) or hull.suffix.lower() != ".ch"
                    or not hull.is_file() or hull.stat().st_size == 0):
                raise ValueError("CHMaker returned no non-empty CH file in the scratch folder")
        except (OSError, ValueError, RuntimeError, AttributeError) as exc:
            ch_error(report, model, exc)
        else:
            report["ch"].append(dict(Model=model, status="ok", path=str(hull)))


def ch_error(report, model, exc):
    report["ch"].append(dict(Model=model, status="error", message=str(exc)))
    report["errors"].append(dict(code="ch_failed", Model=model, message=str(exc)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="existing tree JSON, or CAD with --export")
    parser.add_argument("--export", action="store_true", help="export a private copy of the CAD input")
    parser.add_argument("--exchange", action="store_true", help="write a new <tree>.mm.json next to the tree")
    parser.add_argument("--machine-maker", type=Path, help="MachineMaker installation for native operations")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ch", metavar="MODEL", action="append", help="build CH for a relative Model path")
    group.add_argument("--ch-all", action="store_true", help="build CH for all distinct OSD references")
    args = parser.parse_args(argv)
    report = dict(source=str(args.source), tree_path=None, work_dir=None, nodes=[], counts={},
                  logs=[], ch=[], errors=[])

    try:
        root = None
        if args.export or args.ch_all or args.ch:
            root = (args.machine_maker or default_machine_maker()).resolve()
        source = args.source.resolve(strict=True)
        report["source"] = str(source)
        tree = source
        # probe_native writes the CAD and its log next to the export directory.
        folder = source.parent
        cad = (folder.parent if folder.name.casefold() == "export" else folder) / source.stem
        if args.export:
            work = Path(tempfile.mkdtemp(prefix="mm-assembly-")).resolve()
            report["work_dir"] = str(work)
            cad = Path(shutil.copy2(source, work / source.name))
            out = work / "export"
            out.mkdir()
            tree = out / (cad.name + ".JSON")
            try:
                export_cad(root, cad, out)
            except (OSError, RuntimeError, AttributeError) as exc:
                report["errors"].append(dict(code="export_failed", message=str(exc)))
        report["tree_path"] = str(tree)
        audit_logs(cad, tree.parent, report)
        models = audit_tree(tree, report)
        if args.ch_all or args.ch:
            work = Path(tempfile.mkdtemp(prefix="mm-ch-")).resolve()
            report["ch_work_dir"] = str(work)
            audit_ch(root, tree.parent, models, work, args.ch, report)
        if args.exchange:
            from assembly_exchange import write_exchange
            report["exchange_path"] = write_exchange(tree, report, models, model_path)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        report["errors"].append(dict(code="fatal", message=str(exc)))
        status = 1
    else:
        status = 2 if report["errors"] else 0
    print(json.dumps(report, indent=2))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
