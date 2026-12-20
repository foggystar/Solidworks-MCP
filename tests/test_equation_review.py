"""Reproduce 2024 SP3.1 indexed flags and mixed dimension tables without COM."""
import math
import unittest
from types import SimpleNamespace as NS
if __package__:
    from .test_parametric import part
else:
    from test_parametric import part
from scripts import sw_equations as eq, sw_inspection as audit


def mixed():
    doc = part([('"总高" = 0.5 * "底厚" + "高度"', True, 9),
                ('"高度" = "内高"', True, 8), ('"底厚" = 2mm', True, 2),
                ('"内高" = 8mm', True, 8), ('"数量" = 2', True, 2),
                ('"D1@柱体" = "总高"', False, 9)])
    doc.GetEquationMgr.Disabled = bool
    doc.GetEquationMgr.Suppression = lambda i: False
    return doc


class Review(unittest.TestCase):
    def test_integer_and_angle_use_native_dimension_types(self):
        doc = part([('"角度"=8', True, 8), ('"D1@斜面"="角度"', False, 8),
                    ('"D2@阵列"=2', False, 2)])
        doc.GetEquationMgr.AngularEquationUnits = 1
        dims = {"D1@斜面": NS(GetType=1, FullName="D1@斜面@Part", SystemValue=math.radians(8)),
                "D2@阵列": NS(GetType=2, FullName="D2@阵列@Part", SystemValue=2)}
        doc.Parameter = dims.get
        self.assertEqual(eq.review(doc)["verified_count"], 3)
        doc.GetEquationMgr.AngularEquationUnits = 2
        self.assertEqual(eq.review(doc)["status"], "failed")

    def test_nonzero_total_never_repairs_echo(self):
        doc = mixed()
        doc.GetEquationMgr.GetDisabledEquationCount = 1
        _, names, states, unused, warnings = audit._parameters(doc)
        self.assertEqual(states["conflicting"], names)
        self.assertIsNone(unused)
        self.assertEqual(warnings[0]["code"], "SW_EQUATION_FLAGS_CONFLICT")

    def test_failed_inline_readback_never_deletes_the_source(self):
        from scripts import sw_equation_edit as edit
        from unittest.mock import Mock, patch
        doc = mixed()
        mgr = doc.GetEquationMgr
        mgr._oleobj_, mgr.Delete = Mock(), Mock()
        rows = eq._rows(mgr)
        changes = edit.plan(doc, rows, [edit.Action(op="inline_global", name="总高")])
        prepared = dict(changes=changes, table_digest=edit._fingerprint(rows), geometry={})
        with patch.object(edit, "_table", return_value=(mgr, rows)), self.assertRaisesRegex(RuntimeError, "table"):
            edit.apply(doc, prepared, lambda: None, {})
        mgr.Delete.assert_not_called()

    def test_cleanup_requires_explicit_order_and_preserves_value(self):
        from scripts import sw_equation_edit as edit
        doc = mixed()
        mgr = doc.GetEquationMgr
        rows = eq._rows(mgr)
        drop = edit.Action(op="delete_global", name="总高")
        with self.assertRaisesRegex(ValueError, "referenced"):
            edit.plan(doc, rows, [drop])
        actions = [edit.Action(op="unbind_dimension", name="D1@柱体"), drop]
        doc.Parameter("D1@柱体").DrivenState = 1
        changes = edit.plan(doc, rows, actions)
        self.assertEqual(changes[0]["preserve_mm"], 9)
        self.assertEqual(len(rows), 6)
        self.assertEqual(changes[1]["name"], "总高")

    def test_inline_rejects_shared_and_preserves_precedence(self):
        from scripts import sw_equation_edit as edit
        doc = mixed()
        rows = eq._rows(doc.GetEquationMgr)
        inline = edit.Action(op="inline_global", name="总高")
        result = edit.plan(doc, rows, [inline])
        self.assertEqual(result[0]["replacement"], '(0.5 * "底厚" + "高度")')
        rows["d1@柱体"]["expression"] = '"总高" + "总高"'
        with self.assertRaisesRegex(ValueError, "single"):
            edit.plan(doc, rows, [inline])

    def test_dependency_inventory(self):
        from scripts.sw_formula import inventory
        rows = inventory(audit._parameters(mixed())[0])["rows"]
        self.assertEqual(rows[0]["used_by"], ["D1@柱体"])
        self.assertEqual(rows[0]["dependencies"], ["底厚", "高度"])
        self.assertEqual(rows[4]["reference_count"], 0)

    def test_zero_count_vs_index_echo(self):
        doc = mixed()
        rows, names, states, unused, warnings = audit._parameters(doc)
        self.assertEqual(names, states["enabled"])
        self.assertTrue(rows[2]["raw_disabled"])
        self.assertFalse(rows[2]["disabled"])
        self.assertEqual(unused, ["数量"])
        self.assertTrue(warnings)

    def test_suppressed_never_enabled(self):
        doc = mixed()
        doc.GetEquationMgr.Suppression = lambda i: i == 4
        self.assertNotIn("数量", audit._parameters(doc)[2]["enabled"])

    def test_forward_alias_scalar_and_reverse_multiply(self):
        self.assertEqual(eq.terms('0.5 * "底厚"'), eq.terms('"底厚" * 0.5'))
        eq.confirm_lengths(mixed())

    def test_changed_alias_reaches_transitive_dimension(self):
        step = eq.EquationStep(op="set_equations", variables=[dict(name="内高", value_mm=10, replace=True)])
        data = eq.prepare(mixed(), step, set(), set())
        self.assertEqual({row["name"]: row["expected_mm"] for row in data["dependents"]},
                         {"高度": 10, "总高": 11, "D1@柱体": 11})

    def test_unsupported_independent_branch(self):
        doc = mixed()
        old = doc.GetEquationMgr.Equation
        doc.GetEquationMgr.Equation = lambda i: '"数量"=sin(2)' if i == 4 else old(i)
        report = eq.review(doc)
        self.assertEqual(report["verified_count"], 5)
        self.assertEqual(report["issues"][0]["index"], 4)
        self.assertEqual(report["issues"][0]["name"], "数量")
        self.assertEqual(report["status"], "incomplete")
        doc.Parameter("D1@柱体").SystemValue = .005
        self.assertEqual(eq.review(doc)["status"], "failed")

    def test_cycle_and_invalid_math(self):
        for expr in ('"总高"', '2mm / 0', '2mm * 3mm', '1 + 2mm', '__import__("os")'):
            doc = mixed()
            old = doc.GetEquationMgr.Equation
            doc.GetEquationMgr.Equation = lambda i: '"底厚"=' + expr if i == 2 else old(i)
            self.assertNotEqual(eq.review(doc)["status"], "passed")
