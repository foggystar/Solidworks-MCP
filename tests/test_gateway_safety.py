"""Exercise public tool entry points and the real one-shot approval ledger, without CAD."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from mcp.server.fastmcp.exceptions import ToolError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import server
from approval import ApprovalLedger
from gate import ToolGate
from scripts import headless_cad_writer as writer, headless_occt_service as occt
from scripts import sw_review
from scripts.output_paths import child_path


class ToolSafety(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        self.source = self.root / "input.json"

    def test_recover_without_running_application(self):
        with patch.object(server, "selected_binding", return_value=None), \
             patch("scripts.sw_connect.solidworks_processes", return_value={}):
            result = json.loads(server.solidworks_recover())
            self.assertEqual(result["status"], "error")
            self.assertNotIn(result.get("error_type"), ("NameError", "AttributeError"))

    def test_artifact_chunk_and_missing_id(self):
        params = server.ArtifactReadInput(artifact_id="mcp-" + "0"*32 + "-1")
        with patch.object(server, "_artifact_access") as access:
            read = access.return_value.read
            read.return_value = (self.source, b"abc", {"next_offset": None})
            self.assertEqual(json.loads(server.cadstudio_read_artifact(params))["data"], "YWJj")
            read.side_effect = ValueError("not issued")
            self.assertEqual(json.loads(server.cadstudio_read_artifact(params))["status"], "error")

    def test_validate_before_com_imports(self):
        with patch.dict(server.__dict__):
            server.__dict__.pop("load_design_spec", None)
            result = server.design_spec_validate(server.DesignSpecValidateInput(spec_path=str(self.source)))
            self.assertEqual(json.loads(result)["errors"][0]["code"], "SPEC_FILE_MISSING")

    def test_output_names_stay_inside_selected_directory(self):
        for name in ("../other", r"..\other", "C:other", "NUL", "a:stream"):
            with self.subTest(name=name):
                self.source.write_text(json.dumps({"documentId": name, "features": []}), encoding="utf-8")
                result = writer.export_headless(self.source, self.out, ["json"])
                self.assertEqual(result["status"], "failed")
                self.assertFalse(result["artifacts"])
                with self.assertRaises(ValueError):
                    occt._versioned_target(self.out, name, "step", True)
                with self.assertRaises(ValueError):
                    server._drawing_report_path(self.out, name)
        self.assertFalse((self.root / "other.cadstudio.json").exists())

    def test_preview_names_are_validated_before_com(self):
        with patch.object(sw_review, "save_preview") as save:
            for name, views in [("../other", ["top"]), ("safe", ["top", "../other"])]:
                with self.assertRaises(ValueError):
                    sw_review.save_review_previews(None, self.out, name, views)
            save.assert_not_called()

    def test_versioned_outputs_keep_chinese_names(self):
        self.out.mkdir()
        path = self.out / "支撑板.step"
        path.write_text("existing")
        self.assertEqual(writer._versioned_target(self.out, "支撑板", "step").name, "支撑板_v2.step")

    def test_reject_redirected_preview_directory(self):
        self.out.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        if sys.platform == "win32":
            # Junctions exercise Windows path resolution without symlink privileges.
            import _winapi
            try:
                _winapi.CreateJunction(str(outside), str(self.out / "previews"))
            except PermissionError:
                self.skipTest("Windows sandbox does not allow creating directory junctions")
        else:
            (self.out / "previews").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            child_path(self.out, "previews")

    def test_ocp_tools_do_not_run_in_mcp_process(self):
        self.source.write_text("{}", encoding="utf-8")
        for tool, schema, backend in (
            (server.cadstudio_create_ocp_loft, server.CadStudioOcpLoftInput,
             "scripts.advanced_geometry_ocp.execute_ocp_loft"),
            (server.cadstudio_create_ocp_surface, server.CadStudioOcpSurfaceInput,
             "scripts.advanced_surface_ocp.execute_advanced_surface"),
        ):
            with self.subTest(tool=tool.__name__), patch(backend, return_value={"status":"blocked"}) as local:
                result = json.loads(tool(schema(input_path=str(self.source), output_dir=str(self.out))))
                local.assert_not_called()
                self.assertEqual(result["status"], "blocked")
                self.assertIn("invalid_request", result["error_code"])


class BatchApproval(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_exact_bound_plan_can_consume_one_grant(self):
        for tool in ("sw_execute_plan", "sw_place_components"):
            with self.subTest(tool=tool), TemporaryDirectory() as root:
                ledger = ApprovalLedger(root)
                manager = Mock(call_tool=AsyncMock(return_value="done"))
                gate = ToolGate(manager, approval_mode="server", ledger=ledger)
                doc = dict(process_id=7, path=str(Path(root) / "model.SLDPRT"))
                args = {"params": dict(dry_run=False, target=dict(doc, configuration="A", update_stamp=1),
                                       plan_digest="a"*64)}
                if tool == "sw_execute_plan":
                    args["params"]["steps"] = [dict(op="update_dimension", name="D1@A", value_mm=8)]
                else:
                    args["params"]["placements"] = [dict(instance="A-1")]
                async def call(target=doc):
                    return await gate.call_tool(tool, args, document_target=target)
                with self.assertRaises(ToolError):
                    await call()
                ledger.approve(ledger.pending()[0]["id"])
                with self.assertRaises(ToolError):
                    await call(dict(doc, process_id=8))
                with patch.dict(args["params"], plan_digest="b"*64), self.assertRaises(ToolError):
                    await call()
                self.assertEqual(await call(), "done")
                with self.assertRaises(ToolError):
                    await call()
                manager.call_tool.assert_awaited_once()
