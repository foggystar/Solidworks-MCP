"""Plan lifecycle tests with simulated COM documents."""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import server
import batch
from scripts import sw_batch_assembly as assembly
from scripts.sw_poses import Pose


class PlanTests(unittest.TestCase):
    def setUp(self):
        path = str(Path.cwd() / "plan.SLDPRT")
        self.target = dict(path=path, process_id=10, configuration="Default", update_stamp=3)
        self.parameters = {n: NS(GetType=0, SystemValue=.003) for n in ["D1@A", "D2@A", "D3@A"]}
        self.model = NS(GetPathName=path, GetUpdateStamp=3, GetType=1, GetActiveSketch2=None, IsOpenedReadOnly=False,
                        ConfigurationManager=NS(ActiveConfiguration=NS(Name="Default")),
                        SelectionManager=NS(GetSelectedObjectCount2=lambda mark: 0),
                        Parameter=self.parameters.get, EditRebuild3=Mock(return_value=True),
                        FeatureByName=lambda n: NS(Name=n, GetTypeName2="RefPlane"), ClearSelection2=Mock())
        self.sw = NS(ActiveDoc=self.model, GetProcessID=10)
        def mock(name, **kwargs):
            p = patch(name, **kwargs)
            self.addCleanup(p.stop)
            return p.start()
        mock("scripts.sw_camera._same_document", side_effect=lambda a, b: a is b)
        self.attach = mock("scripts.sw_vision._attach", return_value=self.sw)
        self.inspect = mock("scripts.sw_inspection.inspect_model", return_value=dict(
            feature_count=5, sketches=[], feature_issues=[], needs_rebuild=0, errors=[]))
        def update(doc, name, value, **kwargs):
            self.assertFalse(kwargs["rebuild"])
            self.assertFalse(kwargs["save"])
            self.parameters[name].SystemValue = value / 1000
            return dict(success=True)
        self.update = mock("scripts.sw_document_data.update_dimension_mm", side_effect=update)
        self.extrude = Mock(return_value=dict(status="ok", fully_defined=True, feature_name="Boss-1"))
        self.pattern = Mock(return_value=dict(status="ok", feature_name="Linear-1"))
        self.fix = Mock()
        self.steps = [dict(op="update_dimension", name=name, value_mm=6) for name in self.parameters]

    def run_plan(self, **opts):
        plan = server.PlanInput(target=self.target, steps=self.steps, **opts)
        return batch.run(plan, self.extrude, self.pattern, self.fix)

    def execute(self, **opts):
        digest = self.run_plan(**opts)["plan_digest"]
        self.update.assert_not_called()
        self.model.EditRebuild3.assert_not_called()
        self.model.ClearSelection2.assert_not_called()
        self.attach.reset_mock()
        return self.run_plan(**opts, dry_run=False, plan_digest=digest)

    def test_single_attach_rebuild_and_readback(self):
        result = self.execute()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["verification"]["dimensions"]), 3)
        self.assertEqual(self.update.call_count, 3)
        self.model.EditRebuild3.assert_called_once()
        self.attach.assert_called_once_with(10)

    def test_applied_is_not_a_retry_when_independent_check_is_incomplete(self):
        self.inspect.return_value["equation_review"] = {"status": "incomplete", "issues": [{"index": 3}]}
        result = self.execute()
        self.assertEqual(result["status"], "applied_with_warnings")
        self.assertEqual(result["execution"]["status"], "success")
        self.assertEqual(result["rebuild"]["status"], "success")
        self.assertFalse(result["retryable"])
        self.assertFalse(result["verification"]["passed"])

    def test_existing_and_new_issues_are_separate(self):
        old = {"name": "old", "error_code": 1}
        new = {"name": "new", "error_code": 2}
        self.inspect.return_value["feature_issues"] = [old]
        self.model.EditRebuild3.side_effect = lambda: self.inspect.return_value.update(feature_issues=[old,new]) or True
        result = self.execute()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["verification"]["issues"]["new"], [new])
        self.assertEqual(result["execution"]["status"], "success")
        self.assertFalse(result["retryable"])

    def test_check_after_rebuild_overrides_setter_success(self):
        self.model.EditRebuild3.side_effect = lambda: setattr(self.parameters["D1@A"], "SystemValue", .1) or True
        result = self.execute()
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["verification"]["dimensions"][0]["passed"])

    def test_rejected_rebuild_does_not_erase_completed_writes(self):
        self.model.EditRebuild3.return_value = False
        result = self.execute()
        self.assertEqual(result["stage"], "rebuild")
        self.assertEqual(result["execution"], {"status": "success", "model_changed": True})
        self.assertEqual(result["rebuild"]["status"], "failed")
        self.assertTrue(result["steps"][-1]["write_completed"])
        self.assertFalse(result["retryable"])

    def test_pending_rebuild_after_edit_forces_once(self):
        self.model.Extension = NS(NeedsRebuild2=1)
        self.model.ForceRebuild3 = Mock(return_value=True)
        result = self.execute()
        self.assertEqual(result["rebuild"]["method"], "ForceRebuild3")
        self.model.ForceRebuild3.assert_called_once_with(False)

    def test_old_unrelated_feature_warning_does_not_invite_replay(self):
        prior = {"name": "OldBoss", "error_code": 11}
        self.inspect.return_value["feature_issues"] = [prior]
        result = self.execute()
        self.assertEqual(result["status"], "applied_with_warnings")
        self.assertEqual(result["verification"]["issues"]["existing"], [prior])
        self.assertFalse(result["retryable"])

    def test_modified_plan_or_state_never_runs(self):
        digest = self.run_plan()["plan_digest"]
        self.steps[1]["value_mm"] = 90
        with self.assertRaisesRegex(ValueError, "changed"):
            self.run_plan(dry_run=False, plan_digest=digest)
        self.model.GetUpdateStamp = 4
        with self.assertRaisesRegex(RuntimeError, "Stale"):
            self.run_plan()
        self.model.ConfigurationManager.ActiveConfiguration.Name = "Wrong"
        with self.assertRaisesRegex(RuntimeError, "Configuration"):
            self.run_plan()
        self.update.assert_not_called()

    def test_partial_failure_no_replay(self):
        self.update.side_effect = [dict(success=True), RuntimeError("interrupted")]
        result = self.execute()
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["steps"][1]["status"], "uncertain")
        self.assertEqual(result["skipped"], [2])
        self.assertFalse(result["retryable"])
        self.assertEqual(self.update.call_count, 2)
        self.model.EditRebuild3.assert_not_called()

    def test_switch_document_stops_batch_and_does_not_clear_other_selection(self):
        def switch(*args, **kwargs):
            self.sw.ActiveDoc = NS()
            return dict(success=True)
        self.update.side_effect = switch
        result = self.execute()
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["skipped"], [1, 2])
        self.model.ClearSelection2.assert_not_called()

    def test_feature_alias_and_dependency_rebuild(self):
        self.steps = [dict(op="sketch_and_extrude", alias="boss", shape="circle", radius_mm=4, depth_mm=8),
                      dict(op="pattern", alias="row", feature_name="$boss", count=3, spacing_mm=10)]
        self.assertEqual(self.execute()["status"], "ok")
        self.assertEqual(self.model.EditRebuild3.call_count, 2)
        self.assertEqual(self.pattern.call_args.args[1].feature_name, "Boss-1")
        self.steps.reverse()
        with self.assertRaisesRegex(ValueError, "forward"):
            self.run_plan()

    def test_read_only_verification(self):
        params = batch.Verification(target=self.target, checks=dict(dimensions=[
            dict(name="D1@A", value_mm=5, tolerance_mm=.1)]))
        result = batch.run(params, self.extrude, self.pattern, self.fix)
        self.assertEqual(result["status"], "failed")
        self.model.EditRebuild3.assert_not_called()
        self.model.ClearSelection2.assert_not_called()

    def test_read_only_and_angular_dimensions_blocked(self):
        self.model.IsOpenedReadOnly = True
        with self.assertRaisesRegex(ValueError, "read-only"):
            self.run_plan()
        self.model.IsOpenedReadOnly = False
        self.parameters["D2@A"].GetType = 1
        with self.assertRaisesRegex(ValueError, "linear"):
            self.run_plan()
        self.update.assert_not_called()

    def test_selected_geometry_blocks_write_before_preflight(self):
        self.model.SelectionManager.GetSelectedObjectCount2 = lambda mark: 2
        with self.assertRaisesRegex(ValueError, "selection"):
            self.run_plan()

    def test_root_component_and_in_context_edit_are_distinct(self):
        self.model.GetType = 2
        self.model.GetComponents = lambda top: ()
        self.model.GetEditTargetComponent = NS(Name2="Root")
        self.model.GetEditTarget = self.model
        self.assertEqual(assembly.components(self.model), {})
        for other in (None, NS()):
            self.model.GetEditTarget = other
            with self.assertRaises(ValueError):
                assembly.components(self.model)

    def test_verify_current_assembly_reports_dirty_without_rejecting_it(self):
        self.target["path"] = self.model.GetPathName = str(Path.cwd() / "assembly.SLDASM")
        self.model.GetType = 2
        self.model.FirstFeature = None
        self.model.GetEditTarget = self.model
        self.model.GetEditTargetComponent = NS(Name2="Root")
        self.model.GetComponents = lambda top: ()
        self.model.GetSaveFlag = False
        self.model.InterferenceDetectionManager = NS(
            TreatSubAssembliesAsComponents=True, TreatCoincidenceAsInterference=False,
            IgnoreHiddenBodies=True, ShowIgnoredInterferences=True,
            IncludeMultibodyPartInterferences=False, GetInterferences=(), GetInterferenceCount=0,
            Done=lambda: setattr(self.model, "GetSaveFlag", True))
        params = batch.Verification(target=self.target, checks=dict(
            interference=True, interference_mode="current_settings"))
        result = batch.run(params, None, None, None)
        self.assertEqual(result["status"], "pass")
        clash = result["verification"]["assembly"]["interference"]
        self.assertEqual(clash["mode"], "current_settings")
        self.assertTrue(clash["options"]["ignore_hidden_bodies"])
        self.assertTrue(clash["document_state"]["save_flag_changed"])
        self.assertFalse(clash["document_state"]["update_stamp_changed"])
        self.assertTrue(self.model.GetSaveFlag)
        self.model.EditRebuild3.assert_not_called()

    def test_assembly_pose_and_solver_drift(self):
        pose = Pose(translation_mm=(4, 3, 2))
        self.target["path"] = self.model.GetPathName = str(Path.cwd() / "assembly.SLDASM")
        self.model.GetType = 2
        self.model.GetEditTarget = self.model
        self.model.FirstFeature = None
        self.model.GetEditTargetComponent = NS(Name2="Root")
        comp = NS(GetSuppression2=2, GetMates=None, Name2="J1-1", IsFixed=False,
                  ReferencedConfiguration="Default", GetPathName="J1.SLDPRT",
                  Transform2=NS(ArrayData=Pose().sw_data()))
        comp.SetTransformAndSolve2 = lambda transform: setattr(comp, "Transform2", transform) or True
        self.model.GetComponents = lambda top: (comp,)
        data = dict(target=self.target, placements=[dict(instance="J1-1", root_pose=pose)])
        def place(**options):
            return batch.run(batch.PlacementBatch(**data, **options), None, None, self.fix)
        with patch.object(assembly, "checked_transform", return_value=NS(ArrayData=pose.sw_data())):
            digest = place()["plan_digest"]
            applied = place(dry_run=False, plan_digest=digest)
            self.assertEqual(applied["status"], "ok", applied)
            self.model.EditRebuild3.side_effect = lambda: setattr(comp.Transform2, "ArrayData", Pose().sw_data()) or True
            result = place(dry_run=False, plan_digest=place()["plan_digest"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["steps"][0]["unexpected_components"], ["J1-1"])
            self.assertFalse(result["verification"]["passed"])
