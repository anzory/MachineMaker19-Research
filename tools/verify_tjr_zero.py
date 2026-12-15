"""MM-10. Static TJR AD-170 zero pose from anzory's Research #1 comment 7729661502.

Row-major matrices, column vectors, mm. No XML, OSD, MachineCore or CAM inputs.
"""

from functools import reduce
import json

from equipment_matrices import _multiply


def shift(x, z):
    return (1, 0, 0, x,
            0, 1, 0, 0,
            0, 0, 1, z,
            0, 0, 0, 1)


AXIS_Y = shift(0, -400)
COMBINED_A = (0, 0, -1, 90,
              0, 1, 0, 0,
              1, 0, 0, 135,
              0, 0, 0, 1)
SEAT = shift(90, 135)
ROTATION_A = (0, 0, -1, 0,
              0, 1, 0, 0,
              1, 0, 0, 0,
              0, 0, 0, 1)
WRAPPER = (0, 0, 1, 0,
           0, 1, 0, 0,
           -1, 0, 0, 0,
           0, 0, 0, 1)


def world(*local):
    # Base, AxisX and Workpiece are identity at zero. Scale=-1 applies to a zero angle.
    return reduce(_multiply, (AXIS_Y, *local, WRAPPER))


def verify():
    combined = world(COMBINED_A)
    split = world(SEAT, ROTATION_A)
    if combined != split or split != shift(90, -265):
        raise ValueError("The two supplied zero-pose chains must give the same Workpiece frame")
    # Only the CAM origin was reported. This third chain is a hypothesis, not a measured frame.
    swapped = world(ROTATION_A, SEAT)
    if swapped[3:12:4] != (-135, 0, -310):
        raise ValueError("Reversing the product did not reproduce the reported CAM origin")
    delta = tuple(a - b for a, b in zip(swapped[3:12:4], combined[3:12:4]))
    probes = []
    for x, z in ((90, 0), (0, 135)):
        translation = shift(x, z)
        probes.append(dict(translationMm=[x, 0, z],
                           tTimesROriginMm=world(translation, ROTATION_A)[3:12:4],
                           rTimesTOriginMm=world(ROTATION_A, translation)[3:12:4]))
    return dict(combinedWorld=combined, splitWorld=split, swappedOriginMm=swapped[3:12:4],
                deltaMm=delta, predictedOrigins=probes)


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
