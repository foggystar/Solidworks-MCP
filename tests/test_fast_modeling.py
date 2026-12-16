"""Exercise the bundled skill through the MCP gateway without starting CAD."""
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import AsyncMock, patch

from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, TextContent

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "docs/skills/solidworks-fast-modeling"
sys.path.insert(0, str(ROOT / "mcp-server"))
sys.path.insert(0, str(SKILL / "scripts"))
import server
import batch
from document_identity import verify_bound_document
from fast_plan import FastPlan, Stopped
from operation_mode import sw_operation_mode


def example(name):
    text = (SKILL / "references" / f"{name}.md").read_text(encoding="utf-8")
    return json.loads(re.search(r"```json\s*(.*?)```", text, re.S)[1])


def reply(payload, *, error=False):
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload))], isError=error)


class FastModelingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.target = dict(path=str(ROOT / "sample.SLDPRT"), configuration="Default",
                           process_id=42, update_stamp=3)
        self.snapshot = dict(status="ok", target=self.target, report=dict(
            configuration="Default", update_stamp=3, errors=[], feature_health=[], sketch_state=[], dimensions={}))
        self.session = AsyncMock()
        self.client = self.make_client(self.session)
        self.plan = example("part")
        self.ops = [row["op"] for row in self.plan["steps"]]
        self.ready = dict(status="ready", target=self.target, operations=self.ops, dry_run=True,
                          plan_digest="a" * 64, preflight=[{} for _ in self.ops])

    def make_client(self, session):
        return FastPlan(session, pid=self.target["process_id"], path=self.target["path"],
                        configuration=self.target["configuration"])

    async def test_reference_plans_through_gateway(self):
        # The local stdio entry point registers this tool at startup.
        if server._gate.get_tool("sw_operation_mode") is None:
            server.mcp.add_tool(sw_operation_mode)
            self.addCleanup(server.mcp.remove_tool, "sw_operation_mode")
        calls = []

        def simulate(params, *_):
            verify_bound_document(params.target.process_id, params.target.path)
            calls.append(params)
            ops = [step.op for step in params.steps]
            return dict(status="ready", dry_run=True, target=params.target.model_dump(), operations=ops,
                        plan_digest="b" * 64, preflight=[{} for _ in ops])

        def offline(operation, response_format, **kwargs):
            return server._result(operation(), response_format)

        with patch.object(server, "_run_locked", offline), \
             patch.object(batch, "snapshot", return_value=self.snapshot), patch.object(batch, "run", simulate):
            async with create_connected_server_and_client_session(server.mcp) as session:
                sw = self.make_client(session)
                with self.assertRaises(Stopped) as notice:
                    await sw.call("sw_operation_mode", {})
                self.assertEqual(notice.exception.stage, "mode")
                await sw.call("sw_operation_mode", {"mode": "visible"})
                for name, ext in [("part", ".SLDPRT"), ("assembly", ".SLDASM")]:
                    self.target["path"] = str(ROOT / ("sample" + ext))
                    sw = self.make_client(session)
                    snapshot = await sw.snapshot()
                    pre = await sw.run(snapshot, example(name))
                    self.assertTrue(pre["dry_run"])
        self.assertEqual([type(p) for p in calls], [server.PlanInput, batch.PlacementBatch])
        self.assertTrue(all(p.dry_run for p in calls))

    async def test_only_reviewed_plan_submitted_once(self):
        result = dict(status="ok", plan_digest=self.ready["plan_digest"], verification={"passed": True},
                      steps=[dict(status="applied", op=op) for op in self.ops])
        self.session.call_tool.side_effect = [reply(self.ready), reply(result)]
        plan = deepcopy(self.plan)

        def review(pre):
            plan["steps"][0]["depth_mm"] = 99
            return pre == self.ready

        self.assertEqual(await self.client.run(self.snapshot, plan, review=review), result)
        preview, commit = [call.args[1] for call in self.session.call_tool.await_args_list]
        self.assertEqual(preview["arguments"]["params"], dict(self.plan, target=self.target, dry_run=True))
        self.assertEqual(commit["arguments"]["params"], dict(self.plan, target=self.target, dry_run=False,
                                                             plan_digest=self.ready["plan_digest"]))

    async def test_incomplete_snapshot_or_changed_identity_stops_before_preview(self):
        for changes in (dict(dimensions_truncated=True), dict(errors=["COM"]), dict(update_stamp=4)):
            bad = dict(self.snapshot, report=dict(self.snapshot["report"], **changes))
            with self.assertRaises(Stopped):
                await self.client.run(bad, self.plan)
        for changes in (dict(process_id=43), dict(path="other.SLDPRT"), dict(configuration="Other")):
            with self.assertRaises(Stopped):
                await self.client.run(dict(self.snapshot, target=dict(self.target, **changes)), self.plan)
        self.session.call_tool.assert_not_awaited()

    async def test_unreviewed_or_changed_preview_never_writes(self):
        for changes in (dict(plan_digest="bad"), dict(operations=[]), dict(preflight=[]),
                        dict(target=dict(self.target, update_stamp=4)), {}):
            self.session.call_tool.reset_mock()
            self.session.call_tool.return_value = reply(dict(self.ready, **changes))
            with self.assertRaises(Stopped):
                await self.client.run(self.snapshot, self.plan, review=lambda _: bool(changes))
            self.session.call_tool.assert_awaited_once()

    async def test_failure_evidence_survives_gateway_without_replay(self):
        for result in (dict(status="error", steps=[{"cleanup": {"status": "cleaned"}}], skipped=[1]),
                       dict(status="ok", plan_digest=self.ready["plan_digest"], verification={"passed": False})):
            self.session.call_tool.reset_mock()
            self.session.call_tool.side_effect = [
                reply(self.ready), reply(result, error=result["status"] == "error")]
            with self.assertRaises(Stopped) as stopped:
                await self.client.run(self.snapshot, self.plan, review=lambda pre: pre == self.ready)
            self.assertEqual(stopped.exception.data, result)
            self.assertEqual(self.session.call_tool.await_count, 2)
