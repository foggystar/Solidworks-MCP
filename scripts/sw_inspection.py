"""Read native design evidence. No rebuild, document activation or model writes."""
import re

from .sw_cancellation import OperationStopped, checkpoint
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


def _global_states():
    return {"enabled": [], "disabled": [], "conflicting": [], "unknown": [], "suppressed": []}


def _parameters(model):
    """Keep declarations even when SW's per-row flags disagree with its table-wide count."""
    manager = read(model, "GetEquationMgr")
    equations, states = [], _global_states()
    for i in range(read(manager, "GetCount")):
        checkpoint()
        equation = read(manager, "Equation", i)
        if not equation.strip() or equation.lstrip().startswith("'"):
            equations.append(dict(expression=equation, comment=True))
            continue
        lhs, sep, _ = equation.partition("=")
        if not sep:
            raise ValueError("无法解析方程式")
        flag = optional(manager, "Disabled", i)
        suppressed = optional(manager, "Suppression", i)
        equations.append(dict(expression=equation, name=lhs.strip().strip('"'),
                              disabled=None if flag is None else bool(flag),
                              suppressed=None if suppressed is None else bool(suppressed),
                              is_global=bool(read(manager, "GlobalVariable", i))))

    count = optional(manager, "GetDisabledEquationCount")
    flagged = [i for i, row in enumerate(equations) if row.get("disabled")]
    unknown = [i for i, row in enumerate(equations) if "disabled" in row and row["disabled"] is None]
    conflict = count is not None and not len(flagged) <= count <= len(flagged) + len(unknown)
    warnings = []
    if conflict or unknown:
        warnings.append(dict(code="SW_EQUATION_FLAGS_CONFLICT" if conflict else "SW_EQUATION_FLAGS_UNKNOWN",
                             disabled_count=count, flagged=flagged, unknown=unknown, lengths_verified=False,
                             message="方程启用状态待确认，未推断未使用的变量。"))

    # 2024 SP3.1 echoes bool(index) even via typed Interop. A nonzero
    # disabled count can refer to rows omitted from the enumerated table.
    echo = bool(flagged) and not unknown and all(
        row["disabled"] == bool(i) and row["suppressed"] is not None
        for i, row in enumerate(equations) if not row.get("comment"))
    corrected = echo and count == 0
    if echo and count != 0:
        conflict = True
        if not warnings:
            warnings.append(dict(code="SW_EQUATION_FLAGS_CONFLICT", disabled_count=count,
                                 flagged=flagged, unknown=unknown, lengths_verified=False))
    if corrected:
        warnings[0].update(code="SW_DISABLED_INDEX_ECHO", source="disabled_count_and_suppression",
                           message="逐行禁用标记与索引一致，禁用总数为零。另核对当前配置的压缩状态。")
    variables, drives = {}, {}
    spellings = {}
    for row in equations:
        if row.get("comment"):
            continue
        disabled = row["disabled"]
        if corrected:
            row.update(raw_disabled=disabled, disabled=False)
            state = "enabled"
        elif disabled is None:
            state = "unknown"
        elif conflict and (count != 0 or disabled):
            # With zero disabled rows, a false flag agrees with both reports.
            # With a nonzero mismatch there is no reliable way to identify the outliers.
            state = "conflicting"
        else:
            state = "disabled" if disabled else "enabled"
        if row["suppressed"] and state == "enabled":
            state = "suppressed"
        row["state"] = state
        name = row["name"]
        if row["is_global"]:
            states[state].append(name)
        if state == "enabled":
            rhs = row["expression"].partition("=")[2]
            spellings[name.casefold()] = name
            (variables if row["is_global"] else drives)[name.casefold()] = {
                ref.casefold() for ref in re.findall(r'"([^"]+)"', rhs)}
    for names in states.values():
        names.sort()
    declared = sorted(name for names in states.values() for name in names)
    if (warnings and not corrected) or states["suppressed"] or any(r.get("suppressed") for r in equations):
        return equations, declared, states, None, warnings
    used = set()
    pending = [v for deps in drives.values() for v in deps]
    while pending:
        key = pending.pop()
        if key not in used and key in variables:
            used.add(key)
            pending.extend(variables[key])
    return equations, declared, states, sorted(spellings[key] for key in variables.keys() - used), warnings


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
    equations, variables, states, unused, equation_warnings = [], [], _global_states(), None, []
    equation_review = dict(status="not_requested", issues=[])
    try:
        equations, variables, states, unused, equation_warnings = _parameters(model)
        if equation_warnings:
            warning = equation_warnings[0]
            if warning["disabled_count"] == 0 and not warning["unknown"] and not any(
                    r.get("suppressed") for r in equations):
                from .sw_equations import review as review_equations
                rows = {}
                for i, row in enumerate(equations):
                    if row.get("comment"):
                        continue
                    key = row["name"].casefold()
                    if key in rows:
                        raise ValueError(f"Ambiguous equation: {row['name']}")
                    rows[key] = dict(index=i, name=row["name"], variable=row["is_global"],
                                     expression=row["expression"].partition("=")[2].strip())
                equation_review = review_equations(model, rows)
                warning["lengths_verified"] = equation_review["status"] == "passed"
                if not warning["lengths_verified"]:
                    unused = None
                if warning["code"] != "SW_DISABLED_INDEX_ECHO" and warning["lengths_verified"]:
                    equation_review["status"] = "incomplete"
            else:
                equation_review["status"] = "incomplete"
    except OperationStopped:
        raise
    except Exception as exc:
        equation_review["status"] = "incomplete"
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
                status="incomplete" if errors or equation_review["status"] == "failed" else "review" if review else "checks_passed",
                feature_count=len(features), feature_issues=issues, default_names=defaults,
                sketches=sketches, equations=equations, globals=variables, global_states=states, unused_globals=unused,
                equation_warnings=equation_warnings, equation_review=equation_review,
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
