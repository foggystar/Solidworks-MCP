"""Real stdio protocol tests without starting SolidWorks."""
import asyncio
import json
from pathlib import Path
import sys

from mcp import ClientSession, types
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]


def server(entry="vision.py"):
    args = [str(ROOT / "mcp-server" / entry)]
    if entry == "vision.py":
        args.append("--controls")
    return StdioServerParameters(command=sys.executable, args=args,
                                 env={"SW_MCP_DISCOVERY": "search"})


def test_concurrent_prompt_once_explicit_switch_and_separate_conversations():
    async def run():
        questions = []

        async def answer(ctx, form):
            questions.append(form)
            await asyncio.sleep(.05)
            return types.ElicitResult(action="accept", content={"visible": False})

        async with stdio_client(server()) as streams, ClientSession(*streams, elicitation_callback=answer) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            assert len(names) == 15 and not questions

            async def mode(chat, **args):
                result = await s.call_tool("sw_operation_mode", args, meta={"conversationId": chat})
                assert not result.isError, result.content
                return result.structuredContent["mode"]

            assert await asyncio.gather(mode("one"), mode("one")) == ["background", "background"]
            assert len(questions) == 1
            assert questions[0].requestedSchema["properties"]["visible"]["default"] is True
            blocked = await s.call_tool("sw_show_feature", {}, meta={"conversationId": "one"})
            assert blocked.isError and "后台模式" in blocked.content[0].text
            assert await mode("one", mode="visible") == "visible"
            assert await mode("two") == "background"
            assert await mode("one") == "visible"
            assert await mode("three", mode="background") == "background"
            assert await mode("three") == "background"
            assert len(questions) == 2
    asyncio.run(run())


def test_fallback_notice_once_and_switch_through_gateway():
    async def run():
        async with stdio_client(server("server.py")) as streams, ClientSession(*streams) as s:
            init = await s.initialize()
            assert "sw_operation_mode" in init.instructions
            result = await s.call_tool("sw_search_tools", {"query": "跨文件比较模型"})
            assert json.loads(result.content[0].text)["results"][0]["name"] == "sw_compare_models"
            assert "是否使用可见操作模式" in result.content[-1].text
            for params, expected in [({}, "visible"), ({"mode": "background"}, "background"),
                                     ({}, "background"), ({"mode": "visible"}, "visible")]:
                result = await s.call_tool("sw_call_tool", {"name": "sw_operation_mode", "arguments": params})
                assert not result.isError and result.structuredContent["mode"] == expected
                assert not any("是否使用可见" in x.text for x in result.content)
    asyncio.run(run())


def test_cancel_defaults_to_visible_and_prompts_only_once():
    async def run():
        asks = []

        async def cancel(ctx, form):
            asks.append(form)
            return types.ElicitResult(action="cancel")

        async with stdio_client(server()) as streams, ClientSession(*streams, elicitation_callback=cancel) as s:
            await s.initialize()
            for _ in range(2):
                result = await s.call_tool("sw_operation_mode", {})
                assert result.structuredContent["mode"] == "visible"
            assert len(asks) == 1
    asyncio.run(run())
