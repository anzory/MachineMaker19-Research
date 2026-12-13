"""Portable mm.assembly/1 manifest. Only the local audit keeps absolute paths and log text."""
from hashlib import file_digest
import json


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def manifest(tree, report, models, model_path):
    if len(report["nodes"]) > 4096 or len(models) > 512:
        raise ValueError("mm.assembly/1 supports up to 4096 nodes and 512 models")
    folder = tree.parent
    ch = {}
    for item in report["ch"]:
        try:
            target = model_path(folder, item["Model"])
        except (OSError, ValueError, RuntimeError):
            continue
        ch[target] = item["status"]

    assets = {}
    for target in models:
        key = target.relative_to(folder).as_posix()
        present = target.is_file()
        assets[target] = dict(path=key, sha256=digest(target) if present else None,
                              ch=ch.get(target, "not_requested"))

    nodes = []
    for node in report["nodes"]:
        link = None
        if node.get("model_status") in ("present", "missing"):
            link = assets[model_path(folder, node["Model"])]["path"]
        name = node["Name"]
        if name is not None and not isinstance(name, str):
            raise ValueError("Expected text or null for Name")
        nodes.append(dict(id=node["path"], parent=node["parent"], name=name, model=link))
    diagnostics = [dict(code=error["code"], line=error.get("line")) for error in report["errors"]]
    return dict(schema="mm.assembly/1", units="unknown", nodes=nodes,
                models=list(assets.values()), diagnostics=diagnostics)


def write_exchange(tree, report, models, model_path):
    data = manifest(tree, report, models, model_path)
    output = tree.with_name(tree.name + ".mm.json")
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    if len(content) > 4 * 1024 * 1024:
        raise ValueError("mm.assembly/1 exceeds 4 MiB")
    with output.open("xb") as stream:
        stream.write(content)
    return str(output)
