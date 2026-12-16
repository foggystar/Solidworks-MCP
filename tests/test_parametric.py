"""Native modelling plan contract, without opening a CAD session."""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import batch
import policy
import server
from scripts import sw_equations as eq, sw_profile as profile
from scripts.sw_cancellation import OperationStopped


TARGET = dict(process_id=11, path=str(Path.cwd() / "part.SLDPRT"), configuration="Default", update_stamp=1)
BOSS = dict(op="sketch_and_extrude", alias="boss", feature_name="柱体", sketch_name="截面", radius_mm=3, depth_mm=5)
BIND = dict(op="set_equations", variables=[dict(name="壁厚", value_mm=4)],
            bindings=[dict(dimension="$boss.depth", expression='"壁厚" * 2 + 1mm')])


def part(rows=()):
    table = NS(GetCount=len(rows), GetDisabledEquationCount=0, LinkToFile=False,
               Equation=lambda i: rows[i][0], GlobalVariable=lambda i: rows[i][1],
               Value=lambda i: rows[i][2], Add2=Mock(return_value=0), EvaluateAll=Mock())
    dim = NS(FullName="D1@柱体@Part", SystemValue=.009, GetType=0, DrivenState=2)
    return NS(GetType=1, GetConfigurationCount=1, GetUserPreferenceIntegerValue=lambda n: 0,
              FeatureByName=lambda n: NS(GetTypeName2="RefPlane") if "Plane" in n else None,
              Parameter=lambda n: dim if n == "D1@柱体" else None, GetEquationMgr=table)


class Contracts(unittest.TestCase):
    def test_search_and_policy_in_both_modes(self):
        for query in ("全局变量", "方程式", "草图几何关系", "特征命名"):
            self.assertEqual(server._gate.search(query)[0]["name"], "sw_execute_plan")
        for op in ("set_equations", "sketch_relations"):
            for dry, expected in [(True, policy.Effect.READ), (False, policy.Effect.WRITE)]:
                args = dict(params=dict(steps=[dict(op=op)], dry_run=dry))
                self.assertEqual(policy.classify("sw_execute_plan", args)[0], expected)
        self.assertIn("set_equations", str(server.PlanInput.model_json_schema()))

    def test_names_independent_and_conflicts_rejected_before_write(self):
        plan = server.PlanInput(target=TARGET, steps=[BOSS, BIND])
        model = part()
        prepared = batch.prepare(None, model, plan)
        self.assertEqual(prepared[0], dict(alias="boss", feature_name="柱体", sketch_name="截面"))
        self.assertEqual(prepared[1]["changes"][1]["expected_mm"], 9)
        model.GetEquationMgr.Add2.assert_not_called()
        model.FeatureByName = lambda n: NS(GetTypeName2="RefPlane")
        with self.assertRaisesRegex(ValueError, "already used"):
            batch.prepare(None, model, plan)
        for name in ("", "柱体", "bad@name", "path/part"):
            with self.assertRaises(ValidationError):
                server.ExtrudeStep(**dict(BOSS, sketch_name=name))

    def test_cross_step_conflicts(self):
        second = dict(BOSS, alias="next", sketch_name="新截面", feature_name="截面")
        for steps in ([BOSS, second], [BIND, BOSS], [BIND]):
            with self.assertRaises(ValueError):
                batch.prepare(None, part(), server.PlanInput(target=TARGET, steps=steps))

    def test_failed_name_write_is_visible(self):
        with self.assertRaisesRegex(RuntimeError, "rejected"):
            profile.rename(type("Feature", (), {"Name": property(lambda _: "old", lambda _, v: None)})(), "new")


class Equations(unittest.TestCase):
    def test_formula_is_a_length_not_code(self):
        self.assertAlmostEqual(eq._value('"壁厚" * 2 - "间隙" + 0.25mm', {"壁厚": 2, "间隙": .5}), 3.75)
        for expr in ('"X" + 1', '"X" = 3mm', '"X" + "D1@A"', '"X" * "X"', '1mm', '"X" + 2mm\n"Y"',
                     'eval("X")', '"X" / 0', '"X" * 0'):
            with self.subTest(expr=expr), self.assertRaises(ValidationError):
                eq.Binding(dimension="D1@A", expression=expr)
        for expr in ('"unknown"', '"X" - 5mm'):
            with self.assertRaises(ValueError):
                eq._value(expr, {"X": 2})

    def test_reject_unsafe_scope_and_accidental_replace(self):
        step = eq.EquationStep(**BIND)
        for scenario in ("multiple", "units", "linked", "disabled", "exists"):
            model = part([('"壁厚"=4mm', True, 4)] if scenario == "exists" else [])
            if scenario == "multiple":
                model.GetConfigurationCount = 2
            if scenario == "units":
                model.GetUserPreferenceIntegerValue = lambda _: 3
            if scenario == "linked":
                model.GetEquationMgr.LinkToFile = True
            if scenario == "disabled":
                model.GetEquationMgr.GetDisabledEquationCount = 1
            with self.subTest(scenario=scenario), self.assertRaises(ValueError):
                eq.prepare(model, step, {"boss"}, set())
            model.GetEquationMgr.Add2.assert_not_called()

    def test_instant3d_only_binds_actual_feature_depth(self):
        created = {"boss": dict(feature_name="柱体", feature_dimensions=[dict(name="D1@截面"), dict(name="D1@柱体")])}
        model = part()
        prepared = eq.prepare(model, eq.EquationStep(**BIND), {"boss"}, set())
        result = {}
        eq.apply(model, prepared, created, lambda: None, result)
        self.assertEqual(model.GetEquationMgr.Add2.call_count, 2)
        model.GetEquationMgr.Add2.assert_called_with(-1, '"D1@柱体" = "壁厚" * 2 + 1mm', False)
        model.GetEquationMgr.EvaluateAll.assert_called_once()
        created["boss"]["feature_dimensions"].append(dict(name="D2@柱体"))
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            eq.apply(model, prepared, created, lambda: None, {})

    def test_verify_rejects_unchanged_native_dimension(self):
        rows = [('"壁厚"=4mm', True, 4), ('"D1@柱体" = "壁厚" * 2 + 1mm', False, 9)]
        step = eq.EquationStep(op="set_equations", variables=[dict(name="壁厚", value_mm=6, replace=True)])
        preview = eq.prepare(part(rows), step, set(), set())
        self.assertEqual(preview["dependents"][0]["expected_mm"], 13)
        changed = part([('"壁厚"=6mm', True, 6), (rows[1][0], False, 13)])
        data = dict(equations=preview["changes"], dependents=preview["dependents"])
        with self.assertRaisesRegex(RuntimeError, "Unexpected solved"):
            eq.verify(changed, data)
        changed.Parameter("D1@柱体").SystemValue = .013
        eq.verify(changed, data)
        self.assertTrue(data["dependents"][0]["verified"])

    def test_conflicting_flags_cannot_hide_unverified_dimensions(self):
        model = part([('"壁厚"=4mm', True, 4), ('"D1@柱体" = "壁厚" * 2 + 1mm', False, 9)])
        eq.confirm_lengths(model)
        model.Parameter("D1@柱体").SystemValue = .002
        with self.assertRaisesRegex(ValueError, "disagree"):
            eq.confirm_lengths(model)

    def test_cancellation_before_second_equation_keeps_evidence(self):
        model = part()
        prepared = eq.prepare(model, eq.EquationStep(**BIND), {"boss"}, set())
        created = {"boss": dict(feature_name="柱体", feature_dimensions=[dict(name="D1@柱体")])}
        result = {}
        with self.assertRaises(OperationStopped):
            eq.apply(model, prepared, created, Mock(side_effect=[None, OperationStopped(timed_out=False)]), result)
        self.assertEqual(len(result["equations"]), 1)
        model.GetEquationMgr.EvaluateAll.assert_not_called()


class SketchRelations(unittest.TestCase):
    def test_missing_ids_duplicate_reversed_and_invalid_types(self):
        entities = [dict(kind="circle", id=name, center_mm=[i, 0], radius_mm=1) for i, name in enumerate("ab")]
        invalid = [("concentric", ["a", "missing"]), ("parallel", ["a", "b"]),
                   ("symmetric", ["a", "b", "b"]), ("coincident", ["a.start", "b"])]
        for kind, refs in invalid:
            with self.assertRaises(ValidationError):
                profile.Profile(entities=entities, relations=[dict(kind=kind, entities=refs)])
        with self.assertRaises(ValidationError):
            profile.Profile(entities=entities, relations=[dict(kind="equal", entities=list(s)) for s in ("ab", "ba")])

    def test_inferred_relation_not_readded_and_wrong_target_fails_verification(self):
        line = NS(GetType=0, GetID=(0, 1))
        relation = NS(GetRelationType=5, GetEntities=[line])
        manager = NS(GetRelations=lambda _: [relation], AddRelation=Mock())
        sketch = NS(GetConstrainedStatus=2, RelationManager=manager)
        evidence = profile._apply(sketch, {"guide": line}, [profile.Relation(kind="vertical", entities=["guide"])])
        manager.AddRelation.assert_not_called()
        self.assertEqual(len(evidence["retained"]), 1)
        relation.GetEntities = [NS(GetType=1, GetID=(0, 1))]
        with patch("scripts.sw_review_tools.native.find_feature", return_value=NS(GetSpecificFeature2=sketch)):
            with self.assertRaisesRegex(RuntimeError, "references changed"):
                profile.verify_sketch(None, "截面", evidence)

    def test_edit_exits_sketch_even_on_solver_failure(self):
        feature = NS(Select2=lambda *args: True)
        active = NS(Name="截面")
        model = NS(GetActiveSketch2=None, ClearSelection2=Mock(), SketchManager=NS(InsertSketch=Mock()))
        model.EditSketch = lambda: setattr(model, "GetActiveSketch2", active)
        with patch.object(profile, "prepare_relations", return_value={}), \
                patch.object(profile, "_existing", return_value=(feature, active, {})), \
                patch.object(profile, "_apply", side_effect=RuntimeError("solver")):
            with self.assertRaisesRegex(RuntimeError, "solver"):
                profile.edit_relations(model, NS(sketch_name="截面", relations=[]), {})
        model.SketchManager.InsertSketch.assert_called_once_with(True)
