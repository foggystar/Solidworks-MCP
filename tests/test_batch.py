"""Offline MCP 1.3 tests. No CAD activation, file writes, or saves."""
import math
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import server
import batch
import policy
from gate import execution_result
from mcp.types import CallToolResult, TextContent
from scripts import sw_batch_assembly as assembly, sw_diagnostics, sw_native_wire
from scripts.sw_poses import Interface, Placement, Pose, verify_pins
from scripts.sw_review_tools import files

PATH = str(Path.cwd() / "test.SLDPRT")
TARGET = dict(path=PATH, process_id=10, configuration="Default", update_stamp=7)
RX = ((1, 0, 0), (0, 0, -1), (0, 1, 0))
RZ = ((0, -1, 0), (1, 0, 0), (0, 0, 1))


def component(name, pose=Pose()):
    return NS(Name2=name, GetSuppression2=2, Transform2=NS(ArrayData=pose.sw_data()),
              GetPathName=PATH, ReferencedConfiguration="Default", IsFixed=False, GetMates=None)


class GeometryTests(unittest.TestCase):
    def test_rotation_layout_and_unit_conversion(self):
        pose = Pose(rotation=RZ, translation_mm=(1, 2, 3))
        self.assertEqual(pose.sw_data(), (0, 1, 0, -1, 0, 0, 0, 0, 1, .001, .002, .003, 1, 0, 0, 0))
        self.assertEqual(Pose.from_sw(pose.sw_data()).point((2, 0, 0)), (1, 4, 3))
        self.assertEqual(pose.inverse().compose(pose), Pose())

    def test_reject_wrong_mathpoint_direction(self):
        pose = Pose(rotation=RZ)
        sw = NS(GetMathUtility=NS(CreatePoint=lambda p: NS(
            MultiplyTransform=lambda t: NS(ArrayData=p.value))))
        with patch.object(assembly, "create_math_transform", return_value=object()):
            with self.assertRaisesRegex(ValueError, "MathPoint"):
                assembly.checked_transform(sw, pose)

    def test_interference_only_writes_changed_options_and_preserves_save_flag(self):
        class Manager:
            TreatSubAssembliesAsComponents = False
            TreatCoincidenceAsInterference = False
            IgnoreHiddenBodies = False
            ShowIgnoredInterferences = True
            IncludeMultibodyPartInterferences = False
            GetInterferences = ()
            GetInterferenceCount = 0
            Done = Mock()

            def __setattr__(self, key, value):
                writes.append((key, value))
                super().__setattr__(key, value)

        writes = []
        doc = NS(ClearSelection2=Mock(), InterferenceDetectionManager=Manager(),
                 GetSaveFlag=True, GetUpdateStamp=143)
        result = assembly.inspect_interference(doc)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(writes, [])
        self.assertFalse(result["document_state"]["save_flag_changed"])
        result = assembly.inspect_interference(doc, treat_coincidence_as_interference=True)
        self.assertEqual(result["changed_options"], ["treat_coincidence_as_interference"])
        self.assertEqual(writes, [("TreatCoincidenceAsInterference", True),
                                  ("TreatCoincidenceAsInterference", False)])
        writes.clear()
        Manager.IgnoreHiddenBodies = True
        result = assembly.inspect_interference(doc, mode="current_settings")
        self.assertTrue(result["options"]["ignore_hidden_bodies"])
        self.assertEqual(writes, [])

    def test_interference_restores_settings_even_on_error(self):
        manager = NS(TreatSubAssembliesAsComponents=True, TreatCoincidenceAsInterference=True,
                     IgnoreHiddenBodies=True, ShowIgnoredInterferences=False,
                     IncludeMultibodyPartInterferences=True, Done=Mock(),
                     GetInterferences=Mock(side_effect=RuntimeError("interrupted")))
        doc = NS(ClearSelection2=Mock(), InterferenceDetectionManager=manager)
        before = vars(manager).copy()
        doc.GetSaveFlag = Mock(side_effect=[False, True])
        result = assembly.inspect_interference(doc)
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(result["document_state"]["save_flag_changed"])
        self.assertIsNone(result["document_state"]["update_stamp_changed"])
        self.assertEqual(vars(manager), before)
        manager.Done.assert_called_once()

    def test_invalid_rotations(self):
        for r in [((1, 0, 0), (0, -1, 0), (0, 0, 1)),
                  ((1, 0, 0), (0, 2, 0), (0, 0, 1))]:
            with self.assertRaises(ValidationError):
                Pose(rotation=r)
        with self.assertRaises(ValidationError):
            Pose(translation_mm=(0, math.nan, 1))
        with self.assertRaises(ValueError):
            Pose.from_sw([0]*16)

    def test_named_frames_with_mounting_offset(self):
        pcb = Pose(rotation=RX, translation_mm=(10, 25, 46))
        anchor = Pose(rotation=RZ, translation_mm=(2, 3, 4))
        target = Pose(translation_mm=(5, 6, 7))
        move = Placement(instance="J1", source_frame="seat", target=dict(instance="pcb", frame="foot"),
                         offset=Pose(translation_mm=(0, 0, 1)))
        with patch.object(assembly, "frame", side_effect=[target, anchor]):
            actual = assembly.pose_for(move, {"pcb": component("pcb", pcb), "J1": component("J1")})
        self.assertEqual(actual.compose(anchor), pcb.compose(target).compose(move.offset))

    def test_frames_and_absolute_pose_cannot_mix(self):
        with self.assertRaises(ValidationError):
            Placement(instance="J1", root_pose=Pose(), source_frame=Pose())

    def test_two_rows_of_six_reversal_and_seat(self):
        groups, used = [], set()
        for i in range(2):
            pins = []
            for k in range(6):
                x = (k - 2.5)*2.54
                center = (x, i*20, 0)
                groups.append(dict(position_mm=(x, i*20, 3), axis=(0, 0, -1), diameters_mm=[1]))
                pins.append(dict(pin=str(k+1), hole=f"P{i}-{k}", seat_mm=(x, 0, 0),
                                 axis=(0, 0, 1), hole_mm=center, insertion_axis=(0, 0, 1), diameter_mm=1))
            spec = Interface(instance=f"J{i}", board_instance="PCB", pins=pins, position_mm=.01,
                             angle_deg=.1, seat_tolerance_mm=.02)
            good = Pose(translation_mm=(0, i*20, 0))
            self.assertTrue(verify_pins(spec, good, groups, used)["passed"])
            reversed_pose = good.compose(Pose(rotation=RZ)).compose(Pose(rotation=RZ))
            report = verify_pins(spec, reversed_pose, groups, set())
            self.assertFalse(report["passed"])
            self.assertAlmostEqual(report["pins"][0]["radial_mm"], 12.7)
            self.assertFalse(verify_pins(spec, good, groups, used)["passed"])
            self.assertFalse(verify_pins(spec, good, groups+groups, set())["passed"])
            self.assertFalse(verify_pins(spec, good.compose(Pose(translation_mm=(0, 0, 1))), groups, set())["passed"])
            self.assertFalse(verify_pins(spec, good.compose(Pose(rotation=RX)), groups, set())["passed"])
        self.assertEqual(len(used), 12)

    def test_fixed_and_mated_instances_blocked(self):
        c = component("J1")
        with patch.object(assembly, "components", return_value={"J1": c}):
            for c.IsFixed, c.GetMates in [(True, None), (False, (1,))]:
                with self.assertRaisesRegex(ValueError, "fixed or mated"):
                    assembly.prepare(None, None, [Placement(instance="J1", root_pose=Pose())])

    def test_component_drift_after_solver(self):
        items = {"J1": component("J1"), "pcb": component("pcb")}
        p = Placement(instance="J1", root_pose=Pose(rotation=RZ))
        with patch.object(assembly, "components", return_value=items), patch.object(assembly, "checked_transform"):
            prepared = assembly.prepare(None, None, [p])
            row = dict(placements=prepared["placements"])
            self.assertFalse(assembly.check_placement(None, prepared, row, .01, .01))
            self.assertEqual(row["unexpected_components"], ["J1"])
            items["J1"] = component("J1", p.root_pose)
            self.assertTrue(assembly.check_placement(None, prepared, row, .01, .01))
            items["pcb"] = component("pcb", Pose(translation_mm=(1, 0, 0)))
            self.assertFalse(assembly.check_placement(None, prepared, row, .01, .01))
            self.assertEqual(row["unexpected_components"], ["pcb"])

    def test_add_components_single_call_and_readback(self):
        items = [component("J1"), component("J2")]
        asm = NS(AddComponents3=Mock(return_value=items))
        rows = [dict(path=PATH, root_pose=Pose(rotation=r).model_dump()) for r in [RX, RZ]]
        assembly.insert(asm, rows)
        asm.AddComponents3.assert_called_once()
        self.assertEqual(len(asm.AddComponents3.call_args.args[1].value), 32)
        self.assertEqual([r["instance"] for r in rows], ["J1", "J2"])


class PolicyTests(unittest.TestCase):
    def test_interference_policy(self):
        self.assertTrue(policy.supports_document_identity("solidworks_interference_check"))
        self.assertEqual(policy.classify("solidworks_interference_check")[0], policy.Effect.WRITE)
        for enabled, effect in [(True, policy.Effect.WRITE), (False, policy.Effect.READ)]:
            args = {"params": {"checks": {"interference": enabled}}}
            self.assertEqual(policy.classify("sw_verify_geometry", args)[0], effect)

    def test_effects(self):
        params = dict(steps=[dict(op="update_dimension")])
        for dry, effect in [(True, policy.Effect.READ), (False, policy.Effect.WRITE), ("false", policy.Effect.WRITE)]:
            self.assertEqual(policy.classify("sw_execute_plan", dict(params=dict(params, dry_run=dry)))[0], effect)
        self.assertTrue(policy.supports_document_identity("sw_execute_plan"))
        params["steps"].append(dict(op="save"))
        self.assertEqual(policy.classify("sw_execute_plan", dict(params=params))[0], policy.Effect.UNKNOWN)

    def test_structured_and_text_errors(self):
        error = TextContent(type="text", text='{"status":"error"}')
        for result in [[error], ([error], {"result": error.text}), {"status": "blocked"},
                       CallToolResult(content=[error])]:
            self.assertTrue(execution_result(result).isError)
        result = {"status": "failed", "measurements": []}
        self.assertIs(result, execution_result(result))

    def test_discovery_and_schemas(self):
        for query, name in [("批量建模", "sw_execute_plan"), ("模型快照", "sw_model_snapshot"),
                            ("旋转矩阵", "sw_place_components"), ("几何验收", "sw_verify_geometry")]:
            self.assertEqual(server._gate.search(query)[0]["name"], name)
            self.assertIn("params", server._gate.describe(name)["inputSchema"]["properties"])

    def test_no_unknown_operations_or_hidden_save(self):
        for step in [dict(op="save"), dict(op="update_dimension", name="D", value_mm=5, save=True),
                     dict(op="sketch_and_extrude", shape="circle", depth_mm=2, alias="f")]:
            with self.assertRaises(ValidationError):
                server.PlanInput(target=TARGET, steps=[step])


class ChannelTests(unittest.TestCase):
    def test_native_fallback_only_on_inspect_for_same_doc(self):
        sw = NS(GetProcessID=10, ActiveDoc=NS(GetPathName=PATH))
        with patch.object(sw_native_wire, "run_bridge", side_effect=RuntimeError("Requested pro\ncess unavailable")), \
             patch.object(sw_diagnostics, "inspect_bound_document", return_value="fallback") as fallback:
            self.assertEqual(sw_native_wire.invoke_native(sw, PATH, "inspect"), "fallback")
            with self.assertRaises(RuntimeError):
                sw_native_wire.invoke_native(sw, PATH, "build")
            with self.assertRaises(ValueError):
                sw_native_wire.invoke_native(sw, PATH+"2", "inspect")
            fallback.assert_called_once()

    def test_probe_mismatches_are_not_reported_as_success(self):
        with patch.object(sw_diagnostics, "solidworks_processes", return_value={10: 2024, 11: 2024}), \
             patch.object(sw_diagnostics, "_main", return_value={"process_id": 11}), \
             patch.object(sw_diagnostics, "_vision", return_value={"process_id": 10}), \
             patch.object(sw_diagnostics, "run_bridge", side_effect=RuntimeError("unavailable")):
            self.assertIn("reason", sw_diagnostics.probe_channels())
            data = sw_diagnostics.probe_channels(10)
            self.assertEqual(data["vision"]["status"], "ok")
            self.assertEqual(data["main"]["status"], "unavailable")
            self.assertEqual(data["native"]["status"], "unavailable")
            self.assertFalse(data["dispatch_attempted"])


class SnapshotTests(unittest.TestCase):
    def test_collect_requested_metrics_once(self):
        def inspect(model, visit):
            visit(None, "seed", "Boss")
            return dict(status="review", errors=[], sketches=[], features=[], feature_issues=[])
        doc = NS(GetType=1, GetUpdateStamp=1)
        with patch.object(files, "configuration", return_value="Default"), \
             patch.object(files, "inspect_model", side_effect=inspect) as scan, \
             patch.object(files, "dimensions", return_value=[dict(name=f"D{k}", owner="seed") for k in (1, 2)]), \
             patch("scripts.sw_measure.collect_mass_properties", return_value=dict(
                 material=None, material_assigned=False, errors=[], mass_g=1, volume_mm3=1000)) as mass:
            data = files.snapshot(doc, fields=["dimensions", "volume_mm3", "mass_g"], dimension_limit=1)
            self.assertEqual(data["status"], "partial")
            self.assertTrue(data["requested"]["dimensions_truncated"])
            self.assertEqual(data["requested"]["mass_g"], 1)
            self.assertEqual(data["requested"]["volume_mm3"], 1000)
            mass.assert_called_once()
            scan.assert_called_once()

    def test_stamp_change_stops_collection(self):
        doc = NS(GetType=1, GetUpdateStamp=Mock(side_effect=[1, 2]))
        with patch.object(files, "configuration", return_value="Default"), \
             patch.object(files, "inspect_model", return_value=dict(errors=[])):
            with self.assertRaises(files.StopReview):
                files.snapshot(doc)
