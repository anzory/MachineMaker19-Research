"""Generate one asymmetric tetrahedron referenced twice by a STEP assembly."""
from math import hypot


POINTS = ((1, 2, 3), (6, 2, 3), (1, 9, 3), (1, 2, 14))
FACES = ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3))


def step_assembly(unit="mm", *, nested=False, reverse_root=False):
    if reverse_root and not nested:
        raise ValueError("Reordering C and D requires the nested fixture")
    prefix = {"mm": ".MILLI.", "cm": ".CENTI.", "m": "$"}[unit]
    records = []

    def add(text):
        key = f"#{len(records)+1}"
        records.append(f"{key}={text};")
        return key

    def vector(v):
        return "(" + ",".join(str(float(x)) for x in v) + ")"

    def point(p):
        return add(f"CARTESIAN_POINT('',{vector(p)})")

    def direction(v):
        return add(f"DIRECTION('',{vector([x / hypot(*v) for x in v])})")

    def axis(p, z=(0, 0, 1), x=(1, 0, 0)):
        return add(f"AXIS2_PLACEMENT_3D('',{p},{direction(z)},{direction(x)})")

    def product(name):
        item = add(f"PRODUCT('{name}','{name}','',({context}))")
        formation = add(f"PRODUCT_DEFINITION_FORMATION('','',{item})")
        definition = add(f"PRODUCT_DEFINITION('design','',{formation},{design})")
        shape = add(f"PRODUCT_DEFINITION_SHAPE('','',{definition})")
        return definition, shape

    app = add("APPLICATION_CONTEXT('automotive design')")
    add(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,{app})")
    context = add(f"PRODUCT_CONTEXT('',{app},'mechanical')")
    design = add(f"PRODUCT_DEFINITION_CONTEXT('part definition',{app},'design')")
    length = add(f"(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT({prefix},.METRE.))")
    rad = add("(NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.))")
    sr = add("(NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT())")
    tolerance = add(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-6),{length},'distance_accuracy_value','')")
    ctx = add(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({tolerance})) "
              f"GLOBAL_UNIT_ASSIGNED_CONTEXT(({length},{rad},{sr})) REPRESENTATION_CONTEXT('','3D'))")
    group, assembly_shape = product("Pair")
    component, part_shape = product("Wedge")
    origin = axis(point((0, 0, 0)))
    a = axis(point((10, 20, 30)))
    b = axis(point((-12, 8, 41)), x=(0, 1, 0))
    assembly = add(f"SHAPE_REPRESENTATION('',({origin},{a},{b}),{ctx})")
    add(f"SHAPE_DEFINITION_REPRESENTATION({assembly_shape},{assembly})")
    vertices = [point(p) for p in POINTS]
    faces = []
    for i, j, k in FACES:
        tri = ",".join(vertices[n] for n in (i, j, k))
        loop = add(f"POLY_LOOP('',({tri}))")
        bound = add(f"FACE_OUTER_BOUND('',{loop},.T.)")
        u, v = [[t-s for s, t in zip(POINTS[i], POINTS[n])] for n in (j, k)]
        normal = [u[n-2]*v[n-1] - u[n-1]*v[n-2] for n in range(3)]
        surface = add(f"PLANE('',{axis(vertices[i], normal, u)})")
        faces.append(add(f"FACE_SURFACE('',({bound}),{surface},.T.)"))
    shell = add(f"CLOSED_SHELL('',({','.join(faces)}))")
    solid = add(f"FACETED_BREP('Wedge',{shell})")
    part = add(f"FACETED_BREP_SHAPE_REPRESENTATION('',({origin},{solid}),{ctx})")
    add(f"SHAPE_DEFINITION_REPRESENTATION({part_shape},{part})")

    def occurrence(label, placement, parent, child, parent_rep, child_rep):
        usage = add(f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('{label}','{label}','',{parent},{child},$)")
        link = add(f"PRODUCT_DEFINITION_SHAPE('','',{usage})")
        transform = add(f"ITEM_DEFINED_TRANSFORMATION('','',{origin},{placement})")
        relation = add(f"(REPRESENTATION_RELATIONSHIP('','',{child_rep},{parent_rep}) "
                       f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION({transform}) SHAPE_REPRESENTATION_RELATIONSHIP())")
        add(f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION({relation},{link})")

    for label, placement in (("A", a), ("B", b)):
        occurrence(label, placement, group, component, assembly, part)
    if nested:
        root, root_shape = product("Twin")
        c = axis(point((100, -50, 25)))
        d = axis(point((-80, 120, 15)), z=(0, -1, 0))
        top = add(f"SHAPE_REPRESENTATION('',({origin},{c},{d}),{ctx})")
        add(f"SHAPE_DEFINITION_REPRESENTATION({root_shape},{top})")
        children = (("C", c), ("D", d))
        for label, placement in (children[::-1] if reverse_root else children):
            occurrence(label, placement, root, group, top, assembly)
    return ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('MM09 synthetic pair'),'2;1');\n"
            "FILE_NAME('pair.step','2026-12-14T00:00:00',('MM09'),('MM09'),'MM09','MM09','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n"
            + "\n".join(records) + "\nENDSEC;\nEND-ISO-10303-21;\n").encode("ascii")
