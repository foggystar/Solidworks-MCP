"""Explicit equation cleanup. No automatic orphan removal, save, undo or index reuse."""
from copy import deepcopy
from hashlib import sha256
import json
import math
import re
from typing import Literal

from pydantic import Field

from . import sw_equations as eq
from .sw_cancellation import checkpoint
from .sw_connect import get_com_member as read
from .sw_formula import solve
from .sw_poses import Name, Strict


class Action(Strict):
    op: Literal["unbind_dimension", "delete_equation", "delete_global", "inline_global"]
    name: Name = Field(description="Exact left-hand name. delete_equation detaches a verified dimension.")


class Simplify(Strict):
    op: Literal["simplify_equations"]
    actions: list[Action] = Field(min_length=1, max_length=256,
                                  description="Explicit actions in dependency order. No implicit deletions.")


def plan(model, original, actions):
    rows = deepcopy(original)
    changes = []
    values, unsupported = solve(rows)
    for action in actions:
        checkpoint()
        key = action.name.casefold()
        row = rows.get(key)
        if not row or row["name"] != action.name:
            raise ValueError("Missing or ambiguous equation: " + action.name)
        change = dict(op=action.op, name=action.name, before=row["expression"])
        refs = [(other, m) for other in rows.values()
                for m in re.finditer(r'"([^"]+)"', other["expression"]) if m[1].casefold() == key]
        if action.op in ("unbind_dimension", "delete_equation"):
            if row["variable"] or not eq._DIM.fullmatch(action.name) or refs:
                raise ValueError("Expected a dimension with no dependent equations")
            dim = read(model, "Parameter", action.name)
            if read(dim, "DrivenState") != 1:
                raise ValueError("Cannot confirm equation-driven dimension: " + action.name)
            kind = read(dim, "GetType")
            if kind not in (0, 1, 2) or "@".join(read(dim, "FullName").split("@")[:2]) != action.name:
                raise ValueError("Expected an exact linear, angular or integer dimension")
            change.update(dimension_type=kind, preserve_system_value=float(read(dim, "SystemValue")))
            if kind == 0:
                change["preserve_mm"] = change["preserve_system_value"] * 1000
        elif not row["variable"]:
            raise ValueError("Expected a global variable")
        elif action.op == "delete_global":
            if refs:
                raise ValueError("Global still referenced by " + refs[0][0]["name"])
        else:
            if len(refs) != 1 or refs[0][0] is row:
                raise ValueError("inline_global requires a single reference")
            target, match = refs[0]
            if key in unsupported or target["name"].casefold() in unsupported:
                raise ValueError("Cannot independently verify inline expression")
            old = target["expression"]
            replacement = old[:match.start()] + "(" + row["expression"] + ")" + old[match.end():]
            if len(replacement) > 512:
                raise ValueError("Expanded expression exceeds 512 characters")
            change.update(target=target["name"], target_before=old, replacement=replacement)
            target["expression"] = replacement
        del rows[key]
        changes.append(change)
    remaining, failed = solve(rows)
    for key, value in remaining.items():
        if values.get(key) != value:
            raise ValueError("Cleanup changes expected value: " + rows[key]["name"])
    if failed.keys() - unsupported.keys():
        raise ValueError("Cleanup breaks a dependency")
    return changes


def _table(model):
    mgr = eq._manager(model)
    ext = read(model, "Extension")
    if (read(model, "GetType") != 1 or read(ext, "HasDesignTable") is not False
            or read(ext, "ListExternalFileReferencesCount") != 0):
        raise ValueError("Use an isolated, single-configuration part without design table or external references")
    rows = eq._rows(mgr)
    if len(rows) != read(mgr, "GetCount") or any(
            read(mgr, "Suppression", r["index"]) is not False for r in rows.values()):
        raise ValueError("Resolve comments, ambiguous or suppressed rows before cleanup")
    return mgr, rows


def _fingerprint(rows):
    # Preserve quoted names exactly, ignore only formatting outside quotes.
    def normalized(expr):
        return "".join(re.findall(r'"[^"]*"|\S', expr))
    table = sorted((r["name"], r["variable"], normalized(r["expression"])) for r in rows.values())
    return sha256(json.dumps(table, ensure_ascii=False).encode()).hexdigest()


def _geometry(model, accuracy):
    from .sw_measure import collect_mass_properties
    from .sw_review_tools.native import features, kind, SKETCH
    states = {}
    for f in features(model):
        checkpoint()
        if kind(f) in SKETCH:
            states[read(f, "Name")] = read(read(f, "GetSpecificFeature2"), "GetConstrainedStatus")
    count = len(read(model, "GetBodies2", 0, False) or ())
    if accuracy == "default":
        # On 2024 SP3.1 a rebuild can move the level-2 integration estimate.
        # Only accept level 3 when the host explicitly echoes it.
        try:
            volume = collect_mass_properties(model, accuracy="native_3")["volume_mm3"] if count else 0
            accuracy = "native_3" if count else "maximum"
        except (ValueError, TypeError):
            accuracy = "maximum"
            volume = collect_mass_properties(model, accuracy=accuracy)["volume_mm3"]
    else:
        volume = collect_mass_properties(model, accuracy=accuracy)["volume_mm3"] if count else 0
    return dict(body_count=count, volume_mm3=volume, mass_accuracy=accuracy, sketches=states)


def prepare(model, step, accuracy):
    mgr, rows = _table(model)
    actions = step.actions if isinstance(step, Simplify) else [step]
    changes = plan(model, rows, actions)
    # Existing unsupported branches cannot authorize mutation of their dependencies.
    check = eq.review(model, rows)
    if check["issues"]:
        raise ValueError(f"Unverified equation before cleanup: {check['issues'][0]}")
    return dict(changes=changes, table_digest=_fingerprint(rows),
                geometry=_geometry(model, accuracy),
                scope="local_equations_only", external_consumers="check drawings and other documents separately")


def apply(model, prepared, guard, evidence):
    mgr, rows = _table(model)
    if prepared["table_digest"] != _fingerprint(rows):
        raise RuntimeError("Equation table changed")
    evidence.update(changes=[], before=prepared["geometry"])
    if hasattr(mgr, "_FlagAsMethod"):
        mgr._FlagAsMethod("Delete")
    # Finish enumerating before Delete. Validate the projected index in O(1)
    # native calls, refreshing by name if the solver changed order.
    def index(name, expected):
        key = name.casefold()
        item = rows[key]
        text = read(mgr, "Equation", item["index"])
        if text.partition("=")[0].strip() != f'"{name}"' or text.partition("=")[2].strip() != item["expression"]:
            current = eq._rows(mgr)
            if _fingerprint(current) != _fingerprint(rows):
                raise RuntimeError("Unexpected equation table change")
            rows.update(current)
            item = rows[key]
        if item["name"] != name or item["variable"] != expected:
            raise RuntimeError("Equation identity changed")
        return item["index"]

    for change in prepared["changes"]:
        checkpoint()
        guard()
        name = change["name"]
        row = rows[name.casefold()]
        item = dict(change, status="started")
        evidence["changes"].append(item)
        if "replacement" in change:
            target = change["target"]
            pos = index(target, rows[target.casefold()]["variable"])
            ole = mgr._oleobj_
            guard()
            ole.Invoke(ole.GetIDsOfNames("Equation"), 0, 4, False, pos,
                       f'"{target}" = {change["replacement"]}')
            rows[target.casefold()]["expression"] = change["replacement"]
            # Never delete the source variable until its consumer has actually changed.
            index(target, rows[target.casefold()]["variable"])
            item.update(status="replaced")
        pos = index(name, row["variable"])
        guard()
        if read(mgr, "Delete", pos) < 0:
            raise RuntimeError("Delete rejected: " + name)
        del rows[name.casefold()]
        for remaining in rows.values():
            if remaining["index"] > pos:
                remaining["index"] -= 1
        item["status"] = "removed"
        if read(mgr, "GetCount") != len(rows):
            raise RuntimeError("Equation count mismatch")
    guard()
    read(mgr, "EvaluateAll")
    evidence["expected_table"] = _fingerprint(rows)


def verify(model, evidence):
    _, rows = _table(model)
    if _fingerprint(rows) != evidence["expected_table"]:
        raise RuntimeError("Unexpected equation change after rebuild")
    for item in evidence["changes"]:
        if "preserve_system_value" in item:
            name = item["name"]
            dim = read(model, "Parameter", name)
            item.update(driven_state=read(dim, "DrivenState"), actual_system_value=float(read(dim, "SystemValue")))
            if item["dimension_type"] == 0:
                item["actual_mm"] = item["actual_system_value"] * 1000
            if (item["driven_state"] != 2 or read(dim, "GetType") != item["dimension_type"]
                    or "@".join(read(dim, "FullName").split("@")[:2]) != name
                    or not math.isclose(item["actual_system_value"], item["preserve_system_value"], abs_tol=1e-9)):
                raise RuntimeError("Detached dimension is not driving at its original value: " + name)
    before = evidence["before"]
    after = _geometry(model, before["mass_accuracy"])
    evidence["after"] = after
    if (before["sketches"] != after["sketches"] or before["body_count"] != after["body_count"]
            or not math.isclose(before["volume_mm3"], after["volume_mm3"], rel_tol=1e-8, abs_tol=1e-6)):
        raise RuntimeError("Body count, volume or sketch status changed after cleanup")
    eq.confirm_lengths(model)
    evidence["verified"] = True
