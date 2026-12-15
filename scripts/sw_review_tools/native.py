"""Read-only extraction from the SolidWorks feature graph, in the active configuration."""
from collections import Counter
from contextlib import contextmanager
from math import degrees

from ..sw_live_preview import get_com_member as read

SKETCH = {"ProfileFeature", "3DProfileFeature"}


@contextmanager
def native_reads(sw):
    """Keep long bursts of out-of-process COM reads together. Always restore the host flag."""
    prior = optional(sw, "CommandInProgress")
    if prior is False:
        sw.CommandInProgress = True
    try:
        yield
    finally:
        if prior is False:
            sw.CommandInProgress = False


SEGMENTS = {0: "line", 1: "arc_or_circle", 2: "ellipse", 3: "spline", 4: "text", 5: "parabola"}
RELATIONS = {1: "distance", 2: "angle", 3: "radius", 4: "horizontal", 5: "vertical",
             6: "tangent", 7: "parallel", 8: "perpendicular", 9: "coincident", 10: "concentric",
             11: "symmetric", 12: "midpoint", 14: "equal_length", 15: "diameter", 16: "offset_edge",
             17: "fixed", 27: "collinear", 32: "use_edge", 47: "sketch_offset",
             57: "patterned", 70: "block_fixed", 74: "fixed_slot"}
ENDS = {0: "blind", 1: "through_all", 2: "through_next", 3: "up_to_vertex", 4: "up_to_surface",
        5: "offset_surface", 6: "mid_plane", 7: "up_to_body", 9: "through_all_both",
        10: "up_to_selection", 11: "up_to_next"}


def optional(obj, field, *args):
    try:
        return read(obj, field, *args)
    except Exception:
        return None


def kind(feature):
    code = read(feature, "GetTypeName2")
    return (optional(feature, "GetTypeName") or code) if code == "ICE" else code


def features(model):
    # FirstFeature also includes absorbed sketches. Walking subfeatures would
    # count shared sketches again under every consumer and include component trees.
    from ..sw_assembly import iter_feature_tree

    for feature, _ in iter_feature_tree(model, include_subfeatures=False):
        if not optional(feature, "IsSuppressed"):
            yield feature


def find_feature(model, name):
    if not name.strip():
        raise ValueError("请输入准确特征名")
    feat = read(model, "FeatureByName", name)
    if feat is None or read(feat, "Name") != name or optional(feat, "IsSuppressed"):
        raise ValueError(f"未找到当前配置中未压缩的特征 {name}")
    return feat


def dimension(value, code):
    if value is None:
        return None, None
    if code in (3, 16):
        return round(degrees(value), 8), "deg"
    if code == 13:
        return value, "scalar"
    if code in (1, 2, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15):
        return round(value * 1000, 8), "mm"
    return value, "system"


def dimensions(feature):
    item = read(feature, "GetFirstDisplayDimension")
    rows = []
    while item is not None:
        if len(rows) >= 1024:
            raise ValueError("单个特征的显示尺寸超过 1024 个")
        dim = read(item, "GetDimension2", 0)
        code = read(item, "Type2")
        value, unit = dimension(read(dim, "SystemValue"), code)
        full = optional(dim, "FullName") or ""
        owner = full.split("@")[1] if "@" in full else read(feature, "Name")
        rows.append(dict(name=read(dim, "Name"), owner=owner, type=code,
                         value=value, unit=unit, driven_state=optional(dim, "DrivenState")))
        item = read(feature, "GetNextDisplayDimension", item)
    return rows


def sketch_info(feature):
    from ..sw_inspection import _SKETCH_STATES

    if kind(feature) not in SKETCH:
        raise ValueError("请指定草图特征名")
    sketch = read(feature, "GetSpecificFeature2")
    segments = read(sketch, "GetSketchSegments") or ()
    relations = read(read(sketch, "RelationManager"), "GetRelations", 0) or ()
    types = Counter(read(rel, "GetRelationType") for rel in relations)
    geometry = Counter(read(s, "GetType") for s in segments)
    blocks = []
    for block in read(sketch, "GetSketchBlockInstances") or ():
        scale = optional(block, "GetScale3", True)
        angle = optional(block, "Angle")
        pos = optional(optional(block, "InstancePosition"), "ArrayData")
        blocks.append(dict(name=read(block, "Name"),
                           scale=scale if scale is not None else optional(block, "Scale2"),
                           angle_deg=degrees(angle) if angle is not None else None,
                           position_mm=[v * 1000 for v in pos] if pos is not None else None))
    return dict(name=read(feature, "Name"),
                state=_SKETCH_STATES.get(read(sketch, "GetConstrainedStatus"), "unknown"),
                segments={SEGMENTS.get(t, str(t)): n for t, n in geometry.items()},
                construction=sum(bool(read(s, "ConstructionGeometry")) for s in segments),
                relations={RELATIONS.get(t, str(t)): n for t, n in types.items()},
                fix_count=sum(types[t] for t in (17, 70, 74)), blocks=blocks,
                dimensions=dimensions(feature), parents=links(feature, "GetParents"))


def links(feature, method):
    return [dict(name=read(item, "Name"), type=kind(item)) for item in read(feature, method) or ()]


def end_conditions(feature):
    if kind(feature) not in {"Extrusion", "Boss", "Cut", "BossThin", "CutThin"}:
        return None
    data = read(feature, "GetDefinition")
    result = {}
    for forward in ([True, False] if read(data, "BothDirections") else [True]):
        code = read(data, "GetEndCondition", forward)
        item = {"condition": ENDS.get(code, str(code))}
        if code in (0, 6):
            item["depth_mm"] = round(read(data, "GetDepth", forward) * 1000, 8)
        result["forward" if forward else "reverse"] = item
    return result


def dependencies(model, feature):
    parents = links(feature, "GetParents")
    return dict(name=read(feature, "Name"), type=kind(feature), parents=parents,
                children=links(feature, "GetChildren"), dimensions=dimensions(feature),
                ends=end_conditions(feature),
                finishing_parents=[p["name"] for p in parents if p["type"] in ("Fillet", "Chamfer", "VarFillet")],
                document_external_reference_count=optional(read(model, "Extension"), "ListExternalFileReferencesCount"),
                note="父项不能确定具体引用边。外部引用计数属于整个文档，不代表文件数。")


def mate_info(model, mate_name="", component_name=""):
    if read(model, "GetType") != 2:
        raise ValueError("配合检查需要装配体")
    mates = []
    for group in features(model):
        if kind(group) != "MateGroup":
            continue
        f = read(group, "GetFirstSubFeature")
        while f is not None:
            name, code = read(f, "Name"), kind(f)
            if code.startswith("Mate") and (not mate_name or name == mate_name):
                mate = optional(f, "GetSpecificFeature2")
                count = optional(mate, "GetMateEntityCount")
                entities = []
                for i in range(count or 0):
                    ent = optional(mate, "MateEntity", i)
                    comp = optional(ent, "ReferenceComponent")
                    ref = optional(ent, "Reference")
                    feat = optional(ref, "GetFeature")
                    surface = optional(ref, "GetSurface")
                    cylinder = optional(surface, "CylinderParams") if optional(surface, "IsCylinder") else None
                    entities.append(dict(component=optional(comp, "Name2"), feature=optional(feat, "Name"),
                                         reference_type=optional(ent, "ReferenceType2"),
                                         diameter_mm=round(cylinder[6] * 2000, 8) if cylinder and len(cylinder) >= 7 else None))
                if not component_name or any(x["component"] == component_name for x in entities):
                    mates.append(dict(name=name, type=code, suppressed=optional(f, "IsSuppressed"),
                                      entities=entities, unresolved=count is None))
            f = read(f, "GetNextSubFeature")
    if (mate_name or component_name) and not mates:
        raise ValueError("没有匹配的本级配合，请核对配合名与组件实例名")
    return {"mates": mates, "note": "直径取自实际圆柱面。同心配合不等于孔轴配合，未验证间隙、干涉或运动。"}
