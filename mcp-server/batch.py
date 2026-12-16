"""Typed plans. Registration is COM-free, execution uses one existing PID and one lock."""
from time import monotonic
from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from document_identity import DocumentIdentity, has_bound_document, verify_bound_document
from policy import canonical_digest
from scripts.sw_poses import Interface, Name, Placement, Strict
from scripts.sw_cancellation import OperationStopped, checkpoint
from scripts import sw_equations, sw_profile
from scripts.sw_com import CommandRestoreError, command_batch


class Target(Strict):
    process_id: int = Field(gt=0, strict=True)
    path: str = Field(min_length=1)
    configuration: Name
    update_stamp: int


class Snapshot(Strict):
    process_id: int = Field(gt=0, strict=True)
    fields: list[Literal["feature_health", "sketch_state", "bounds_mm", "dimensions", "mass_g",
                         "volume_mm3"]] = Field(default_factory=lambda: ["feature_health", "sketch_state"])
    dimension_limit: int = Field(default=200, ge=1, le=2000)
    detail: Literal["full", "issues_only"] = "issues_only"


class DimensionCheck(Strict):
    name: Name
    value_mm: float
    tolerance_mm: float = Field(ge=0)


class Checks(Strict):
    dimensions: list[DimensionCheck] = Field(default_factory=list, max_length=256)
    interfaces: list[Interface] = Field(default_factory=list, max_length=64)
    interference: bool = False
    interference_mode: Literal["standard", "current_settings"] = Field(
        "standard", description="When interference is requested, use standard options or leave existing options untouched.")
    body_count: int | None = Field(None, ge=0)
    volume_mm3: float | None = Field(None, gt=0)
    volume_tolerance_mm3: float | None = Field(None, ge=0)
    fully_defined: bool = False

    @model_validator(mode="after")
    def validate_checks(self):
        if (self.volume_mm3 is None) != (self.volume_tolerance_mm3 is None):
            raise ValueError("Supply both expected volume and tolerance")
        if len({s.instance for s in self.interfaces}) != len(self.interfaces):
            raise ValueError("Group all pins of one connector in one interface")
        return self


class GeometryScope(Strict):
    body_names: list[Name] = Field(default_factory=list, max_length=256,
        description="Exact, unique solid body names in each PCB part. Omit to scan all bodies.")
    expected_hole_diameters_mm: list[Annotated[float, Field(gt=0, strict=True)]] = Field(
        default_factory=list, max_length=128, description="Only measure cylinders near these diameters in mm.")
    diameter_tolerance_mm: float = Field(.05, gt=0, strict=True)

    @model_validator(mode="after")
    def validate_scope(self):
        if not self.body_names and not self.expected_hole_diameters_mm:
            raise ValueError("Specify body_names or expected_hole_diameters_mm")
        if len(set(self.body_names)) != len(self.body_names):
            raise ValueError("Duplicate body name")
        return self


TimeoutSeconds = Annotated[int, Field(ge=1, le=210, strict=True,
    description="Server deadline in seconds. Stops between COM calls. Default 180, before the 240 s client limit.")]


class Verification(Strict):
    target: Target
    checks: Checks = Field(default_factory=Checks)
    geometry_scope: GeometryScope | None = Field(None, description="Restrict PCB hole measurements for checks.interfaces.")
    timeout_seconds: TimeoutSeconds = 180

    @model_validator(mode="after")
    def require_interfaces(self):
        if self.geometry_scope is not None and not self.checks.interfaces:
            raise ValueError("geometry_scope requires checks.interfaces")
        return self


class Batch(Verification):
    dry_run: StrictBool = True
    plan_digest: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    position_tolerance_mm: float = Field(.001, gt=0)
    rotation_tolerance_deg: float = Field(.001, gt=0, lt=90)

    @model_validator(mode="after")
    def approved(self):
        if not self.dry_run and not self.plan_digest:
            raise ValueError("Call dry_run=true first, then supply plan_digest")
        return self


class PlaceStep(Strict):
    op: Literal["place_components"] = "place_components"
    placements: list[Placement] = Field(min_length=1, max_length=128)


class PlacementBatch(Batch):
    placements: list[Placement] = Field(min_length=1, max_length=128)

    @property
    def steps(self):
        return [PlaceStep(placements=self.placements)]


class DimensionStep(Strict):
    op: Literal["update_dimension"]
    name: Name
    value_mm: float = Field(gt=0)


def connect(pid):
    from scripts.sw_vision import _attach
    from scripts.sw_connect import get_com_member as read
    from scripts.sw_camera import check_active
    from instance import selected
    binding = selected()
    sw = binding.application(pid) if binding else _attach(pid)
    if read(sw, "GetProcessID") != pid:
        raise RuntimeError("Target PID mismatch")
    model = read(sw, "ActiveDoc")
    if model is None:
        raise ValueError("No active document")
    check_active(sw, model)
    return sw, model


def snapshot(params):
    from scripts.sw_connect import get_com_member as read
    from scripts.sw_camera import check_active
    from scripts.sw_review_tools.files import snapshot as collect, summary
    from scripts.sw_review_tools.native import native_reads
    sw, model = connect(params.process_id)
    path = read(model, "GetPathName")
    with native_reads(sw):
        report = collect(model, fields=params.fields or ["feature_health"],
                         dimension_limit=params.dimension_limit, full=params.detail == "full")
    check_active(sw, model)
    target = dict(path=path, process_id=params.process_id, configuration=report["configuration"],
                  update_stamp=report["requested"]["update_stamp"]) if path else None
    return dict(status="partial" if report["status"] in {"partial", "incomplete"} else "ok",
                target=target, report=summary(report))


def linear(model, name):
    from scripts.sw_connect import get_com_member as read
    dim = read(model, "Parameter", name)
    if dim is None or read(dim, "GetType") != 0:
        raise ValueError(f"Expected a named linear dimension: {name}")
    return float(read(dim, "SystemValue")) * 1000


def verify(model, checks, requested=None, geometry_scope=None, *, sw=None):
    from scripts.sw_connect import get_com_member as read
    from scripts.sw_inspection import inspect_model
    from scripts.sw_measure import collect_mass_properties
    from scripts.sw_batch_assembly import mate_health, verify_assembly
    checkpoint()
    report = inspect_model(model, visit=lambda *_: checkpoint())
    sketches = [s for s in report["sketches"] if s["state"] != "fully"]
    result = dict(feature_issues=report["feature_issues"], sketch_flags=sketches,
                  needs_rebuild=report["needs_rebuild"], errors=report["errors"], dimensions=[])
    passed = (bool(report["feature_count"]) and report["needs_rebuild"] == 0 and not report["errors"]
              and not report["feature_issues"] and not (checks.fully_defined and sketches))
    for d in [*(requested or []), *checks.dimensions]:
        checkpoint()
        actual = linear(model, d.name)
        ok = abs(actual-d.value_mm) <= d.tolerance_mm
        result["dimensions"].append(dict(**d.model_dump(), actual_mm=actual, passed=ok))
        passed &= ok
    if report.get("equation_warnings"):
        result.update(equation_warnings=report["equation_warnings"], globals=report["globals"],
                      global_states=report["global_states"])
    if checks.body_count is not None:
        actual = len(read(model, "GetBodies2", 0, False) or ())
        result["body_count"] = actual
        passed &= actual == checks.body_count
    if checks.volume_mm3 is not None:
        actual = collect_mass_properties(model)["volume_mm3"]
        result["volume_mm3"] = actual
        passed &= actual is not None and abs(actual-checks.volume_mm3) <= checks.volume_tolerance_mm3
    if read(model, "GetType") == 2:
        result["mate_issues"] = mate_health(model)
        passed &= not result["mate_issues"]
    if checks.interfaces or checks.interference:
        result["assembly"] = verify_assembly(model, checks, geometry_scope, sw=sw)
        passed &= result["assembly"]["passed"]
    return dict(result, passed=passed)


def prepare(sw, model, params):
    from scripts.sw_connect import get_com_member as read
    from scripts.sw_part import _get_plane_name_candidates
    from scripts.sw_batch_assembly import components, prepare as prepare_assembly
    kind = read(model, "GetType")
    checks = params.checks
    if checks.body_count is not None and kind != 1:
        raise ValueError("Body count requires a part")
    new_names = ["$" + placement.alias for step in getattr(params, "steps", ())
                 if step.op == "place_components" for placement in step.placements if placement.alias]
    if len(new_names) != len(set(new_names)):
        raise ValueError("Duplicate placement alias")
    items = None
    if checks.interfaces or checks.interference:
        items = components(model)
        if set(new_names) & items.keys():
            raise ValueError("Placement alias collides with existing name")
        for spec in checks.interfaces:
            if not {spec.instance, spec.board_instance} <= (items.keys() | set(new_names)):
                raise ValueError("Use an exact existing component or $alias from placements")
    # This preflight is read-only. Never reuse its evidence across execution or rebuild.
    values = {name: linear(model, name) for name in dict.fromkeys(d.name for d in checks.dimensions)}
    planes, reserved, edited, extrusions = set(), set(), set(), set()
    aliases, dims, rows = set(), set(), []
    for step in getattr(params, "steps", ()):
        checkpoint()
        if step.op == "place_components":
            if len(params.steps) != 1:
                raise ValueError("Group all assembly placements in one place_components step")
            rows.append(prepare_assembly(sw, model, step.placements, items=items))
            continue
        if kind != 1:
            raise ValueError("Feature and dimension operations require a part")
        if step.op == "update_dimension":
            if step.name in dims:
                raise ValueError("Duplicate dimension update")
            dims.add(step.name)
            before = values[step.name] if step.name in values else linear(model, step.name)
            rows.append(dict(before_mm=before))
            continue
        if step.op == "set_equations":
            if len(rows) + 1 != len(params.steps):
                raise ValueError("Group all variables and bindings into one final set_equations step")
            rows.append(sw_equations.prepare(model, step, extrusions, dims))
            continue
        if step.op == "sketch_relations":
            if step.sketch_name in edited:
                raise ValueError("Group all relations for one existing sketch in a single step")
            edited.add(step.sketch_name)
            rows.append(sw_profile.prepare_relations(model, step))
            continue
        sw_profile.reserve_names(model, step, reserved)
        if step.op == "sketch_and_extrude":
            if step.plane_name not in planes and not any(
                (feature := read(model, "FeatureByName", name)) is not None
                and read(feature, "GetTypeName2") == "RefPlane"
                for name in _get_plane_name_candidates(step.plane_name)
            ):
                raise ValueError("Unknown plane: " + step.plane_name)
            planes.add(step.plane_name)
            extrusions.add(step.alias)
        elif step.op == "pattern":
            if step.feature_name.startswith("$"):
                if step.feature_name[1:] not in aliases:
                    raise ValueError("Unknown or forward feature alias")
            elif read(model, "FeatureByName", step.feature_name) is None:
                raise ValueError("Unknown seed feature")
            if step.pattern_type == "circular" and (
                    not step.axis_name or read(model, "FeatureByName", step.axis_name) is None):
                raise ValueError("Provide an existing named reference axis for circular pattern")
        else:
            raise ValueError("Unsupported operation")
        if step.alias in aliases:
            raise ValueError("Duplicate alias")
        aliases.add(step.alias)
        entry = dict(alias=step.alias)
        for field in (("feature_name", "sketch_name") if step.op == "sketch_and_extrude" else ("pattern_name",)):
            if getattr(step, field, None):
                entry[field] = getattr(step, field)
        if getattr(step, "profile", None):
            entry.update(entities=len(step.profile.entities), relations=len(step.profile.relations))
        rows.append(entry)
    return rows


def run(params, extrude, pattern, fix):
    target = params.target
    identity = DocumentIdentity.create(target.process_id, target.path)
    sw, model = connect(target.process_id)
    result = None
    try:
        with command_batch(sw):
            result = _run_bound(params, extrude, pattern, fix, sw, model, identity)
    except CommandRestoreError as exc:
        if result is None:
            raise
        # Preserve step evidence if host cleanup failed after writes or cancellation.
        result.update(status="error", retryable=False, command_restore_error=str(exc),
                      changes_possible=bool(result.get("steps")),
                      recovery="Inspect SolidWorks and the document before retrying")
        result.setdefault("error_code", exc.code)
    return result


def _run_bound(params, extrude, pattern, fix, sw, model, identity):
    from scripts.sw_connect import get_com_member as read
    from scripts.sw_inspection import configuration
    from scripts.sw_camera import check_active
    from scripts.sw_document_data import update_dimension_mm
    from scripts.sw_batch_assembly import place, check_placement
    target = params.target

    def guard(stamp=False):
        check_active(sw, model)
        pid, path = read(sw, "GetProcessID"), read(model, "GetPathName")
        identity.verify(pid, path)
        if has_bound_document():
            verify_bound_document(pid, path)
        if configuration(model) != target.configuration:
            raise RuntimeError("Configuration changed")
        if stamp and read(model, "GetUpdateStamp") != target.update_stamp:
            raise RuntimeError("Stale update stamp, repeat snapshot and preflight")

    guard(True)
    writing = isinstance(params, Batch)
    if writing and read(model, "IsOpenedReadOnly"):
        raise ValueError("Cannot execute a write plan on a read-only document")
    if writing or params.checks.interference:
        if read(read(model, "SelectionManager"), "GetSelectedObjectCount2", -1):
            raise ValueError("Clear the current selection first")
    prepared = prepare(sw, model, params)
    guard(True)
    if not writing:
        evidence = verify(model, params.checks, geometry_scope=params.geometry_scope, sw=sw)
        guard(True)
        return dict(status="pass" if evidence["passed"] else "failed", verification=evidence)
    steps = params.steps
    digest = canonical_digest(type(params).__name__, {
        "plan": params.model_dump(mode="json", exclude={"dry_run", "plan_digest"}),
        "preflight": prepared,
    })
    if params.dry_run:
        preview = prepared
        if steps[0].op == "place_components":
            group = prepared[0]
            moving = {p["instance"] for p in group["placements"] if p["instance"]}
            preview = [dict(placements=group["placements"],
                            before={name: group["before"][name] for name in sorted(moving)},
                            stationary_count=len(group["before"]) - len(moving))]
        return dict(status="ready", dry_run=True, plan_digest=digest, target=target.model_dump(),
                    operations=[s.op for s in steps], preflight=preview, save_requested=False,
                    pending=["solver", "rebuild", "final_geometry"])
    if digest != params.plan_digest:
        raise ValueError("Plan or preflight evidence changed, repeat dry run")
    aliases, done, requested, created = {}, [], [], {}
    clean_selection = any(s.op != "update_dimension" for s in steps)
    outcome = dict(plan_digest=digest, steps=done, save_requested=False, retryable=False)
    stage = "execution"
    pending = None

    def rebuild():
        guard()
        if not read(model, "EditRebuild3"):
            raise RuntimeError("Rebuild failed")
        guard()

    try:
        for i, step in enumerate(steps):
            checkpoint()
            guard(stamp=i == 0)
            checkpoint()
            started = monotonic()
            row = dict(index=i, op=step.op, status="started")
            done.append(row)
            if step.op == "update_dimension":
                data = update_dimension_mm(model, step.name, step.value_mm, rebuild=False, save=False)
                row["result"] = data
                if not data["success"]:
                    raise RuntimeError("Dimension update rejected")
                requested.append(DimensionCheck(name=step.name, value_mm=step.value_mm, tolerance_mm=1e-6))
            elif step.op == "set_equations":
                row["result"] = {}
                sw_equations.apply(model, prepared[i], created, guard, row["result"])
            elif step.op == "sketch_relations":
                row["result"] = sw_profile.edit_relations(model, step, prepared[i])
            elif step.op == "place_components":
                place(sw, model, prepared[i], guard, fix, row)
            else:
                if step.op == "pattern":
                    seed = step.feature_name
                    if seed.startswith("$"):
                        step = step.model_copy(update={"feature_name": aliases[seed[1:]]})
                    data = pattern(model, step)
                else:
                    from scripts.sw_step_cleanup import PendingExtrusion
                    pending = PendingExtrusion(model, guard)
                    data = extrude(model, step, pending)
                row["result"] = data
                if data["status"] != "ok" or not data.get("feature_name"):
                    raise RuntimeError("Feature creation failed")
                aliases[step.alias] = data["feature_name"]
                created[step.alias] = data
                if step.op == "sketch_and_extrude" and step.fully_define and not data["fully_defined"]:
                    raise RuntimeError("Sketch did not fully define")
            if i+1 == len(steps) or step.op != "update_dimension" or steps[i+1].op != "update_dimension":
                rebuild()
            row.update(status="applied", elapsed_ms=round((monotonic()-started)*1000))
            pending = None
        stage = "verification"
        stamp = read(model, "GetUpdateStamp")
        for step, row in zip(steps, done):
            checkpoint()
            data = row.get("result", {})
            if step.op == "set_equations":
                sw_equations.verify(model, data)
            elif step.op == "sketch_relations":
                sw_profile.verify_sketch(model, step.sketch_name, data)
            elif step.op in {"sketch_and_extrude", "pattern"}:
                if data.get("relations"):
                    sw_profile.verify_sketch(model, data["sketch_name"], data["relations"])
                fields = ("feature_name", "sketch_name") if step.op == "sketch_and_extrude" else ("pattern_name",)
                for field in fields:
                    name = getattr(step, field)
                    if name and read(read(model, "FeatureByName", name), "Name") != name:
                        raise RuntimeError("Missing named feature after rebuild: " + name)
        placement_ok = True
        if steps[0].op == "place_components":
            placement_ok = check_placement(model, prepared[0], done[0],
                                           params.position_tolerance_mm, params.rotation_tolerance_deg)
            aliases.update({"$" + r["alias"]: r["instance"] for r in done[0]["placements"] if r["alias"]})
        checks = params.checks.model_copy(deep=True)
        for spec in checks.interfaces:
            spec.instance = aliases.get(spec.instance, spec.instance)
            spec.board_instance = aliases.get(spec.board_instance, spec.board_instance)
        evidence = verify(model, checks, requested, params.geometry_scope, sw=sw)
        if steps[0].op == "place_components":
            evidence["placement_passed"] = placement_ok
            evidence["passed"] &= placement_ok
        guard()
        if read(model, "GetUpdateStamp") != stamp:
            raise RuntimeError("Model changed during verification")
        outcome.update(status="ok" if evidence["passed"] else "failed",
                       verification=evidence, update_stamp=stamp, aliases=aliases)
    except Exception as exc:
        if isinstance(exc, OperationStopped):
            outcome["error_code"] = exc.code
        if done and done[-1]["status"] == "started":
            done[-1]["status"] = "uncertain"
            if pending is not None:
                cleanup = pending.cleanup()
                done[-1]["cleanup"] = cleanup
                if cleanup["status"] in {"cleaned", "already_absent"}:
                    done[-1]["status"] = "cleaned"
        outcome.update(status="error", stage=stage, message=str(exc), changes_possible=bool(done),
                       skipped=list(range(len(done), len(steps))), recovery="Inspect the actual document before retrying")
    finally:
        try:
            guard()
            if clean_selection and done:
                read(model, "ClearSelection2", True)
        except Exception as exc:
            outcome.update(status="error", restoration_error=str(exc))
    return outcome
