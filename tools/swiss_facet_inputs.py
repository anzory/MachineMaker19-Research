"""Prepare independently verified Swiss facet images and X1 placements."""

from copy import deepcopy
import os
from pathlib import Path

from swiss_pair_images import CASES
from verify_step_facet_package_mcp import MANIFEST, call, digest, expected_package
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_swiss_facet_images_mcp import TOOL as CREATE, verify_report
from verify_swiss_facet_mcp import FRAME, TOOL as PREVIEW, fixtures, verify_preview
from verify_swiss_manual_b_mcp import CENTER, setup


SOURCE = "006edad1a086443c8f3d8beaaafaa94179ff38bb3ccbf4635ecda5735ff142b5"
MANIFEST_SHA = "1daf384eaff8f59d50c911321c071ebcc410c8ac11bd1f9636f8665e00edb4aa"
PINS = {
    "AxisX1": "eb593b8ec54461a57a36383bbbc904cb568c3b16add7fa1ada1726dea375a5cf",
    "AxisB": "7fe5ea45b786725936e80e4488c3144d33eea91638712c7b94ceb11b711572ae",
}


# Center in X1, thickness, angles and AxisB digests before and after MachineCore.
DIMENSIONS = (
    ((-4.5, 6.25, -8.75), 23.75, (45.25, 12.5),
     "da7b49ec3b1e02eb0cf5c63fcd9663c10d53eac9177621f36c5bc737d36f8a08",
     "f70c0feb954c1d9905b90527e9a1cb80dcfaae54a3fedaa6eefa2f8a10d2b765"),
    ((0, 0, 0), 10, (0, 90),
     "9b3a5eb84a1cb837df16b7f6347c5e057011964b31e7157cd762aa2e76e17d99",
     "49242be48f0882c4290d3efd85d7e1b84e77edf6e6fd2f0fe612e6967d73c826"),
    ((-0.1, 0.2, 0.3), 0.1, (30, 0),
     "55ddd9186f666cfcb3f47c5bfc61d94f1fd56a22f11a0a809f6b1e236872a050",
     "3b795a929333c4a490a10311f67dbf82e317a57ceb981a04f94fe6146120bfdc"),
    ((8.5, -17.25, 32.75), 10, (90, 0),
     "b9cfacb6a7f03413cf88598c6ae00f36e1c489891c87f5b99af215ac10fe2ff1",
     "ff52080f9af1f310b7d3b60997e728ad88e389485ed419d58be38309006099ed"),
)


DEFAULT_BRANCHES = ("fixed", "rotating", "rotating")
# In DFS order [68], [73], [186]. Each entry pins both files before and after
# MachineCore for the first dimension profile, independent of binding row order.
SPLITS = {
    ("fixed", "rotating", "rotating"): (
        dict(AxisX1="eb593b8ec54461a57a36383bbbc904cb568c3b16add7fa1ada1726dea375a5cf",
             AxisB="da7b49ec3b1e02eb0cf5c63fcd9663c10d53eac9177621f36c5bc737d36f8a08"),
        dict(AxisX1="4d9e6fcd445441e2164bd8aa1ece428f195ca894b6a9482e569225ff91c6fb99",
             AxisB="f70c0feb954c1d9905b90527e9a1cb80dcfaae54a3fedaa6eefa2f8a10d2b765"),
    ),
    ("rotating", "fixed", "rotating"): (
        dict(AxisX1="5161070adbedab99d6321d291badeac305f71c9a890ca344859d1837eeeed390",
             AxisB="603da39015ec609ae35c877ff7ad3cf5280b6746905b750be4f09bc30543981d"),
        dict(AxisX1="14f8e4e5d21c1d530de5cbb032bebac29943d373af20ddda69af07a0f5ff8915",
             AxisB="4f2f2f1ee0fb0417baaeac2bf6a94b2f44993222440e157206f344f21032a888"),
    ),
    ("fixed", "fixed", "rotating"): (
        dict(AxisX1="df2df4517b0d91f33d02f8bf445df0345c1dceba2d40dd699752ae93e6e67721",
             AxisB="bd535c42847572cbe7786e69cfd0172bc2d9c56a4e617926e9880806afb13a1d"),
        dict(AxisX1="aa4f809874d1ca821778b871cdd70f43347ffcd947cd6db9183e38ed5d6d17a9",
             AxisB="9e2932a90fd35a21cc3c3c16d40e22711c77c29df7debffcd49fc6bc392e8858"),
    ),
    ("rotating", "rotating", "fixed"): (
        dict(AxisX1="1c9f5e284e1d310847d88cdde34502a3aeac96679a644e0bb3c4783c30c1f2bb",
             AxisB="7c4aaf78ffed088c2a9e8348429cb4b34ad4c66e93b94f37b2f03f977c47e15f"),
        dict(AxisX1="4d99e32d203f96886696d61ac9a0aa6866ca8a2171e6c1f14f8e080f33cf661e",
             AxisB="6171233ba522e7f3d5dea4625e9061470ea6d2080e21ad0921aaae7a6b214967"),
    ),
    ("fixed", "rotating", "fixed"): (
        dict(AxisX1="948307fd19083d7ae0965d728c1f36e371f8cd5a011c1b90a4046f15fca9bcac",
             AxisB="b0a34393f09df68156786f59025d1064c73dcd45a88aa22ac6d8b7afd9e5359f"),
        dict(AxisX1="1c3e6fc61bba681db133369893f40ae295af489546c83c376493766a169aeb47",
             AxisB="4c0e0b0b97c8e186e10cf45e5378339aad58f6edfbc94e51f5eba9470f46cc1e"),
    ),
    ("rotating", "fixed", "fixed"): (
        dict(AxisX1="879efcd0ac856a9422caf3e9a85bc626c027e52385c33745a821776e4c4fb248",
             AxisB="4f7ca89dcf593dc34a1c237979a8f7848893e653c1a4bc9ca90487b18474ca6c"),
        dict(AxisX1="70f65307d20dede00dc0883321cbe58056085b055e9b710c76eb9d69c82d39ac",
             AxisB="f90566dff7b12b2768bfad25b8542083f3f3458d416af84ed32f2d9bbfd01562"),
    ),
}


# Neutral poses in X1 at the first dimension profile. Hashes refer to actual files.
POSES = (
    ("identity", dict(FRAME, matrixRowMajor=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
     ("fixed", "rotating", "rotating"),
     dict(AxisX1="d61519795b18d60d9bc55183513511e0a4859a295195e83be5d37a2c7e8b8c6e",
          AxisB="aa9f577893a695eb60ac64bfecf2e70b3ebd0c2d2751932c20fea4c6f0168f94"),
     dict(AxisX1="d61519795b18d60d9bc55183513511e0a4859a295195e83be5d37a2c7e8b8c6e",
          AxisB="96e067a572f06ba1a2b2aac38b8a9a82a3cfabb6e21db4e61721b5f5bbefbfc9")),
    ("shifted-z90", dict(FRAME, matrixRowMajor=[0, -1, 0, 9.5, 1, 0, 0, -17.25, 0, 0, 1, 32.75, 0, 0, 0, 1]),
     ("rotating", "fixed", "rotating"),
     dict(AxisX1="0e2a123ab6ffb8f1fea187ff90b6f638872a6e08bad41b6dcb9a4cb7e5bcbd72",
          AxisB="78ed034aaff4991a30ea8aa99cccdd0da742a1e27bef35980bd7c2f744370b51"),
     dict(AxisX1="03226c495f380142f053b1abaed4c3586f3afd51c4876043de945ee535c87615",
          AxisB="a5328ad8b3fb2089e3b0b2b4a9c8196798f14a188c9b0ac10113259ffb05e57a")),
    ("tilted-x", dict(FRAME, matrixRowMajor=[1, 0, 0, 12.25, 0, 0.8, -0.6, -7.5, 0, 0.6, 0.8, 18, 0, 0, 0, 1]),
     ("fixed", "fixed", "rotating"),
     dict(AxisX1="b45423f0a34587a75788d63288f28f0f4d298f921d142364877e68375ead797c",
          AxisB="42a99358528d780f2fc1d908f9cb58910a5dc15f6924469980782a0a90717233"),
     dict(AxisX1="f6e20c11995d4268253af41b00f3eb6e6dfbd140dd546e9ded33829d4cc89b0a",
          AxisB="e208b7b0e4019984133453016811777cb2fca012237ad60f5de15d81b1115edd")),
    ("permuted", dict(FRAME, matrixRowMajor=[0, 0, 1, -1.25, 1, 0, 0, 9, 0, 1, 0, 11.5, 0, 0, 0, 1]),
     ("rotating", "rotating", "fixed"),
     dict(AxisX1="ab9d3b8bb163a53884340e428b7e0544aee15d5f8f9eb81965001f7c0253c575",
          AxisB="47ae07c9ab63893877ba26eb65c1be8412520aca949ab0c5b5852330dd2aa518"),
     dict(AxisX1="ab9d3b8bb163a53884340e428b7e0544aee15d5f8f9eb81965001f7c0253c575",
          AxisB="65eed6a7fcd3a7ef8c9a3968218304a8d32a029d854b458f660b475a18dfcabd")),
    ("half-turn", dict(FRAME, matrixRowMajor=[-1, 0, 0, -4.5, 0, 1, 0, 6.25, 0, 0, -1, -8.75, 0, 0, 0, 1]),
     ("fixed", "rotating", "fixed"),
     dict(AxisX1="6d2b16e450c8eb547cf93a03d428b9b087062c2771c604149a62c5fb0bdcb8af",
          AxisB="5e31c0a4a085c54c693c0ed7e3d0f81c816886828fed637a82e5eb36d138c873"),
     dict(AxisX1="6d2b16e450c8eb547cf93a03d428b9b087062c2771c604149a62c5fb0bdcb8af",
          AxisB="d3ea1de1a08f314026d98b7cec3760fe4dbfc06b621802ad291b0a85b46ad8ad")),
    ("compound", dict(FRAME, matrixRowMajor=[0.6, -0.64, 0.48, -17.5, 0.8, 0.48, -0.36, 30.125, 0, 0.6, 0.8, 3.75, 0, 0, 0, 1]),
     ("rotating", "fixed", "fixed"),
     dict(AxisX1="4bad879de72526915fd2a10b9a1884931974a4b1d5d8efd00313feec614ddced",
          AxisB="db47a92d1456cb69384fba3689b41bffea61d627b148bbdc2f135edc8fb0a702"),
     dict(AxisX1="d9f85d6cb1fde79f477a7e1bb1c2d5084d7ec8fd4449acb761ab5b4fcd6d0ba8",
          AxisB="e0b9f876c204df803545dab708693d1b7a0ac9c47182ebcc2fdadc3f893343fe")),
)


def prepare(server: Path, version: str, root: Path, cases=CASES, *, center=CENTER, thickness=10,
            pins=PINS, branches=DEFAULT_BRANCHES, frame=FRAME):
    """Stage two verified OSDs and return their bytes, occurrences, and placements by angle."""
    if version not in VERSIONS:
        raise ValueError(f"Unsupported fixture version: {version!r}")
    if not root.is_dir() or root.resolve(strict=True) != root.absolute() or any(root.iterdir()):
        raise ValueError(f"Expected an empty private temporary directory: {root}")
    root = root.resolve(strict=True)
    server = server.resolve(strict=True)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"

    fixture, = [entry for entry in fixtures("mm", 1) if entry[0] == "pair-distinct"]
    _, raw, definition, occurrence_ids, parts = fixture
    if digest(raw) != SOURCE:
        raise ValueError("pair-distinct STEP SHA-256 differs from the published value")
    files, nodes, images = expected_package(SOURCE, definition, occurrence_ids, parts)
    if digest(files[MANIFEST]) != MANIFEST_SHA:
        raise ValueError("pair-distinct manifest SHA-256 differs from the published value")
    leaves = [node for node in nodes if node["model"] is not None]
    if [node["path"] for node in leaves] != [[68], [73], [186]]:
        raise ValueError("Unexpected pair-distinct occurrence paths or order")
    if branches not in SPLITS or set(pins) != set(PINS):
        raise ValueError("Expected a complete mixed assignment and two image pins")
    bindings = [dict(nodeId=node["nodeId"], branch=branch) for node, branch in
                zip(leaves, branches, strict=True)]

    work, scratch = root / "STEP inputs", root / "server temp"
    work.mkdir()
    scratch.mkdir()
    source = work / "pair-distinct.step"
    source.write_bytes(raw)
    request = dict(path=str(source), sourceSha256=SOURCE, manifestSha256=MANIFEST_SHA,
                   setup=setup(0, 0, thickness, center), assemblyToX1=frame, bindings=bindings)
    inputs, previews = {}, {}
    with stdio_session(server, installation, work, scratch) as send:
        report = call(send, CREATE, request)
        directory, expected = verify_report(report, request, (files, nodes, images), scratch, CREATE)
        for parent, pin in pins.items():
            filename = f"{parent}.osd"
            actual = (directory / filename).read_bytes()
            if actual != expected[filename] or digest(actual) != pin:
                raise ValueError(f"{filename} differs from the byte oracle or published SHA-256")
            inputs[parent] = actual

        for initial, design in cases:
            pose_request = dict(request, setup=setup(initial, design, thickness, center))
            preview = call(send, PREVIEW, pose_request)
            verify_preview(deepcopy(preview), pose_request, nodes, images, files,
                           f"{PREVIEW} at {initial}/{design}")
            previews[initial, design] = preview["placements"]

    if any(scratch.iterdir()):
        raise ValueError("Temporary MCP artifacts survived EOF")
    if source.read_bytes() != raw:
        raise ValueError("MCP changed the pair-distinct STEP source")
    inputs_dir = root / "inputs"
    inputs_dir.mkdir()
    for parent, data in inputs.items():
        with (inputs_dir / f"{parent}.osd").open("xb") as file:
            file.write(data)
    return inputs, report["occurrences"], previews
