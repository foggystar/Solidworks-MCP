"""Read native design evidence. No rebuild, document activation or model writes."""
import re

from .sw_cancellation import OperationStopped
from .sw_live_preview import get_com_member as read, _same_document
from .sw_review_tools.native import features, kind as feature_type, optional

_SKETCH_STATES = {1: "unknown", 2: "under", 3: "fully", 4: "over", 5: "no_solution",
                  6: "invalid", 7: "autosolve_off"}
_DEFAULT = re.compile(r"(?:草图|Sketch|3D草图|3DSketch|凸台-拉伸|切除-拉伸|拉伸|圆角|倒角|"
                      r"Boss-Extrude|Cut-Extrude|Extrude|Fillet|Chamfer|Mirror|镜向|线性阵列|LPattern)\s*\d+", re.I)


def component(model, name):
    if read(model, "GetType") != 2:
        raise ValueError("组件定位需要装配体")
    item = read(model, "GetComponentByName", name)
    if item is None or read(item, "Name2") != name:
        raise ValueError("未找到名称完全匹配的组件")
    return item


def configuration(model):
    return read(read(read(model, "ConfigurationManager"), "ActiveConfiguration"), "Name")


def _parameters(model):
    manager = read(model, "GetEquationMgr")
    equations, variables, drives = [], {}, {}
    for i in range(read(manager, "GetCount")):
        equation = read(manager, "Equation", i)
        if not equation.strip() or equation.lstrip().startswith("'"):
            equations.append(dict(expression=equation, comment=True))
            continue
        lhs, sep, rhs = equation.partition("=")
        if not sep:
            raise ValueError("无法解析方程式")
        name = lhs.strip().strip('"')
        disabled = bool(read(manager, "Disabled", i))
        is_global = bool(read(manager, "GlobalVariable", i))
        equations.append(dict(expression=equation, disabled=disabled, is_global=is_global))
        if not disabled:
            (variables if is_global else drives)[name] = set(re.findall(r'"([^"]+)"', rhs))
    used = set()
    pending = [v for deps in drives.values() for v in deps]
    while pending:
        key = pending.pop()
        if key not in used and key in variables:
            used.add(key)
            pending.extend(variables[key])
    return equations, sorted(variables), sorted(variables.keys() - used)


def audit_model(model, tree, health, visit=None):
    sketches, issues, defaults, errors = [], [], [], []
    features = {}
    for feature, depth in tree:
        name, kind = read(feature, "Name"), feature_type(feature)
        if (name, kind) in features:
            continue
        if visit is not None:
            visit(feature, name, kind)
        state = health(feature)
        features[name, kind] = state["health_status"]
        if state["health_status"] != "healthy":
            issues.append(dict(name=name, type=kind, **state))
        if _DEFAULT.fullmatch(name):
            defaults.append(name)
        if kind in ("ProfileFeature", "3DProfileFeature"):
            status, fixes = "unknown", None
            try:
                sketch = read(feature, "GetSpecificFeature2")
                code = read(sketch, "GetConstrainedStatus")
                status = _SKETCH_STATES.get(code, "unknown")
                relations = read(read(sketch, "RelationManager"), "GetRelations", 0) or ()
                fixes = sum(read(r, "GetRelationType") in {17, 70, 74} for r in relations)
            except Exception as exc:
                errors.append(f"sketch {name}: {str(exc)[:120]}")
            sketches.append(dict(name=name, state=status, fix_count=fixes))
    equations, variables, unused, equation_warnings = [], [], [], []
    try:
        equations, variables, unused = _parameters(model)
        disabled_count = optional(read(model, "GetEquationMgr"), "GetDisabledEquationCount")
        if disabled_count is not None and disabled_count != sum(bool(e.get("disabled")) for e in equations):
            # SW 2024 can flag an active dimension equation as disabled even after
            # re-opening a part. Keep both sources visible and never infer its state.
            if disabled_count == 0:
                from .sw_equations import confirm_lengths
                confirm_lengths(model)
                equation_warnings.append(dict(code="SW_EQUATION_FLAGS_CONFLICT", disabled_count=disabled_count,
                    flagged=[i for i, eq in enumerate(equations) if eq.get("disabled")],
                    message="禁用标记与总数冲突，启用状态待确认。已核对表达式、方程求值与实际尺寸。"))
            else:
                errors.append("equations: 禁用标记与总数冲突，变量启用与引用关系待确认")
    except OperationStopped:
        raise
    except Exception as exc:
        errors.append("equations: " + str(exc)[:180])
    rebuild = read(read(model, "Extension"), "NeedsRebuild2")
    units = {1: "CGS", 2: "MKS", 3: "IPS", 4: "custom", 5: "MMGS"}.get(
        read(model, "GetUserPreferenceIntegerValue", 263, default=None), "unknown")
    review = (not features or equation_warnings or issues or defaults or unused or not variables or rebuild != 0
              or units != "MMGS" or any(s["state"] != "fully" or s["fix_count"] for s in sketches))
    pending = ["save_reload_references", "force_rebuild", "origin_and_layout", "parameter_regression",
               "feature_intent_and_references", "manufacturing_fit"]
    if read(model, "GetType", default=None) == 2:
        pending.append("component_audits_mates_interference_travel")
    actual = {label: mapping.get(optional(model, "GetUserPreferenceIntegerValue", key), "unknown")
              for label, key, mapping in (("length", 47, {0:"mm", 1:"cm", 2:"m", 3:"in", 4:"ft"}),
                                          ("mass", 259, {1:"mg", 2:"g", 3:"kg", 4:"lb"}),
                                          ("time", 337, {1:"s", 2:"ms", 3:"min", 4:"h"}))}
    return dict(title=read(model, "GetTitle"), unit_system=units, units=actual, needs_rebuild=rebuild,
                status="incomplete" if errors else "review" if review else "checks_passed",
                feature_count=len(features), feature_issues=issues, default_names=defaults,
                sketches=sketches, equations=equations, globals=variables, unused_globals=unused if not equation_warnings else None,
                equation_warnings=equation_warnings,
                errors=errors, delivery_verified=False, pending_checks=pending,
                features=[dict(name=n, type=t, health=h) for (n, t), h in features.items()])


def inspect_model(model, visit=None):
    from .sw_review import _feature_health
    result = audit_model(model, ((f, 0) for f in features(model)), _feature_health, visit)
    result["configuration"] = configuration(model)
    if read(model, "GetType") == 2:
        result["components"] = sorted(read(c, "Name2") for c in read(model, "GetComponents", True) or ())
    return result


def audit(sw, model, component_name=None):

    target = model
    if component_name:
        item = component(model, component_name)
        target = read(item, "GetModelDoc2")
        if target is None or configuration(target) != read(item, "ReferencedConfiguration"):
            raise ValueError("组件未解析或配置不匹配，不自动加载或切换配置")
    if read(target, "GetType") not in (1, 2):
        raise ValueError("参数审查仅支持零件或装配体")
    config = configuration(target)
    stamp = read(target, "GetUpdateStamp")
    result = inspect_model(target)
    result.update(configuration=config, component=component_name)
    if (not _same_document(read(sw, "ActiveDoc"), model) or config != configuration(target)
            or stamp != read(target, "GetUpdateStamp")):
        raise RuntimeError("审查期间文档或配置发生变化")
    return result
