"""Single-configuration, millimetre native equations. Never evaluate user code."""
import math
import re
from typing import Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from .sw_cancellation import OperationStopped, checkpoint
from .sw_poses import Strict


_VARIABLE = r"[^\W\d]\w{0,79}"
_NUMBER = r"(?:\d+(?:\.\d+)?|\.\d+)"
_TERM = re.compile(rf'\s*([+-]?)\s*(?:"({_VARIABLE})"(?:\s*\*\s*({_NUMBER}))?|({_NUMBER})\s*mm|({_NUMBER})\s*\*\s*"({_VARIABLE})")')
_DEPTH = re.compile(r"\$([A-Za-z][A-Za-z0-9_]{0,63})\.depth")
_DIM = re.compile(r'[^"@=$\r\n]+@[^"@=$\r\n]+')


def terms(expression):
    """Only accept a sum/difference of quoted length variables, scaled terms and mm literals."""
    pos = 0
    parsed = []
    while pos < len(expression):
        match = _TERM.match(expression, pos)
        if not match or (pos and not match[1]):
            raise ValueError('Expected for example "wall" * 2 + "gap" + 0.5mm')
        sign, name, scale, literal, left, right = match.groups()
        name, scale = name or right, scale or left
        value = float(scale or literal or "1") * (-1 if sign == "-" else 1)
        if not math.isfinite(value) or value == 0:
            raise ValueError("Use finite non-zero equation terms")
        parsed.append((name, value))
        pos = match.end()
    if not any(name for name, _ in parsed):
        raise ValueError("A binding must reference a global variable")
    return parsed


class Variable(Strict):
    name: str = Field(min_length=1, max_length=80)
    value_mm: float = Field(ge=-1e6, le=1e6, strict=True)
    replace: StrictBool = Field(False, description="Explicitly update an existing global. Default creates only.")

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if not re.fullmatch(_VARIABLE, value):
            raise ValueError("Use a letter or underscore followed by letters, digits or underscores")
        return value


class Binding(Strict):
    dimension: str = Field(max_length=240, description="Exact linear dimension name or $alias.depth of an earlier extrusion.")
    expression: str = Field(max_length=512, description='Length formula, for example "wall" * 2 + "gap" - 0.2mm')
    replace: StrictBool = Field(False, description="Explicitly replace the equation driving this dimension.")

    @model_validator(mode="after")
    def valid_binding(self):
        if not (_DEPTH.fullmatch(self.dimension) or _DIM.fullmatch(self.dimension)):
            raise ValueError("Expected D1@Feature or $alias.depth")
        terms(self.expression)
        return self


class EquationStep(Strict):
    op: Literal["set_equations"]
    variables: list[Variable] = Field(default_factory=list, max_length=128)
    bindings: list[Binding] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def unique(self):
        names = [v.name.casefold() for v in self.variables] + [b.dimension.casefold() for b in self.bindings]
        if not names or len(names) != len(set(names)):
            raise ValueError("Use unique variables and dimensions in one non-empty equation step")
        return self


def _manager(model):
    from .sw_connect import get_com_member as read

    if read(model, "GetConfigurationCount") != 1 or read(model, "GetUserPreferenceIntegerValue", 47) != 0:
        raise ValueError("set_equations requires a single-configuration part with millimetre length units")
    mgr = read(model, "GetEquationMgr")
    if read(mgr, "LinkToFile") or read(mgr, "GetDisabledEquationCount") != 0:
        raise ValueError("Resolve linked or disabled equations before editing the equation table")
    return mgr


def _rows(mgr):
    from .sw_connect import get_com_member as read

    rows = {}
    for i in range(read(mgr, "GetCount")):
        checkpoint()
        text = read(mgr, "Equation", i).strip()
        if not text or text.startswith("'"):
            continue
        lhs, sep, rhs = text.partition("=")
        name = lhs.strip().strip('"')
        key = name.casefold()
        if not sep or key in rows:
            raise ValueError(f"Ambiguous equation: {name}")
        rows[key] = dict(index=i, name=name, expression=rhs.strip(), variable=bool(read(mgr, "GlobalVariable", i)))
    return rows


def _forecast(rows, mgr, changes):
    from .sw_connect import get_com_member as read
    from .sw_formula import dependencies, solve

    before, _ = solve(rows)
    projected = dict(rows)
    consumers = {}
    for key, row in rows.items():
        for ref in dependencies(row["expression"]):
            consumers.setdefault(ref.casefold(), set()).add(key)
    changed = set()
    for c in changes:
        key = c["name"].casefold()
        changed.add(key)
        projected[key] = dict(name=c["name"], variable=True, expression=c["rhs"])
    affected = set(changed)
    pending = list(changed)
    while pending:
        for key in consumers.get(pending.pop(), ()):
            if key not in affected:
                pending.append(key)
                affected.add(key)
    predicted, _ = solve(projected)
    values = {}
    for key, (expected, unit) in predicted.items():
        if not projected[key]["variable"] or unit != "mm":
            continue
        if key in rows:
            actual = float(read(mgr, "Value", rows[key]["index"]))
            if key not in before or before[key][1] != "mm" or not math.isclose(actual, before[key][0], abs_tol=1e-6):
                raise ValueError(f"Unresolved length variable: {rows[key]['name']}")
        values[projected[key]["name"]] = expected
    return values, predicted, affected - changed


def dimension_value(model, name, unit, manager):
    """Use the native dimension type to interpret bare angle and count bindings."""
    from .sw_connect import get_com_member as read
    dim = read(model, "Parameter", name)
    if dim is None or "@".join(read(dim, "FullName").split("@")[:2]) != name:
        raise ValueError("missing or ambiguous dimension")
    kind = read(dim, "GetType")
    value = float(read(dim, "SystemValue"))
    if kind == 0 and unit == "mm":
        return value * 1000
    if kind == 2 and not unit:
        return value
    if kind == 1:
        angle = read(manager, "AngularEquationUnits")
        if angle == 1 and unit in ("", "deg"):
            return math.degrees(value)
        if angle == 2 and unit in ("", "rad"):
            return value
    raise ValueError("unsupported dimension type or units")


def review(model, rows=None):
    """Compare independently solved globals and linear dimensions to native results."""
    from .sw_connect import get_com_member as read
    from .sw_formula import solve
    mgr = read(model, "GetEquationMgr")
    if rows is None:
        rows = _rows(mgr)
    values, unsupported = solve(rows)
    issues, verified = [], []
    mm = read(model, "GetUserPreferenceIntegerValue", 47) == 0
    for key, row in rows.items():
        checkpoint()
        reason = unsupported.get(key)
        issue = dict(index=row["index"], name=row["name"], expression=row["expression"],
                     native_state="unavailable", independent_verification="unsupported")
        try:
            solved = float(read(mgr, "Value", row["index"]))
            if not math.isfinite(solved):
                raise ValueError("non-finite native value")
            issue.update(native_state="value_read", native_value=solved)
            if reason is None:
                expected, unit = values[key]
                if (unit == "mm" and not mm) or (row["variable"] and unit not in ("", "mm")):
                    raise ValueError("unsupported document or angle units")
                actual = solved if row["variable"] else dimension_value(model, row["name"], unit, mgr)
                if all(math.isclose(v, expected, abs_tol=1e-6) for v in (actual, solved)):
                    verified.append(row["name"])
                    continue
                issue.update(independent_verification="mismatch", expected=expected, actual=actual)
                reason = "Equation and native value disagree"
        except OperationStopped:
            raise
        except Exception as exc:
            reason = str(exc)[:180]
        code = ("SW_EQUATION_MISMATCH" if issue["independent_verification"] == "mismatch" else
                "UNSUPPORTED_GLOBAL_EXPRESSION" if row["variable"] else "UNVERIFIED_DIMENSION")
        issues.append(dict(issue, code=code, reason=reason))
    failed = any(i["independent_verification"] == "mismatch" for i in issues)
    return dict(status="failed" if failed else "incomplete" if issues else "passed",
                verified_count=len(verified), verified=verified, issues=issues)


def confirm_lengths(model):
    result = review(model)
    if result["issues"]:
        issue = result["issues"][0]
        raise ValueError(f"{issue['reason']}: {issue['name']} (row {issue['index']})")
    return result


def _value(expression, values):
    try:
        value = sum(factor * (values[var] if var else 1) for var, factor in terms(expression))
    except KeyError as exc:
        raise ValueError(f"Unknown length variable: {exc.args[0]}") from exc
    if not 0 < value <= 1e6:
        raise ValueError("Expected a positive dimension up to 1,000,000 mm")
    return value


def _check_item(rows, name, replace, variable):
    row = rows.get(name.casefold())
    if bool(row) != replace:
        raise ValueError(f"Expected {'existing' if replace else 'new'} equation: {name}")
    if row and (row["name"] != name or row["variable"] != variable):
        raise ValueError(f"Unexpected equation target: {name}")
    return row


def _length(model, name, *, require_free=False):
    from .sw_connect import get_com_member as read

    dim = read(model, "Parameter", name)
    if dim is None or read(dim, "GetType") != 0 or (require_free and read(dim, "DrivenState") == 1):
        raise ValueError(f"Expected an editable linear dimension: {name}")
    full = read(dim, "FullName")
    if "@".join(full.split("@")[:2]) != name:
        raise ValueError("Use the exact dimension and feature names")
    return float(read(dim, "SystemValue")) * 1000


def prepare(model, step, extrusions, updated):
    """Freeze old formulas, indices and source values into the digest before any writes."""
    from .sw_connect import get_com_member as read

    mgr = _manager(model)
    rows = _rows(mgr)
    changes = []
    for var in step.variables:
        before = _check_item(rows, var.name, var.replace, True)
        literal = f"{var.value_mm:.12f}".rstrip("0").rstrip(".")
        changes.append(dict(name=var.name, rhs=literal + "mm", before=before, expected_mm=var.value_mm, variable=True))
    values, predicted, affected = _forecast(rows, mgr, changes)
    for item in step.bindings:
        name = item.dimension
        match = _DEPTH.fullmatch(name)
        if match and (match[1] not in extrusions or item.replace):
            raise ValueError(f"Expected a previous extrusion alias for {name}")
        if name.casefold() in {k.casefold() for k in updated}:
            raise ValueError("Do not both set and bind a dimension")
        before = _check_item(rows, name, item.replace, False)
        changes.append(dict(name=name, rhs=item.expression, before=before, variable=False,
                            before_mm=None if match else _length(model, name, require_free=not item.replace),
                            expected_mm=_value(item.expression, values)))
    # An edit to a variable must also move each known dependent dimension.
    bound = {item.dimension.casefold() for item in step.bindings}
    dependents = []
    for key, row in rows.items():
        if key in bound or key not in affected:
            continue
        name = row["name"]
        expected, unit = predicted.get(key, (None, None))
        if unit != "mm" or (not row["variable"] and (not _DIM.fullmatch(name) or not 0 < expected <= 1e6)):
            raise ValueError(f"Unsupported dependent target: {name}")
        dependents.append(dict(name=name, rhs=row["expression"], variable=row["variable"], before=row,
                               before_mm=None if row["variable"] else _length(model, name), expected_mm=expected))
    if any(key.casefold() in rows for key in updated):
        raise ValueError("Do not update an equation-driven dimension directly")
    return dict(changes=changes, dependents=dependents, row_count=read(mgr, "GetCount"))


def _resolve(change, created):
    match = _DEPTH.fullmatch(change["name"])
    if not match:
        return change
    data = created[match[1]]
    # Instant3D can include all dimensions of the absorbed sketch on the boss.
    dims = [d for d in data["feature_dimensions"]
            if _DIM.fullmatch(d["name"]) and d["name"].split("@")[1] == data["feature_name"]]
    if len(dims) != 1:
        raise ValueError("Cannot identify one unambiguous extrusion depth")
    return dict(change, name=dims[0]["name"])


def apply(model, prepared, created, guard, result):
    from .sw_connect import get_com_member as read, pythoncom

    mgr = _manager(model)
    changes = [_resolve(c, created) for c in prepared["changes"]]
    if len({c["name"].casefold() for c in changes}) != len(changes):
        raise ValueError("Multiple equations target the same dimension")
    rows = _rows(mgr)
    if read(mgr, "GetCount") != prepared["row_count"]:
        raise RuntimeError("Equation table changed after preflight")
    for change in changes:
        name = change["name"]
        if rows.get(name.casefold()) != change["before"]:
            raise RuntimeError(f"Equation changed after preflight: {name}")
        if not change["variable"]:
            _length(model, name, require_free=not change["before"])
    if hasattr(mgr, "_FlagAsMethod"):
        mgr._FlagAsMethod("Add2")
    result["equations"] = []
    result["dependents"] = prepared["dependents"]
    for change in changes:
        guard()
        checkpoint()
        text = f'"{change["name"]}" = {change["rhs"]}'
        if change["before"]:
            index = change["before"]["index"]
            if read(mgr, "Equation", index).partition("=")[0].strip() != f'"{change["name"]}"':
                raise RuntimeError("Equation indices changed, inspect the current table")
            ole = mgr._oleobj_
            ole.Invoke(ole.GetIDsOfNames("Equation"), 0, pythoncom.DISPATCH_PROPERTYPUT, False,
                       index, text)
        elif read(mgr, "Add2", -1, text, False) < 0:
            raise RuntimeError(f"Equation rejected: {text}")
        result["equations"].append(dict(change, expression=text))
    checkpoint()
    guard()
    read(mgr, "EvaluateAll")


def verify(model, evidence):
    from .sw_connect import get_com_member as read

    mgr = _manager(model)
    rows = _rows(mgr)
    for change in evidence["equations"] + evidence["dependents"]:
        checkpoint()
        name = change["name"]
        row = _check_item(rows, name, True, change["variable"])
        if "".join(row["expression"].split()) != "".join(change["rhs"].split()):
            raise RuntimeError(f"Equation read-back mismatch: {name}")
        value = float(read(mgr, "Value", row["index"]))
        actual = value if change["variable"] else _length(model, name)
        if not all(math.isclose(v, change["expected_mm"], abs_tol=1e-6, rel_tol=1e-9) for v in (value, actual)):
            raise RuntimeError(f"Unexpected solved length for {name}: {actual} mm")
        change.update(actual_mm=actual, verified=True)
