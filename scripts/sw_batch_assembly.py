"""Top-level rigid placement. Hold the server lock and keep all COM references on this thread."""
from math import dist
from pathlib import Path

from .sw_assembly import create_math_transform
from .sw_camera import check_assembly_edit_target
from .sw_cancellation import checkpoint
from .sw_connect import get_com_member as read, pythoncom, VARIANT
from .sw_inspection import configuration
from .sw_measure import inspect_interference
from .sw_poses import I, ZERO, Pose, verify_pins
from .sw_review import collect_geometry_measurements
from .sw_review_tools.files import local_path
from .sw_review_tools.native import native_reads


def components(model):
    if read(model, "GetType") != 2:
        raise ValueError("Expected an assembly")
    check_assembly_edit_target(model)
    items = {}
    for comp in read(model, "GetComponents", True) or ():
        checkpoint()
        name = read(comp, "Name2")
        if not name or name in items:
            raise ValueError("Ambiguous component name")
        items[name] = comp
    return items


def transform(comp):
    if read(comp, "GetSuppression2") not in (2, 3):
        raise ValueError(f"Resolve component before placement: {read(comp, 'Name2')}")
    return Pose.from_sw(read(read(comp, "Transform2"), "ArrayData"))


def document(comp):
    doc = read(comp, "GetModelDoc2")
    if doc is None or configuration(doc) != read(comp, "ReferencedConfiguration"):
        raise ValueError(f"Component configuration unavailable: {read(comp, 'Name2')}")
    return doc


def frame(comp, value):
    if isinstance(value, Pose):
        return value
    matrix = read(read(document(comp), "Extension"), "GetCoordinateSystemTransformByName", value)
    if matrix is None:
        raise ValueError(f"Coordinate system unavailable: {value}")
    return Pose.from_sw(read(matrix, "ArrayData"))


def pose_for(item, items):
    if item.root_pose is not None:
        return item.root_pose
    base = items[item.target.instance]
    target = transform(base).compose(frame(base, item.target.frame))
    anchor = frame(items.get(item.instance), item.source_frame)
    return target.compose(item.offset).compose(anchor.inverse())


def checked_transform(sw, pose):
    """Catch unit/rotation-layout errors before the first assembly write."""
    utility = read(sw, "GetMathUtility")
    matrix = create_math_transform(sw, pose.sw_data(), utility=utility)
    if hasattr(utility, "_FlagAsMethod"):
        utility._FlagAsMethod("CreatePoint")
    for p in (ZERO, *I):
        point = read(utility, "CreatePoint", VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, p))
        actual = read(read(point, "MultiplyTransform", matrix), "ArrayData")
        expected = pose.point(tuple(x * 1000 for x in p))
        if dist(expected, tuple(x * 1000 for x in actual)) > 1e-5:
            raise ValueError("MathPoint transform disagrees with the requested pose")
    return matrix


def prepare(sw, model, placements, *, items=None):
    if items is None:
        items = components(model)
    moved = [p.instance for p in placements if p.instance]
    if len(set(moved)) != len(moved):
        raise ValueError("Each existing instance may be moved only once")
    before = {name: dict(path=read(c, "GetPathName"), config=read(c, "ReferencedConfiguration"),
                         fixed=bool(read(c, "IsFixed")), pose=transform(c).model_dump())
              for name, c in items.items()}
    rows = []
    for item in placements:
        checkpoint()
        if item.target and item.target.instance in moved:
            raise ValueError("A target frame must be stationary throughout the batch")
        row = dict(instance=item.instance, alias=item.alias, fix=item.fix)
        if item.path:
            path = local_path(item.path)
            if path.suffix.lower() not in {".sldprt", ".sldasm"} or path == Path(read(model, "GetPathName")):
                raise ValueError("Expected another native part or assembly")
            row.update(path=str(path), file_mtime_ns=path.stat().st_mtime_ns)
        else:
            comp = items[item.instance]
            if before[item.instance]["fixed"] or read(comp, "GetMates"):
                raise ValueError(f"Refusing to move fixed or mated instance: {item.instance}")
        pose = pose_for(item, items)
        checked_transform(sw, pose)
        rows.append(dict(row, root_pose=pose.model_dump()))
    return dict(before=before, placements=rows)


def insert(model, rows):
    # AddComponents3 takes three parallel arrays, one transform per component.
    names = [r["path"] for r in rows]
    values = [x for r in rows for x in Pose(**r["root_pose"]).sw_data()]
    def strings(values):
        return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, values)

    # SW 2024 dynamic IDispatch can misclassify this method as a property.
    if hasattr(model, "_FlagAsMethod"):
        model._FlagAsMethod("AddComponents3")
    result = read(model, "AddComponents3", strings(names),
                  VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, values), strings([""] * len(rows)))
    if not result or len(result) != len(rows):
        raise RuntimeError("Incomplete AddComponents3 result, inspect actual assembly before retrying")
    for row, comp in zip(rows, result):
        if not comp or Path(read(comp, "GetPathName")) != Path(row["path"]):
            raise RuntimeError("Inserted component identity mismatch")
        row["instance"] = read(comp, "Name2")


def place(sw, model, prepared, guard, fix, evidence):
    rows = [dict(row) for row in prepared["placements"]]
    evidence["placements"] = rows
    new = [r for r in rows if "path" in r]
    if new:
        for row in new:
            if Path(row["path"]).stat().st_mtime_ns != row["file_mtime_ns"]:
                raise RuntimeError("Component file changed since preflight")
        guard()
        checkpoint()
        insert(model, new)
    items = components(model)
    ids = [r["instance"] for r in rows]
    if (len(set(ids)) != len(ids) or any(r["instance"] in prepared["before"] for r in new)
            or set(items) != set(prepared["before"]) | set(ids)):
        raise RuntimeError("Unexpected component set after insertion")
    for row in rows:
        checkpoint()
        comp = items[row["instance"]]
        if "path" not in row:
            matrix = checked_transform(sw, Pose(**row["root_pose"]))
            guard()
            if read(comp, "IsFixed") or read(comp, "GetMates"):
                raise RuntimeError("Component constraint state changed")
            checkpoint()
            if not read(comp, "SetTransformAndSolve2", matrix):
                raise RuntimeError("SetTransformAndSolve2 rejected " + row["instance"])
        row["applied"] = True
    for row in rows:
        checkpoint()
        comp = items[row["instance"]]
        if row["fix"] and not read(comp, "IsFixed"):
            guard()
            checkpoint()
            if not fix(model, comp, True):
                raise RuntimeError("FixComponent failed")


def check_placement(model, prepared, evidence, tolerance_mm, tolerance_deg):
    items = components(model)
    moved = {r["instance"]: r for r in evidence["placements"]}
    if set(items) != set(prepared["before"]) | set(moved):
        raise RuntimeError("Component set changed during rebuild")
    errors = []
    for name, comp in items.items():
        row = moved.get(name)
        prior = prepared["before"].get(name)
        actual = transform(comp)
        want = Pose(**(row["root_pose"] if row else prior["pose"]))
        delta = want.difference(actual, tolerance_mm if row else 1e-5, tolerance_deg if row else 1e-4)
        fixed = bool(read(comp, "IsFixed"))
        identity = (Path(read(comp, "GetPathName")) == Path(prior["path"] if prior else row["path"])
                    and (not prior or prior["config"] == read(comp, "ReferencedConfiguration")))
        fixed_ok = fixed == (row["fix"] if row else prior["fixed"])
        delta["passed"] = bool(identity and fixed_ok and delta["passed"])
        if row:
            row.update(actual=actual.model_dump(), fixed=fixed, identity_match=identity, **delta)
        if not delta["passed"]:
            errors.append(name)
    evidence["unexpected_components"] = errors
    return not errors


def mate_health(model):
    from .sw_review import _feature_health
    from .sw_review_tools.native import features, kind
    issues = []
    for group in features(model):
        checkpoint()
        if kind(group) != "MateGroup":
            continue
        feature = read(group, "GetFirstSubFeature")
        while feature is not None:
            checkpoint()
            if kind(feature).startswith("Mate") and not read(feature, "IsSuppressed"):
                state = _feature_health(feature)
                if state["health_status"] != "healthy":
                    issues.append(dict(name=read(feature, "Name"), **state))
            feature = read(feature, "GetNextSubFeature")
    return issues


def verify_assembly(model, checks, geometry_scope=None, *, sw=None):
    items = components(model)
    used, boards, results = set(), {}, []
    scopes = {}
    for spec in checks.interfaces:
        checkpoint()
        board, connector = items[spec.board_instance], items[spec.instance]
        if spec.board_instance not in boards:
            doc = document(board)
            if read(doc, "GetType") != 1:
                raise ValueError("PCB must be a resolved native part")
            stamp = read(doc, "GetUpdateStamp")
            with native_reads(sw):
                measurements = collect_geometry_measurements(doc, geometry_scope=geometry_scope)
            if read(doc, "GetUpdateStamp") != stamp or configuration(doc) != read(board, "ReferencedConfiguration"):
                raise RuntimeError("PCB changed during measurement")
            if measurements["errors"]:
                raise RuntimeError(f"Incomplete board geometry: {measurements['errors'][:3]}")
            boards[spec.board_instance] = measurements["hole_groups"]
            scopes[spec.board_instance] = measurements["scope"]
        relative = transform(board).inverse().compose(transform(connector))
        results.append(verify_pins(spec, relative, boards[spec.board_instance], used))
    result = dict(interfaces=results, passed=all(x["passed"] for x in results))
    if scopes:
        result["board_measurements"] = scopes
    checkpoint()
    if checks.interference:
        clash = inspect_interference(model, mode=checks.interference_mode)
        result.update(interference=clash, passed=result["passed"] and clash["status"] == "pass")
    return result
