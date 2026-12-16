"""Offline regressions for SW 2024 batch insertion, PCB scoping and cancellation."""
import asyncio
import json
from pathlib import Path
import sys
import threading
from time import monotonic, sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import batch
import operation_mode
import server
import vision
from scripts import sw_batch_assembly as assembly
from scripts.sw_cancellation import OperationStopped, checkpoint, operation_budget
from scripts.sw_poses import Pose
from scripts.sw_review import collect_geometry_measurements


def cylinder(x, diameter=1.000002):
    return NS(GetSurface=NS(IsCylinder=True, CylinderParams=(x / 1000, 0, 0, 0, 0, 1, diameter / 2000)),
              FaceInSurfaceSense=True, GetArea=.000005, GetLoopCount=2, GetEdgeCount=2)


def board(bodies):
    return NS(GetType=1, GetBodies2=lambda *_: bodies, GetPartBox=lambda *_: (0, 0, 0, .1, .1, .0016),
              GetUpdateStamp=1, ConfigurationManager=NS(ActiveConfiguration=NS(Name="Default")))


class ScopeTests(unittest.TestCase):
    def test_flag_method_before_first_access_and_insert_once(self):
        rows = [dict(path=f"{part}.SLDPRT", root_pose=Pose().model_dump()) for part in ("PCB", "J", "J")]
        insert = Mock(return_value=[NS(GetPathName=row["path"], Name2=f"part-{i}") for i, row in enumerate(rows)])
        model = NS(AddComponents3=None)
        model._FlagAsMethod = Mock(side_effect=lambda name: setattr(model, name, insert))
        assembly.insert(model, rows)
        model._FlagAsMethod.assert_called_once_with("AddComponents3")
        insert.assert_called_once()
        paths, transforms, frames = insert.call_args.args
        self.assertEqual([len(arg.value) for arg in (paths, transforms, frames)], [3, 48, 3])
        self.assertEqual([row["instance"] for row in rows], ["part-0", "part-1", "part-2"])

    def test_filter_before_faces_and_before_detailed_cylinder_reads(self):
        forbidden = Mock(side_effect=AssertionError("skipped geometry accessed"))
        bodies = [NS(Name=str(i), GetFaces=forbidden) for i in range(753)]
        large = cylinder(0, 4)
        large.GetArea = forbidden
        bodies.insert(55, NS(Name="Board", GetFaces=[large, cylinder(4)]))
        scope = batch.GeometryScope(body_names=["Board"], expected_hole_diameters_mm=[1])
        result = collect_geometry_measurements(board(bodies), geometry_scope=scope)
        forbidden.assert_not_called()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["scope"]["total_bodies"], 754)
        self.assertEqual(result["scope"]["measured_bodies"], 1)
        self.assertEqual(result["scope"]["cylinders_filtered"], 1)
        self.assertEqual(result["scope"]["faces_scanned"], 2)
        self.assertEqual(result["cylindrical_faces"][0]["body_index"], 55)
        self.assertEqual(result["hole_groups"][0]["diameters_mm"], [1.000002])

    def test_default_scans_all_without_requiring_body_names(self):
        result = collect_geometry_measurements(board([NS(GetFaces=[cylinder(0)]), NS(GetFaces=[cylinder(2, 4)])]))
        self.assertEqual(len(result["hole_groups"]), 2)
        self.assertEqual(result["scope"]["measured_bodies"], 2)

    def test_missing_or_ambiguous_body_never_falls_back(self):
        scan = Mock()
        for names in (["Board", "Board"], ["board", "Chip"]):
            result = collect_geometry_measurements(board([NS(Name=n, GetFaces=scan) for n in names]),
                                                   geometry_scope=batch.GeometryScope(body_names=["Board"]))
            self.assertTrue(result["errors"])
            self.assertEqual(result["scope"]["measured_bodies"], 0)
        scan.assert_not_called()

    def test_reject_empty_or_invalid_scope_and_long_deadline(self):
        for data in ({}, {"body_names": [" "]}, {"body_names": ["PCB", "PCB"]},
                     {"expected_hole_diameters_mm": [False]}, {"expected_hole_diameters_mm": [-1]},
                     {"expected_hole_diameters_mm": [float("nan")]}):
            with self.assertRaises(ValidationError):
                batch.GeometryScope(**data)
        with self.assertRaises(ValidationError):
            server.SolidWorksHoleInspectionInput(timeout_seconds=240)
        with self.assertRaises(ValidationError):
            batch.Verification(target=dict(process_id=42, path="a", configuration="A", update_stamp=1),
                               geometry_scope=dict(body_names=["PCB"]))

    def test_two_connectors_reuse_board_and_detect_swapped_pins(self):
        get_faces = Mock(return_value=[cylinder(i * 2.54) for i in range(12)])
        doc = board([NS(Name="PCB", GetFaces=get_faces)])
        interfaces = []
        for name, start in (("CN3", 0), ("CN4", 6)):
            pins = [dict(pin=str(i), hole=f"{name}.{i}", seat_mm=[2.54*i, 0, 0], axis=[0, 0, 1],
                         hole_mm=[2.54*i, 0, 0], insertion_axis=[0, 0, 1], diameter_mm=1.)
                    for i in range(start, start+6)]
            interfaces.append(dict(instance=name, board_instance="Board", pins=pins,
                                   position_mm=.001, angle_deg=.1, seat_tolerance_mm=.001))
        checks = batch.Checks(interfaces=interfaces)
        scope = batch.GeometryScope(body_names=["PCB"], expected_hole_diameters_mm=[1])
        items = dict(CN3=1, CN4=2, Board=NS(ReferencedConfiguration="Default"))
        with patch.object(assembly, "components", return_value=items), \
             patch.object(assembly, "document", return_value=doc), patch.object(assembly, "transform", return_value=Pose()):
            result = assembly.verify_assembly(None, checks, scope)
            self.assertTrue(result["passed"])
            get_faces.assert_called_once()
            self.assertEqual(result["board_measurements"]["Board"]["hole_groups"], 12)
            for spec in checks.interfaces:
                a, b = spec.pins[:2]
                a.seat_mm, b.seat_mm = b.seat_mm, a.seat_mm
            bad = assembly.verify_assembly(None, checks, scope)
            self.assertFalse(bad["passed"])
            for row in bad["interfaces"]:
                self.assertEqual([i for i, p in enumerate(row["pins"]) if not p["passed"]], [0, 1])

    def test_cancel_mid_scan_propagates_out_of_error_collection(self):
        event = threading.Event()
        face = NS(GetSurface=lambda: event.set())
        skip = Mock()
        with operation_budget(monotonic()+10, event):
            with self.assertRaises(OperationStopped) as stopped:
                collect_geometry_measurements(board([NS(GetFaces=[face, NS(GetSurface=skip)])]))
        self.assertEqual(stopped.exception.code, "SW_GEOMETRY_CANCELLED")
        skip.assert_not_called()
        checkpoint()


class CancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_part_inspection_scopes_measurement_and_restores_read_mode(self):
        server._load_automation_modules()
        app = NS(CommandInProgress=False)
        def faces():
            self.assertTrue(app.CommandInProgress)
            return [cylinder(1)]
        doc = board([NS(Name="Substrate", GetFaces=faces)])
        with patch.object(server, "_active_part_required", return_value=(app, doc)), \
             patch.object(server, "_model_summary", return_value={}), patch("scripts.sw_camera.check_active"):
            for name, expected in [("Substrate", "ok"), ("Absent", "failed")]:
                params = server.SolidWorksHoleInspectionInput(
                    geometry_scope={"body_names": [name], "expected_hole_diameters_mm": [1.]},
                    expected_holes=[dict(id="P1", position_mm=[1, 0, 0], diameter_mm=1)])
                result = json.loads(await server.solidworks_inspect_hole_features(params))
                self.assertEqual(result["status"], expected, result)
                self.assertFalse(app.CommandInProgress)
                if name == "Absent":
                    self.assertIsNone(result["position_checks"])
                    self.assertIn("Absent", result["measurements"]["errors"][0])
                else:
                    self.assertEqual(result["position_checks"]["status"], "pass")

    async def test_part_inspection_cancellation_restores_original_host_flag(self):
        server._load_automation_modules()
        app, reading = NS(CommandInProgress=False), threading.Event()
        def scan():
            reading.set()
            until = monotonic() + 2
            while monotonic() < until:
                checkpoint()
                sleep(.005)
            raise AssertionError("Cancellation was not delivered")
        doc = board([NS(Name="PCB", GetFaces=scan)])
        with patch.object(server, "_active_part_required", return_value=(app, doc)):
            task = asyncio.create_task(server.solidworks_inspect_hole_features())
            self.assertTrue(await asyncio.to_thread(reading.wait, 1))
            self.assertTrue(app.CommandInProgress)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            for _ in range(100):
                if not operation_mode.cad_slot.locked():
                    break
                await asyncio.sleep(.01)
            self.assertFalse(app.CommandInProgress)
            self.assertFalse(operation_mode.cad_slot.locked())

    async def test_client_cancel_and_timeout_keep_slot_until_worker_cleanup(self):
        for cancel in (True, False):
            started, finish, stopped = threading.Event(), threading.Event(), threading.Event()
            def slow_read():
                started.set()
                try:
                    finish.wait(2)
                    checkpoint()
                except OperationStopped:
                    stopped.set()
                    raise
                return {"status": "ok"}

            async def run(operation):
                return await server._run_geometry(operation, NS(timeout_seconds=.15), server.ResponseFormat.JSON)

            task = asyncio.create_task(run(slow_read))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                with patch.object(vision.subprocess, "run", return_value=NS(returncode=0, stdout='{"windows":[]}')):
                    self.assertEqual((await vision.sw_windows())["windows"], [])
                if cancel:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    self.assertEqual(json.loads(await task)["error_code"], "SW_GEOMETRY_TIMEOUT")
                self.assertTrue(operation_mode.cad_slot.locked())
            finally:
                finish.set()
            self.assertTrue(await asyncio.to_thread(stopped.wait, 1))
            for _ in range(100):
                if not operation_mode.cad_slot.locked():
                    break
                await asyncio.sleep(.01)
            self.assertFalse(operation_mode.cad_slot.locked())
            self.assertEqual(json.loads(await run(lambda: {"status": "ok"}))["status"], "ok")
