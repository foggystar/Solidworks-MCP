"""Opt-in Windows benchmark. Runs real MCP handlers, never against a pre-existing session."""
import argparse
import asyncio
import inspect
import json
import math
from pathlib import Path
import shutil
import statistics
import sys
import tempfile
import time
from unittest.mock import patch


def require(value, message):
    if not value:
        raise RuntimeError(str(message)[:600])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, action="store_true", help="Start a new visible SolidWorks instance")
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--samples", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--year", type=int, default=2024)
    parser.add_argument("--assembly-case", type=Path, help="Optional local JSON with placements, checks and geometry_scope")
    parser.add_argument("--only", choices=("part", "assembly", "parametric", "profile"))
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    sys.path[:0] = [str(source / "mcp-server"), str(source)]
    import server
    import batch
    import instance
    import operation_mode
    from scripts.sw_connect import (new_document, save_document, solidworks_processes, get_com_member as read,
                                    close_owned_solidworks, creation_time)
    from scripts.sw_live_preview import _same_document
    from scripts.sw_inspection import configuration
    from scripts.sw_vision import windows
    require(solidworks_processes() == {} and not windows(), "Close other instances before this isolated test")
    require(args.only != "assembly" or args.assembly_case, "Missing --assembly-case")
    case = json.loads(args.assembly_case.read_text(encoding="utf-8")) if args.assembly_case else None
    version = json.loads((source / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
    times = {}
    evidence = []
    server._load_automation_modules()
    state = operation_mode.Preference(asked=True)
    token = operation_mode._current.set(state)
    sw = None
    folder = Path(tempfile.mkdtemp(prefix="sw-com-bench-")).resolve()
    owned = set()
    sources = {}

    def check_owner():
        require(info["started_by_cad_studio"] and read(sw, "GetProcessID") == pid
                and str(creation_time(pid)) == info["created_filetime"], "Lost test instance")

    def target():
        check_owner()
        require(_same_document(read(sw, "ActiveDoc"), model) and Path(read(model, "GetPathName")) == path,
                "Test document changed")
        return dict(path=str(path), process_id=pid, configuration=configuration(model),
                    update_stamp=read(model, "GetUpdateStamp"))

    async def measure(label, fn, *params):
        target()
        before = read(sw, "CommandInProgress")
        start = time.perf_counter()
        raw = fn(*params)
        if inspect.isawaitable(raw):
            raw = await raw
        ms = round(1000 * (time.perf_counter() - start), 2)
        require(read(sw, "CommandInProgress") == before, "Host flag not restored")
        target()
        data = json.loads(raw)
        require(data.get("status") not in ("error", "blocked", "failed", "fail"), data)
        times.setdefault(label, []).append(ms)
        print(label, ms, flush=True)
        return data

    async def plan(label, fn, cls, **payload):
        request = dict(target=target(), **payload)
        ready = await measure(label + "_preview", fn, cls(**request))
        require(ready["status"] == "ready", ready)
        result = await measure(label, fn, cls(**request, dry_run=False, plan_digest=ready["plan_digest"]))
        require(result["status"] == "ok" and result["verification"]["passed"], result)
        return result

    async def part():
        steps = [dict(op="sketch_and_extrude", alias=f"boss{i}", plane_name="Front Plane",
                      shape="circle", center_x_mm=x, center_y_mm=0., radius_mm=3.25, depth_mm=5+i,
                      fully_define=False) for i, x in enumerate((-12., 0., 12.))]
        result = await plan("extrude_3", server.sw_execute_plan, server.PlanInput, steps=steps)
        features = [r["result"] for r in result["steps"]]
        dims = [r["feature_dimensions"][0]["name"] for r in features]
        require(len(set(dims)) == 3, dims)
        changes = [dict(op="update_dimension", name=name, value_mm=i+8.) for i, name in enumerate(dims)]
        await plan("dimension_3", server.sw_execute_plan, server.PlanInput, steps=changes)
        listing = await measure("list_dimensions", server.solidworks_list_dimensions, server.SolidWorksDimensionListInput())
        values = {v["name"]: v["value_mm"] for v in listing["dimensions"]}
        require(all(values.get(d["name"]) == d["value_mm"] for d in changes), values)
        mass = await measure("mass", server.solidworks_mass_properties)
        volume = math.pi * 3.25**2 * 27
        require(abs(mass["volume_mm3"]-volume) < .001, mass)
        verify = await measure("verify_part", server.sw_verify_geometry, batch.Verification(
            target=target(), checks=dict(body_count=3, volume_mm3=volume, volume_tolerance_mm3=.001)))
        require(verify["status"] == "pass", verify)
        snap = await measure("snapshot", server.sw_model_snapshot, batch.Snapshot(
            process_id=pid, fields=["feature_health", "dimensions", "volume_mm3"]))
        report = snap["report"]
        require(snap.get("target") == target() and report["feature_count"] >= 3
                and abs(report["volume_mm3"] - volume) < .001, snap)
        evidence.append(dict(bodies=3, dimensions=[values[n] for n in dims], volume_mm3=mass["volume_mm3"]))

    def reopen():
        nonlocal model
        from scripts.sw_connect import open_document

        target()
        require(save_document(model, str(path)), "Cannot save test part")
        read(sw, "CloseDoc", read(model, "GetTitle"))
        check_owner()
        require(read(sw, "GetDocumentCount") == 0, "Unexpected open document")
        model = open_document(sw, str(path), silent=True, raise_on_error=True)
        target()

    async def profile():
        """Small concentric sleeve and controlled failures on a part with existing geometry."""
        from scripts import sw_part, sw_profile, sw_sketch_quality
        from scripts.sw_com import command_batch
        from scripts.sw_edit import iter_features
        from scripts.sw_review_tools.native import find_feature, sketch_info

        def ring(x, alias):
            return dict(op="sketch_and_extrude", alias=alias, shape="profile", depth_mm=7,
                        sketch_name=alias + "截面", feature_name=alias + "套筒",
                        profile=dict(entities=[dict(kind="circle", id="outer", center_mm=[x, 0], radius_mm=2.5),
                                               dict(kind="circle", id="inner", center_mm=[x, 0], radius_mm=1.05)],
                                     relations=[dict(kind="concentric", entities=["outer", "inner"])]))

        def tree():
            with command_batch(sw):
                return [(read(f, "GetID"), read(f, "Name")) for f in iter_features(model)]

        def flags():
            require(read(model, "GetActiveSketch2") is None, "Left in sketch mode")
            require(read(model.SketchManager, "AddToDB") is prior, "AddToDB not restored")

        prior = read(model.SketchManager, "AddToDB")
        volume = math.pi * (2.5 ** 2 - 1.05 ** 2) * 7
        checks = dict(body_count=1, volume_mm3=volume, volume_tolerance_mm3=1e-5, fully_defined=True)
        await plan("sleeve", server.sw_execute_plan, server.PlanInput, steps=[ring(0, "base")], checks=checks)
        flags()
        reopen()
        info = sketch_info(find_feature(model, "base截面"))
        require(info["state"] == "fully" and info["fix_count"] == 0, info)
        require(info["relations"].get("concentric") == 1 and info["relations"].get("diameter") == 2, info)
        require(sorted(d["value"] for d in info["dimensions"]) == [2.1, 5], info)
        before = tree()
        original = sw_part.sketch_circle

        def reject_inner(doc, x, y, radius):
            require(read(doc.SketchManager, "AddToDB") is True, "Circle snapping active")
            return original(doc, x, y, radius) if radius > .002 else None

        async def failure(module, name, expected, **fault):
            req = dict(target=target(), steps=[ring(15, "next")])
            ready = json.loads(await server.sw_execute_plan(server.PlanInput(**req)))
            require(ready["status"] == "ready", ready)
            with patch.object(module, name, **fault):
                result = json.loads(await server.sw_execute_plan(server.PlanInput(
                    **req, dry_run=False, plan_digest=ready["plan_digest"])))
            require(result["status"] == "error" and not result["retryable"], result)
            cleanup = result["steps"][0]["cleanup"]
            require(cleanup["status"] == "cleaned" and len(cleanup["removed"]) == expected, cleanup)
            flags()
            require(tree() == before, "Existing feature tree changed during cleanup")
            print(name, result["message"], cleanup, flush=True)

        await failure(sw_part, "sketch_circle", 1, side_effect=reject_inner)
        await failure(server, "extrude_boss", 1, return_value=None)
        await failure(sw_profile, "rename", 2, side_effect=RuntimeError("Test naming failure"))
        # Single-tool calls must also fail if requested full definition was rejected.
        target()
        single = ring(15, "other")
        single.pop("op")
        single.pop("alias")
        with patch.object(sw_sketch_quality, "fully_define_sketch", side_effect=RuntimeError("Test constraint failure")):
            failed = json.loads(server.solidworks_sketch_and_extrude(
                server.SolidWorksSketchOnPlaneInput(**single, fully_define=True)))
        require(failed["status"] == "error" and failed["cleanup"]["status"] == "cleaned", failed)
        flags()
        require(tree() == before, "Incomplete sketch left by single-tool call")
        verify = await measure("sleeve_verify", server.sw_verify_geometry, batch.Verification(
            target=target(), checks=checks))
        require(verify["status"] == "pass", verify)
        evidence.append(dict(cleanup_cases=4, diameters_mm=[2.1, 5], fully_defined=True,
                             volume_mm3=verify["verification"]["volume_mm3"]))

    async def parametric():
        """Use an intentionally open sketch for the edit case and a fully defined one for depth lookup."""
        from scripts.sw_review_tools.native import find_feature, sketch_info

        async def execute(label, *steps):
            return await plan(label, server.sw_execute_plan, server.PlanInput, steps=list(steps))

        def check_mm(name, expected):
            value = read(read(model, "Parameter", name), "SystemValue") * 1000
            require(abs(value - expected) < 1e-6, (name, value, expected))

        posts = dict(op="sketch_and_extrude", alias="posts", shape="profile", sketch_name="双柱截面",
                     feature_name="双柱主体", depth_mm=5, fully_define=False, profile=dict(
                         entities=[dict(kind="circle", id="a", center_mm=[-10, 0], radius_mm=3),
                                   dict(kind="circle", id="b", center_mm=[10, 1], radius_mm=3.5),
                                   dict(kind="line", id="guide", start_mm=[0, -10], end_mm=[3, 10], construction=True)],
                         relations=[dict(kind="equal", entities=["a", "b"]),
                                    dict(kind="vertical", entities=["guide"])]))
        equations = dict(op="set_equations", variables=[dict(name="壁厚", value_mm=4), dict(name="凸出量", value_mm=1)],
                         bindings=[dict(dimension="$posts.depth", expression='"壁厚" * 2 + "凸出量"')])
        result = await execute("profile", posts, equations)
        require(result["aliases"]["posts"] == "双柱主体", result)
        names = result["steps"][0]["result"]["relations"]["entities"]
        symmetric = dict(kind="symmetric", entities=[names["a"] + ".center", names["b"] + ".center", names["guide"]])
        await execute("existing", dict(op="sketch_relations", sketch_name="双柱截面", relations=[symmetric]))
        reopen()
        snapshot = await measure("equation_snapshot", server.sw_model_snapshot, batch.Snapshot(process_id=pid))
        report = snapshot["report"]
        states = report["global_states"]
        require(set(report["globals"]) == {"壁厚", "凸出量"}, report)
        require(sorted(name for group in states.values() for name in group) == report["globals"], states)
        if report["equation_warnings"]:
            warning = report["equation_warnings"][0]
            require(warning["lengths_verified"] and report["unused_globals"] is None, report)
            if warning["flagged"] == [1, 2]:
                require(states["enabled"] == ["壁厚"] and states["conflicting"] == ["凸出量"], states)
        print("globals", report["globals"], states, report["equation_warnings"], flush=True)
        info = sketch_info(find_feature(model, "双柱截面"))
        require(all(info["relations"].get(k) == 1 for k in ("equal_length", "symmetric", "vertical")), info)
        check_mm("D1@双柱主体", 9)
        changed = await execute("change", dict(op="set_equations", variables=[
            dict(name="壁厚", value_mm=6, replace=True)]))
        require(changed["steps"][0]["result"]["dependents"][0]["verified"], changed)
        check_mm("D1@双柱主体", 13)
        seat = dict(op="sketch_and_extrude", alias="seat", shape="circle", radius_mm=2,
                    center_x_mm=34, center_y_mm=7, depth_mm=5, feature_name="定位柱", sketch_name="定位柱截面")
        updated = dict(op="set_equations", bindings=[dict(dimension="$seat.depth", expression='"壁厚" + 0.5mm'),
                       dict(dimension="D1@双柱主体", expression='"壁厚" * 2 + 2mm', replace=True)])
        result = await execute("bind_two", seat, updated)
        quality = result["steps"][0]["result"]["sketch_quality"]
        require(quality["dimension_names"] and all(n.endswith("@定位柱截面") for n in quality["dimension_names"]), quality)
        reopen()
        require(sketch_info(find_feature(model, "定位柱截面"))["state"] == "fully", "Lost sketch definition")
        check_mm("D1@双柱主体", 14)
        check_mm("D1@定位柱", 6.5)
        evidence.append(dict(relations=info["relations"], depth_mm=[9, 13, 14], seat_depth_mm=6.5,
                             seat_fully_defined=True, reloads=2))

    async def assembly():
        rows = []
        for item in case["placements"]:
            src = Path(item["path"]).resolve(strict=True)
            require(src.is_file() and src.suffix.lower() == ".sldprt" and not str(src).startswith("\\\\"),
                    "Use local stand-alone part files")
            if src not in sources:
                dest = folder / f"part{len(sources)}.SLDPRT"
                require(not dest.exists(), "Unexpected existing fixture")
                shutil.copyfile(src, dest)
                owned.add(dest)
                sources[src] = dest
            rows.append(dict(item, path=str(sources[src])))
        from scripts import sw_batch_assembly
        original = sw_batch_assembly.read

        def timed_read(obj, name, *args, **kwargs):
            if name != "AddComponents3":
                return original(obj, name, *args, **kwargs)
            start = time.perf_counter()
            result = original(obj, name, *args, **kwargs)
            times.setdefault("insert_only", []).append(round(1000 * (time.perf_counter() - start), 2))
            return result

        with patch.object(sw_batch_assembly, "read", timed_read):
            result = await plan("place", server.sw_place_components, batch.PlacementBatch, placements=rows)
        actual = result["steps"][0]["placements"]
        require(len(actual) == len(rows) and all(r["passed"] for r in actual), actual)
        checks = batch.Checks(**case["checks"])
        for spec in checks.interfaces:
            spec.instance = result["aliases"][spec.instance]
            spec.board_instance = result["aliases"][spec.board_instance]
        request = batch.Verification(target=target(), checks=checks, geometry_scope=case.get("geometry_scope"))
        result = await measure("verify_pins", server.sw_verify_geometry, request)
        data = result["verification"]["assembly"]
        pins = [p for group in data["interfaces"] for p in group["pins"]]
        require(result["status"] == "pass" and pins and all(p["passed"] for p in pins), data)
        ms = sum(s["elapsed_ms"] for s in data["board_measurements"].values())
        times.setdefault("geometry_only", []).append(ms)
        evidence.append(dict(components=len(actual), max_position_mm=max(r["position_error_mm"] for r in actual),
                             max_rotation_deg=max(r["rotation_error_deg"] for r in actual),
                             pins=len(pins), max_radial_mm=max(p["radial_mm"] for p in pins)))

    async def run():
        nonlocal model, path
        scenarios = [("part", part, ".SLDPRT")]
        if args.only == "profile":
            scenarios = [("part", profile, ".SLDPRT")]
        elif args.only == "parametric":
            scenarios = [("part", parametric, ".SLDPRT")]
        elif case and args.only != "part":
            if args.only == "assembly":
                scenarios.clear()
            scenarios.append(("assembly", assembly, ".SLDASM"))
        for i in range(args.samples):
            for kind, fn, ext in scenarios:
                check_owner()
                require(read(sw, "GetDocumentCount") == 0, "Unexpected open document")
                path = folder / f"case{i}{ext}"
                model = new_document(sw, kind)
                require(not path.exists() and not read(model, "GetPathName")
                        and _same_document(read(sw, "ActiveDoc"), model), "Unexpected new document")
                require(save_document(model, str(path)), "Cannot save scratch model")
                owned.add(path)
                try:
                    await fn()
                    print("verified", evidence[-1], flush=True)
                finally:
                    target()
                    if not operation_mode.cad_slot.locked():
                        read(sw, "CloseDoc", read(model, "GetTitle"))
                    model = None

    model = path = None
    try:
        sw, doc, info = instance.connect(mode="isolated", version=args.year, visible_flag=True,
                                         explicit=True, wait_seconds=60, return_metadata=True)
        pid = info["process_id"]
        check_owner()
        require(doc is None, "New process has an active document")
        require(read(sw, "CommandInProgress") is False, "New process is busy")
        print("Benchmark", version, info["actual_revision"], pid, folder, flush=True)
        asyncio.run(run())
        print("RESULT", json.dumps(dict(plugin=version, revision=info["actual_revision"], samples_ms=times,
              median_ms={k: statistics.median(v) for k, v in times.items()}, evidence=evidence)), flush=True)
    finally:
        if state.binding:
            state.binding.release()
        operation_mode._current.reset(token)
        if sw is not None:
            check_owner()
            if not operation_mode.cad_slot.locked() and read(sw, "GetDocumentCount") == 0:
                require(close_owned_solidworks(sw, True, pid), "Test instance did not exit")
                sw = None
                for _ in range(120):
                    processes = solidworks_processes()
                    if processes is not None and pid not in processes:
                        for item in owned:
                            item.unlink(missing_ok=True)
                        break
                    time.sleep(.1)
        if list(folder.iterdir()):
            print("Inspect retained test files:", folder, flush=True)
        else:
            folder.rmdir()


if __name__ == "__main__":
    main()
