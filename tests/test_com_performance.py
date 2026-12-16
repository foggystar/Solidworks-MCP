"""Offline checks for COM batching, request-local reuse and exact hole grouping."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import batch
import instance
import server
from scripts import sw_binding, sw_native_wire
from scripts.sw_cancellation import OperationStopped
from scripts.sw_com import CommandRestoreError, command_batch
from scripts.sw_connect import get_com_member, win32com_client
from scripts.sw_edit import list_dimensions, list_feature_dimensions
from scripts.sw_review import group_coaxial_hole_segments as group


class Host:
    def __init__(self, busy=False, stuck=False):
        self.busy = busy
        self.stuck = stuck
        self.reads = 0
        self.writes = []

    @property
    def CommandInProgress(self):
        self.reads += 1
        return self.busy

    @CommandInProgress.setter
    def CommandInProgress(self, value):
        self.writes.append(value)
        if not self.stuck or value:
            self.busy = value


@patch.dict(os.environ, SW_COM_BATCH="1")
class CommandTests(unittest.TestCase):
    def test_reentrant_cancellation_restores_once(self):
        sw = Host()
        with self.assertRaises(OperationStopped):
            with command_batch(sw), command_batch(sw):
                self.assertTrue(sw.busy)
                raise OperationStopped(timed_out=False)
        self.assertFalse(sw.busy)
        self.assertEqual(sw.writes, [True, False])
        self.assertEqual(sw.reads, 2)
        with command_batch(sw):
            self.assertTrue(sw.busy)

    def test_existing_command_optional_proxy_and_diagnostic_switch(self):
        sw = Host(busy=True)
        with command_batch(sw), command_batch(None), command_batch(NS()):
            self.assertTrue(sw.busy)
        self.assertEqual(sw.writes, [])
        with patch.dict(os.environ, SW_COM_BATCH="0"), command_batch(sw):
            self.assertEqual(sw.reads, 1)

    def test_resolve_once_and_restore_on_failure(self):
        sw = Host()
        model = object()
        resolve = Mock(return_value=(sw, model, "component"))

        def operation(app, doc, scope):
            self.assertTrue(app.busy)
            self.assertIs(doc, model)
            self.assertEqual(scope, "component")
            raise ValueError("failed write")

        with patch.object(server, "_run_locked", side_effect=lambda op, fmt: op()):
            with self.assertRaisesRegex(ValueError, "failed write"):
                server._run_active(operation, None, resolve, "part-1")
        resolve.assert_called_once_with("part-1")
        self.assertFalse(sw.busy)

    def test_vision_worker_timeout_restores_bound_host(self):
        for action in ("audit", "snapshot", "capture"):
            sw = Host()
            binding = NS(pid=123, info={}, application=Mock(return_value=sw))
            options = {}
            with patch.object(instance, "selected", return_value=binding), \
                    patch.object(sw_binding, "worker_reference", return_value=nullcontext("ref")):
                with self.assertRaises(TimeoutError):
                    with instance.vision_reference(action, options) as ref:
                        self.assertEqual((ref, options["process_id"]), ("ref", 123))
                        self.assertEqual(sw.busy, action != "capture")
                        raise TimeoutError
            self.assertFalse(sw.busy)

    def test_native_inspect_failure_restores_bound_host(self):
        sw = Host()
        path = str(Path.cwd() / "part.SLDPRT")
        sw.ActiveDoc = NS(GetPathName=path)
        sw.GetProcessID = 123

        def fail(payload):
            self.assertTrue(sw.busy)
            raise RuntimeError("worker failed")

        with patch.object(sw_binding, "worker_reference", return_value=nullcontext({})), \
                patch.object(sw_native_wire, "run_bridge", side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, "worker failed"):
                sw_native_wire.invoke_native(sw, path, "inspect", binding=NS(info={}))
        self.assertFalse(sw.busy)

    def test_failed_restore_reported_and_never_replayed(self):
        sw = Host(stuck=True)
        with self.assertRaises(CommandRestoreError) as caught:
            with command_batch(sw):
                pass
        payload = json.loads(server._tool_error(caught.exception))
        self.assertFalse(payload["retryable"])
        self.assertTrue(payload["changes_possible"])
        self.assertEqual(payload["error_code"], "SW_COM_RESTORE_FAILED")

    def test_restore_failure_preserves_step_evidence(self):
        target = NS(process_id=123, path=str(Path.cwd() / "part.SLDPRT"))
        result = dict(status="ok", steps=[dict(index=0, status="applied")])
        with patch.object(batch, "connect", return_value=(Host(stuck=True), object())), \
                patch.object(batch, "_run_bound", return_value=result) as run:
            out = batch.run(NS(target=target), None, None, None)
        run.assert_called_once()
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["steps"][0]["status"], "applied")
        self.assertTrue(out["changes_possible"])
        self.assertFalse(out["retryable"])


class ReadTests(unittest.TestCase):
    def test_dispatch_value_is_not_a_zero_argument_method(self):
        class Property(win32com_client.dynamic.CDispatch):
            def __init__(self):
                pass

            def __call__(self, index):
                return index

        obj = NS(ActiveDoc=Property(), GetType=lambda: 1)
        self.assertIs(get_com_member(obj, "ActiveDoc"), obj.ActiveDoc)
        self.assertEqual(get_com_member(obj, "ActiveDoc", 4), 4)
        self.assertEqual(get_com_member(obj, "GetType"), 1)

    def test_dimension_metadata_once_per_feature_and_fresh_value_after_write(self):
        a, b = [NS(GetNameForSelection=name) for name in ("D1@Base", "D2@Base")]
        feature = NS(Name=Mock(return_value="Base"), GetTypeName2=Mock(return_value="Extrusion"),
                     GetFirstDisplayDimension=a, GetNextDisplayDimension=lambda prev: b if prev is a else None,
                     GetNextFeature=None)
        param = NS(SystemValue=.01)
        model = NS(FirstFeature=Mock(return_value=feature), Parameter=lambda name: param)
        self.assertEqual(list_dimensions(model)["returned"], 2)
        feature.Name.assert_called_once()
        feature.GetTypeName2.assert_called_once()
        param.SystemValue = .02
        self.assertEqual(list_feature_dimensions(model, "Base", created_feature=feature)[1]["value_mm"], 20)
        model.FirstFeature.assert_called_once()
        stale = NS(Name="Base", GetFirstDisplayDimension=Mock(side_effect=RuntimeError("stale")))
        self.assertEqual(len(list_feature_dimensions(model, "Base", created_feature=stale)), 2)
        self.assertEqual(model.FirstFeature.call_count, 2)

    def test_preflight_reuses_only_identical_inputs_in_one_request(self):
        model = NS(GetType=1, FeatureByName=Mock(return_value=NS(GetTypeName2="RefPlane")))
        checks = NS(body_count=None, interfaces=[], interference=None, dimensions=[NS(name="D1")])
        steps = [NS(op="sketch_and_extrude", plane_name="Front Plane", alias=name) for name in ("a", "b")]
        params = NS(checks=checks, steps=steps + [NS(op="update_dimension", name="D1")])
        with patch.object(batch, "linear", side_effect=[1, 2]):
            for value in (1, 2):
                self.assertEqual(batch.prepare(None, model, params)[-1]["before_mm"], value)
        self.assertEqual(model.FeatureByName.call_count, 2)


class HoleIndexTests(unittest.TestCase):
    @staticmethod
    def segment(x, z=0, axis=(0, 0, 1), diameter=1):
        return dict(position_mm=[x, 0, z], axis=axis, diameter_mm=diameter)

    def test_boundary_opposite_axis_and_first_compatible_group(self):
        holes = [self.segment(.04), self.segment(-.04), self.segment(0, 2, (0, 0, -1), 2)]
        result = group(holes)
        self.assertEqual(result[0]["segments"], [holes[0], holes[2]])
        self.assertEqual(result[0]["feature_kind"], "compound")
        self.assertEqual(result[1]["segments"], holes[1:2])

    def test_mixed_axes_zero_and_exact_tolerance(self):
        holes = [self.segment(0), self.segment(1, axis=(1, 0, 0)),
                 self.segment(100, axis=(-1, 0, 0)), self.segment(.05), self.segment(0, 10)]
        self.assertEqual([g["segment_count"] for g in group(holes)], [3, 2])
        self.assertEqual([g["segment_count"] for g in group(holes, 0)], [2, 2, 1])

    def test_dense_board_does_not_scan_all_vertical_pairs(self):
        holes = [self.segment(i) for i in range(200)]
        with patch("scripts.sw_review._axis_distance_mm", return_value=0) as distance:
            self.assertEqual(len(group(holes)), 200)
        distance.assert_not_called()
