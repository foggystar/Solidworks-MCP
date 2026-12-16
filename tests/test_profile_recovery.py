"""Offline coverage for small profile creation, ownership checks and equation audit."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from scripts import sw_inspection, sw_profile
from scripts.sw_cancellation import OperationStopped
from scripts.sw_step_cleanup import PendingExtrusion


class CircleTests(unittest.TestCase):
    def test_circle_disables_snap_only_during_creation(self):
        model = NS(SketchManager=NS(AddToDB=False))
        profile = sw_profile.Profile(entities=[
            dict(kind="circle", id="small", center_mm=[0, 0], radius_mm=1.05),
            dict(kind="line", id="line", start_mm=[0, 0], end_mm=[1, 1])])
        model.GetActiveSketch2 = NS()

        def circle(doc, x, y, r):
            self.assertIs(doc.SketchManager.AddToDB, True)
            self.assertAlmostEqual(r, .00105)
            return NS(GetName="Circle1")

        def line(doc, *args):
            self.assertIs(doc.SketchManager.AddToDB, False)
            return NS(GetName="Line1")

        with patch("scripts.sw_part.sketch_circle", side_effect=circle), \
                patch("scripts.sw_part.sketch_line", side_effect=line), \
                patch.object(sw_profile, "_apply", return_value={}):
            sw_profile.draw_profile(model, profile)
        self.assertIs(model.SketchManager.AddToDB, False)

    def test_exception_cancellation_and_existing_command_restore_prior(self):
        item = sw_profile.Circle(kind="circle", id="s", center_mm=[0, 0], radius_mm=1)
        for prior in (True, False):
            for exc in (ValueError("failed"), OperationStopped(timed_out=False)):
                model = NS(SketchManager=NS(AddToDB=prior))
                with patch("scripts.sw_part.sketch_circle", side_effect=exc), self.assertRaises(type(exc)):
                    sw_profile._circle_without_snap(model, item)
                self.assertIs(model.SketchManager.AddToDB, prior)

    def test_failed_restore_detected(self):
        class Manager:
            value = False

            @property
            def AddToDB(self):
                return self.value

            @AddToDB.setter
            def AddToDB(self, value):
                self.value = True

        item = sw_profile.Circle(kind="circle", id="s", center_mm=[0, 0], radius_mm=1)
        with patch("scripts.sw_part.sketch_circle"), self.assertRaisesRegex(RuntimeError, "restore"):
            sw_profile._circle_without_snap(NS(SketchManager=Manager()), item)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.anchor = NS(Name="old", GetID=1)
        self.sketch = NS(Name="new", GetID=2, GetTypeName2="ProfileFeature", GetChildren=(),
                         Select2=Mock(return_value=True))
        self.stack = [self.anchor]
        self.selection = NS(GetSelectedObjectCount2=lambda mark: 1,
                            GetSelectedObject6=lambda i, mark: self.stack[-1])
        self.delete = Mock(side_effect=lambda flags: self.stack.pop() is not None)
        self.guard = Mock()
        self.model = NS(GetFeatureCount=lambda: len(self.stack), FeatureByPositionReverse=lambda i: self.stack[-1-i],
                        GetActiveSketch2=None, ClearSelection2=Mock(), SelectionManager=self.selection,
                        Extension=NS(DeleteSelection2=self.delete), EditRebuild3=Mock(return_value=True))
        self.pending = PendingExtrusion(self.model, self.guard)
        self.pending.begin()
        self.stack.append(self.sketch)
        self.model.GetActiveSketch2 = NS(Name="new")
        self.pending.track_sketch("new")
        self.model.GetActiveSketch2 = None

    def add_boss(self):
        boss = NS(Name="boss", GetID=3, GetChildren=(), Select2=Mock(return_value=True))
        self.sketch.GetChildren = [boss]
        self.stack.append(boss)
        self.pending.track_extrusion(boss)
        return boss

    def test_renamed_feature_and_sketch_removed_leaf_first(self):
        boss = self.add_boss()
        self.sketch.Name = "renamed"
        boss.Name = "updated"

        def remove(flags):
            self.assertEqual(flags, 0)
            self.stack.pop()
            self.sketch.GetChildren = ()
            return True

        self.delete.side_effect = remove
        result = self.pending.cleanup()
        self.assertEqual(result["status"], "cleaned")
        self.assertEqual([item["id"] for item in result["removed"]], [3, 2])
        self.assertEqual(self.stack, [self.anchor])

    def test_not_deleted_when_sw_already_discarded_empty_sketch(self):
        self.stack.pop()
        self.assertEqual(self.pending.cleanup()["status"], "already_absent")
        self.delete.assert_not_called()

    def test_never_delete_prior_feature_same_name_or_changed_tail(self):
        for index in (0, 1):
            original = self.stack[index]
            self.stack[index] = NS(GetID=44, Name=original.Name)
            self.assertEqual(self.pending.cleanup()["status"], "skipped")
            self.stack[index] = original
        self.stack.append(NS(GetID=6))
        self.assertEqual(self.pending.cleanup()["status"], "skipped")
        self.delete.assert_not_called()

    def test_unknown_children_and_unexpected_selection_block_delete(self):
        self.sketch.GetChildren = [NS(GetID=4)]
        self.assertEqual(self.pending.cleanup()["status"], "skipped")
        self.sketch.GetChildren = ()
        self.selection.GetSelectedObject6 = lambda *args: self.anchor
        self.assertEqual(self.pending.cleanup()["status"], "skipped")
        self.delete.assert_not_called()

    def test_lost_target_after_selection_blocks_delete(self):
        self.sketch.Select2.side_effect = lambda *args: setattr(self.guard, "side_effect", ValueError("switched")) or True
        self.assertEqual(self.pending.cleanup()["status"], "skipped")
        self.delete.assert_not_called()

    def test_partial_failure_does_not_retry(self):
        self.add_boss()
        # The old dependency survives despite a successful delete response.
        result = self.pending.cleanup()
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["removed"][0]["id"], 3)
        self.delete.assert_called_once_with(0)


class VariableTests(unittest.TestCase):
    def audit(self, count, flags):
        equations = ['"底板厚度" = 2mm', '"间隙" = 1mm', '"D1@底板" = "底板厚度" + "间隙"']
        mgr = NS(GetCount=3, Equation=equations.__getitem__, Disabled=flags.__getitem__,
                 GetDisabledEquationCount=count, GlobalVariable=lambda i: i < 2)
        return sw_inspection._parameters(NS(GetEquationMgr=mgr))

    def test_conflicting_second_global_stays_in_inventory(self):
        rows, names, states, unused, warnings = self.audit(0, [False, True, True])
        self.assertEqual(names, ["底板厚度", "间隙"])
        self.assertEqual(states["enabled"], ["底板厚度"])
        self.assertEqual(states["conflicting"], ["间隙"])
        self.assertTrue(rows[1]["disabled"])
        self.assertEqual(rows[1]["state"], "conflicting")
        self.assertIsNone(unused)
        self.assertEqual(warnings[0]["flagged"], [1, 2])

    def test_genuinely_disabled_variable_is_declared_but_not_enabled(self):
        _, names, states, unused, warnings = self.audit(1, [False, True, False])
        self.assertEqual(len(names), 2)
        self.assertEqual(states["disabled"], ["间隙"])
        self.assertEqual(states["enabled"], ["底板厚度"])
        self.assertEqual(unused, [])
        self.assertFalse(warnings)

    def test_unknown_flag_is_never_promoted_to_enabled(self):
        _, names, states, unused, warnings = self.audit(0, [False, None, False])
        self.assertEqual(len(names), 2)
        self.assertEqual(states["unknown"], ["间隙"])
        self.assertIsNone(unused)
        self.assertFalse(warnings[0]["lengths_verified"])

    def test_nonzero_mismatch_does_not_guess_which_row_is_disabled(self):
        _, names, states, unused, warnings = self.audit(1, [False, True, True])
        self.assertEqual(states["conflicting"], names)
        self.assertFalse(states["enabled"])
        self.assertIsNone(unused)
        self.assertFalse(warnings[0]["lengths_verified"])
