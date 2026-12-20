import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import policy
from approval import ApprovalLedger
from gate import ToolGate
from mcp.server.fastmcp.exceptions import ToolError
from scripts import sw_connect, sw_measure


class Safety(unittest.IsolatedAsyncioTestCase):
    async def test_default_close_grant_is_one_shot_and_pid_bound(self):
        with TemporaryDirectory() as root:
            ledger = ApprovalLedger(root)
            manager = Mock(call_tool=AsyncMock(return_value="ok"))
            gate = ToolGate(manager, approval_mode="server", ledger=ledger)
            doc = dict(process_id=7, path=str(Path(root) / "part.SLDPRT"))

            async def close(target):
                return await gate.call_tool("solidworks_close_documents", {}, document_target=target)

            with self.assertRaises(ToolError):
                await close(doc)
            ledger.approve(ledger.pending()[0]["id"])
            with self.assertRaises(ToolError):
                await close(dict(doc, process_id=8))
            self.assertEqual(await close(doc), "ok")
            with self.assertRaises(ToolError):
                await close(doc)
            manager.call_tool.assert_awaited_once()

    def test_open_preserves_warning_bits_and_reused_state(self):
        app, model = Mock(), object()
        app.GetOpenDocumentByName.return_value = None
        app.OpenDoc6.return_value = (model, 0, 34)
        with TemporaryDirectory() as root, patch.object(sw_connect, "count_top_level_documents", return_value=0), \
                patch.object(sw_connect, "pythoncom", NS(VT_BYREF=1, VT_I4=2)), \
                patch.object(sw_connect, "VARIANT", lambda _, value: NS(value=value)):
            path = Path(root) / "test.SLDASM"
            path.touch()
            load = {}
            self.assertIs(sw_connect.open_document(app, str(path), diagnostics=load), model)
            self.assertTrue(load["needs_regen"])
            self.assertIn("NeedsRegen", load["warning_labels"])
            self.assertEqual(load["warnings"], 34)
            app.GetOpenDocumentByName.return_value = model
            reused = {}
            sw_connect.open_document(app, str(path), diagnostics=reused)
            self.assertIsNone(reused["warnings"])
            self.assertTrue(reused["reused"])
            app.OpenDoc6.assert_called_once()

    async def test_single_target_cannot_close_all(self):
        manager = Mock(call_tool=AsyncMock(return_value="ok"))
        gate = ToolGate(manager, approval_mode="task")
        doc = dict(process_id=7, path=str(Path.cwd() / "one.SLDPRT"))
        for name in ("solidworks_close_documents", "solidworks_save_document", "solidworks_delete_feature",
                     "solidworks_activate_configuration", "sw_execute_plan"):
            self.assertTrue(policy.supports_document_identity(name))
        with self.assertRaises(ToolError):
            await gate.call_tool("solidworks_close_documents", {"params":{"close_all": True}}, document_target=doc)
        manager.call_tool.assert_not_awaited()
        self.assertEqual(await gate.call_tool("solidworks_close_documents", {}, document_target=doc), "ok")

    def test_maximum_precision_and_status(self):
        values = [0, 0, .002, 1e-6, .0006, .007] + [0]*6
        ext = NS(GetMassProperties2=Mock(return_value=(values, 0)))
        model = NS(Extension=ext, MaterialIdName="steel")
        data = sw_measure.collect_mass_properties(model, accuracy="maximum")
        self.assertEqual(data["volume_mm3"], 1000)
        self.assertEqual(data["mass_g"], 7)
        self.assertEqual(data["center_of_mass_mm"], [0,0,2])
        self.assertEqual(ext.GetMassProperties2.call_args.args[0], 2)
        self.assertRaises(ValueError, sw_measure.collect_mass_properties, model, accuracy="native_3")
        ext.GetMassProperties2.return_value = (values + [3.0], 0)
        self.assertEqual(sw_measure.collect_mass_properties(model, accuracy="native_3")["native_accuracy"], 3)
        ext.GetMassProperties2.return_value = (values, 1)
        self.assertRaises(ValueError, sw_measure.collect_mass_properties, model, accuracy="maximum")

    def test_cleanup_and_benchmark_approval(self):
        for op in ("unbind_dimension", "delete_equation", "delete_global", "inline_global",
                   "simplify_equations", "benchmark_sketch", "rollback_feature_tree"):
            for dry in (True, False):
                effect = policy.classify("sw_execute_plan", {"params":dict(steps=[dict(op=op)],dry_run=dry)})[0]
                self.assertEqual(effect, policy.Effect.READ if dry else policy.Effect.DESTRUCTIVE
                                 if op in ("unbind_dimension","delete_equation","delete_global","inline_global","simplify_equations")
                                 else policy.Effect.WRITE)
