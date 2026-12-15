"""Replay the two static X1/Y2 CH poses from the Swiss MM-08 contract."""

import re

from swiss_holder_reference import translation
from verify_layout import compare
from verify_swiss_manual_b_mcp import check_matrix, check_number


def pair_arguments(result):
    """Build the check_ch_pair request from a generated assembly receipt."""
    try:
        path, source_sha = result["xmlPath"], result["skeleton"]["xmlSha256"]
        if not isinstance(path, str) or not path:
            raise ValueError("Missing CH pair XML path")

        def body(node, separated, overlap):
            model = f"Images/{node}.ch"
            row, = (row for row in result["generatedCh"] if row["model"] == model)
            return dict(nodeId=node, osdSha256=row["sourceOsdSha256"], chSha256=row["sha256"],
                        separatedToBase=translation(*separated), overlapToBase=translation(*overlap))

        x1 = (-17.75, 10.8886606370768, 0)
        first = body("AxisX1", x1, x1)
        second = body("AxisY2", (7, 0, 0), (10, 0, 0))
        hashes = (source_sha, first["osdSha256"], first["chSha256"],
                  second["osdSha256"], second["chSha256"])
        if any(not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha) for sha in hashes):
            raise ValueError("Invalid CH pair SHA-256 in the assembly receipt")
    except (KeyError, TypeError) as exc:
        raise ValueError("Incomplete CH pair data in the assembly receipt") from exc
    return dict(path=path, sourceSha256=source_sha, firstBody=first, secondBody=second,
                toleranceMm=0.001)


def check_pair(result, pair):
    """Check the complete static pair reply, raising ValueError on a mismatch."""
    args = pair_arguments(result)
    expected = dict(schema="mm.ch-pair/1", frame="Base", units="mm",
                    sourceSha256=args["sourceSha256"], toleranceMm=args["toleranceMm"],
                    firstHullCount=64, secondHullCount=64, matches=True,
                    branchActivityChecked=False, posesChecked=False, shapeMatchChecked=False,
                    camVerified=False, motionChecked=False)

    def checked_matrix(actual, reference, label):
        check_matrix(actual, reference, label)
        return actual

    try:
        for key in ("firstBody", "secondBody"):
            expected[key] = dict(args[key])
            for field in ("separatedToBase", "overlapToBase"):
                expected[key][field] = checked_matrix(pair[key][field], args[key][field], f"{key}.{field}")
        for key, pose, status, projection, first, second, tested in (
            ("separation", "separatedToBase", "separated", 1.0961538461538458, 13, 0, 0),
            ("overlap", "overlapToBase", "overlap", -1.77403846153846, 46, 2, 40),
        ):
            row = pair[key]
            check_number(row["projectionMm"], projection, f"{key}.projectionMm")
            expected[key] = dict(
                angleDeg=None, effectiveDeg=None, status=status, projectionMm=row["projectionMm"],
                firstHull=first, secondHull=second, pairsTested=tested,
                pairsSeparatedByBounds=64 * 64 - tested,
                firstToFrame=checked_matrix(row["firstToFrame"], args["firstBody"][pose], f"{key}.firstToFrame"),
                secondToFrame=checked_matrix(row["secondToFrame"], args["secondBody"][pose], f"{key}.secondToFrame"),
            )
        compare(expected, pair, "CH pair")
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError("Invalid or incomplete CH pair response") from exc
