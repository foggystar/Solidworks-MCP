"""Named native sketch geometry, relations and feature names. COM imports stay lazy."""
from collections import Counter
from math import dist
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .sw_cancellation import checkpoint
from .sw_poses import Name, Strict


TreeName = Annotated[str, Field(min_length=1, max_length=120, pattern=r'^[^@\\/:*?"<>|$\x00-\x1f]+$')]
Alias = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")]
Point = tuple[float, float]


class Line(Strict):
    kind: Literal["line"]
    id: Alias
    start_mm: Point
    end_mm: Point
    construction: bool = False

    @model_validator(mode="after")
    def nonzero(self):
        if dist(self.start_mm, self.end_mm) < 1e-5:
            raise ValueError("Zero length sketch line")
        return self


class Circle(Strict):
    kind: Literal["circle"]
    id: Alias
    center_mm: Point
    radius_mm: float = Field(gt=0, le=2500)
    construction: bool = False


# swConstraintType_e. Both equal length and equal radius use SAMELENGTH.
CODES = {"horizontal": 4, "vertical": 5, "tangent": 6, "parallel": 7, "perpendicular": 8,
         "coincident": 9, "concentric": 10, "symmetric": 11, "midpoint": 12, "equal": 14,
         "collinear": 27}


class Relation(Strict):
    kind: Literal["horizontal", "vertical", "tangent", "parallel", "perpendicular",
                  "coincident", "concentric", "symmetric", "midpoint", "equal", "collinear"]
    entities: list[Name] = Field(min_length=1, max_length=3, description=(
        "Segment IDs or native names. Use .start/.end on lines and .center on circles. "
        "For symmetric supply the two objects first and a construction line last."))

    @model_validator(mode="after")
    def cardinality(self):
        size = {"horizontal": 1, "vertical": 1, "symmetric": 3}.get(self.kind, 2)
        if len(self.entities) != size or len(set(self.entities)) != size:
            raise ValueError(f"{self.kind} requires {size} distinct entities")
        return self


Relations = Annotated[list[Relation], Field(max_length=128)]


def split_ref(ref):
    base, _, attr = ref.rpartition(".")
    return (base, attr) if attr in {"start", "end", "center"} and base else (ref, "")


def validate_relations(entities, relations):
    """Check the full batch before touching the sketch. Values are (kind, construction)."""
    seen = set()
    for spec in relations:
        kinds = []
        for ref in spec.entities:
            segment, attr = split_ref(ref)
            if segment not in entities:
                raise ValueError(f"Unknown sketch entity: {segment}")
            kind, construction = entities[segment]
            if attr and kind != ("circle" if attr == "center" else "line"):
                raise ValueError(f"Invalid point reference: {ref}")
            kinds.append("point" if attr else kind)
        key = (spec.kind, tuple(sorted(spec.entities[:2])), *spec.entities[2:])
        if key in seen:
            raise ValueError("Duplicate sketch relation")
        seen.add(key)
        if spec.kind == "symmetric":
            ok = kinds[0] == kinds[1] and kinds[2] == "line" and construction
        elif spec.kind == "equal":
            ok = kinds[0] == kinds[1] and kinds[0] in ("line", "circle")
        elif spec.kind == "tangent":
            ok = "circle" in kinds and "point" not in kinds
        elif spec.kind == "concentric":
            ok = kinds == ["circle", "circle"]
        elif spec.kind == "coincident":
            ok = "point" in kinds
        elif spec.kind == "midpoint":
            ok = sorted(kinds) == ["line", "point"]
        else:
            ok = set(kinds) == {"line"}
        if not ok:
            raise ValueError(f"Incompatible entities for {spec.kind}: {spec.entities}")


class Profile(Strict):
    entities: list[Annotated[Line | Circle, Field(discriminator="kind")]] = Field(min_length=1, max_length=256)
    relations: Relations = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_profile(self):
        types = {s.id: (s.kind, s.construction) for s in self.entities}
        if len(types) != len(self.entities) or all(s.construction for s in self.entities):
            raise ValueError("Use unique entity IDs and at least one non-construction entity")
        validate_relations(types, self.relations)
        return self


class RelationStep(Strict):
    op: Literal["sketch_relations"]
    sketch_name: Name = Field(description="Exact existing 2D sketch name. Get native segment names from sw_sketch_inspect.")
    relations: Relations = Field(min_length=1)


def reserve_names(model, step, reserved):
    from .sw_connect import get_com_member as read

    for field in ("feature_name", "sketch_name") if getattr(step, "op", "sketch_and_extrude") == "sketch_and_extrude" else ("pattern_name",):
        name = getattr(step, field, None)
        if name is None:
            continue
        if name.casefold() in reserved or read(model, "FeatureByName", name) is not None:
            raise ValueError(f"Feature or sketch name already used: {name}")
        reserved.add(name.casefold())


def rename(feature, name):
    from .sw_connect import get_com_member as read

    if name is not None:
        feature.Name = name
    actual = read(feature, "Name")
    if name is not None and actual != name:
        raise RuntimeError(f"SolidWorks rejected name {name!r}, read back {actual!r}")
    return actual


def name_sketch(model, ref, name):
    from .sw_connect import get_com_member as read
    from .sw_part import clear_sketch_selection_cache

    if name is None:
        return str(ref)
    if getattr(ref, "sketch", None) is None or read(ref.sketch, "Name") != str(ref):
        raise RuntimeError("Cannot establish the identity of the created sketch")
    feature = read(model, "FeatureByName", str(ref))
    if feature is None or read(feature, "GetTypeName2") != "ProfileFeature":
        raise RuntimeError("Cannot resolve the created 2D sketch")
    clear_sketch_selection_cache(model)
    return rename(feature, name)


def _counts(sketch):
    from .sw_connect import get_com_member as read

    relations = read(read(sketch, "RelationManager"), "GetRelations", 0) or ()
    return Counter(read(rel, "GetRelationType") for rel in relations)


def _identity(obj):
    from .sw_connect import get_com_member as read

    # A line and circle can have identical GetID pairs in the same sketch.
    return read(obj, "GetType", default=-1), tuple(read(obj, "GetID"))


def _signatures(manager, codes):
    from .sw_connect import get_com_member as read

    signatures = set()
    for relation in read(manager, "GetRelations", 0) or ():
        checkpoint()
        code = read(relation, "GetRelationType")
        if code not in codes:
            continue
        actual = read(relation, "GetEntities") or ()
        if actual and all(obj is not None for obj in actual):
            signatures.add((code, tuple(sorted(_identity(obj) for obj in actual))))
    return signatures


def _apply(sketch, objects, relations):
    from .sw_connect import VARIANT, pythoncom, get_com_member as read

    manager = read(sketch, "RelationManager")
    if hasattr(manager, "_FlagAsMethod"):
        manager._FlagAsMethod("AddRelation")
    counts = _counts(sketch)
    codes = {CODES[spec.kind] for spec in relations}
    existing = _signatures(manager, codes) if codes.intersection(counts) else set()
    added, retained, targets = [], [], []
    for spec in relations:
        checkpoint()
        entities = []
        for ref in spec.entities:
            key, attr = split_ref(ref)
            obj = objects[key]
            if attr:
                obj = read(obj, f"Get{attr.capitalize()}Point2")
            if obj is None:
                raise RuntimeError(f"Missing sketch entity: {ref}")
            entities.append(obj)
        code = CODES[spec.kind]
        target = (code, tuple(sorted(_identity(obj) for obj in entities)))
        targets.append(target)
        if target in existing:
            retained.append(spec.model_dump())
            continue
        array = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, entities)
        relation = read(manager, "AddRelation", array, code)
        if relation is None or read(relation, "GetRelationType") != code:
            raise RuntimeError(f"Relation rejected: {spec.kind} {spec.entities}")
        counts[code] += 1
        added.append(spec.model_dump())
    actual = _counts(sketch)
    expected = {str(CODES[r.kind]): counts[CODES[r.kind]] for r in relations}
    if any(actual[int(code)] < count for code, count in expected.items()):
        raise RuntimeError(f"Sketch relation count mismatch, expected {expected}, got {dict(actual)}")
    state = read(sketch, "GetConstrainedStatus")
    if state not in (2, 3):
        raise RuntimeError(f"Invalid sketch constraint state: {state}")
    return dict(added=added, retained=retained, required_counts=expected, targets=targets, constraint_state=state)


def _circle_without_snap(model, item):
    """Bypass entity/grid snapping for this circle only. Keep line inference and the solver unchanged."""
    from .sw_connect import get_com_member as read
    from .sw_part import sketch_circle

    manager = read(model, "SketchManager")
    prior = read(manager, "AddToDB")
    if not isinstance(prior, bool):
        raise RuntimeError("Cannot determine SketchManager.AddToDB")
    try:
        if not prior:
            manager.AddToDB = True
            if read(manager, "AddToDB") is not True:
                raise RuntimeError("Cannot enable SketchManager.AddToDB")
        return sketch_circle(model, *(x / 1000 for x in item.center_mm), item.radius_mm / 1000)
    finally:
        if not prior:
            manager.AddToDB = prior
            if read(manager, "AddToDB") is not prior:
                raise RuntimeError("Cannot restore SketchManager.AddToDB, inspect the current sketch")


def draw_profile(model, profile):
    from .sw_connect import get_com_member as read
    from .sw_part import sketch_line

    objects = {}
    for item in profile.entities:
        checkpoint()
        if isinstance(item, Line):
            obj = sketch_line(model, *(x / 1000 for x in (*item.start_mm, *item.end_mm)))
        else:
            obj = _circle_without_snap(model, item)
        if obj is None:
            raise RuntimeError(f"Cannot create sketch entity {item.id}")
        if item.construction:
            obj.ConstructionGeometry = True
            if not read(obj, "ConstructionGeometry"):
                raise RuntimeError(f"Cannot mark {item.id} as construction geometry")
        objects[item.id] = obj
    result = _apply(read(model, "GetActiveSketch2"), objects, profile.relations)
    result["entities"] = {key: read(obj, "GetName") for key, obj in objects.items()}
    return result


def _existing(model, step):
    from .sw_connect import get_com_member as read
    from .sw_review_tools.native import find_feature

    feature = find_feature(model, step.sketch_name)
    if read(feature, "GetTypeName2") != "ProfileFeature":
        raise ValueError("Expected a 2D sketch")
    sketch = read(feature, "GetSpecificFeature2")
    wanted = {split_ref(ref)[0] for spec in step.relations for ref in spec.entities}
    entities, types = {}, {}
    for segment in read(sketch, "GetSketchSegments") or ():
        checkpoint()
        name = read(segment, "GetName")
        if name not in wanted:
            continue
        kind = {0: "line", 1: "circle"}.get(read(segment, "GetType"))
        if kind is None or name in entities:
            raise ValueError(f"Unsupported or ambiguous segment {name}")
        entities[name] = segment
        types[name] = kind, bool(read(segment, "ConstructionGeometry"))
    validate_relations(types, step.relations)
    return feature, sketch, entities


def prepare_relations(model, step):
    from .sw_connect import get_com_member as read

    _, sketch, objects = _existing(model, step)
    return dict(sketch_name=step.sketch_name, entities={k: list(read(v, "GetID")) for k, v in objects.items()},
                relation_count=sum(_counts(sketch).values()))


def edit_relations(model, step, before):
    from .sw_connect import get_com_member as read

    if prepare_relations(model, step) != before or read(model, "GetActiveSketch2") is not None:
        raise RuntimeError("Sketch changed since preflight")
    feature, _, _ = _existing(model, step)
    read(model, "ClearSelection2", True)
    if not read(feature, "Select2", False, 0):
        raise RuntimeError("Cannot select target sketch")
    read(model, "EditSketch")
    active = read(model, "GetActiveSketch2")
    if active is None or read(active, "Name") != step.sketch_name:
        raise RuntimeError("Cannot verify the target sketch, inspect the document")
    try:
        _, _, objects = _existing(model, step)
        return _apply(active, objects, step.relations)
    finally:
        current = read(model, "GetActiveSketch2")
        if current is not None and read(current, "Name") == step.sketch_name:
            read(read(model, "SketchManager"), "InsertSketch", True)


def verify_sketch(model, name, evidence):
    from .sw_connect import get_com_member as read
    from .sw_review_tools.native import find_feature

    sketch = read(find_feature(model, name), "GetSpecificFeature2")
    counts = _counts(sketch)
    if any(counts[int(code)] < n for code, n in evidence["required_counts"].items()):
        raise RuntimeError("Sketch relations missing after rebuild")
    targets = evidence["targets"]
    if targets and not set(targets).issubset(_signatures(read(sketch, "RelationManager"), {t[0] for t in targets})):
        raise RuntimeError("Sketch relation references changed after rebuild")
    state = read(sketch, "GetConstrainedStatus")
    if state not in (2, 3):
        raise RuntimeError(f"Invalid sketch state after rebuild: {state}")
    evidence.update(verified=True, constraint_state=state)
