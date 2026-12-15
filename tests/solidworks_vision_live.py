"""Live stdio smoke test. Requires an already open, idle part or assembly."""
import argparse
import asyncio
import base64
import json
from io import BytesIO
from pathlib import Path
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from PIL import Image


async def verify(args):
    server = Path(__file__).resolve().parents[1] / "mcp-server" / "vision.py"
    command = ["-X", "utf8", str(server)]
    if args.controls:
        command.append("--controls")
    target = dict(process_id=args.pid, expected_title=args.title)
    params = StdioServerParameters(command=sys.executable, args=command)
    async with stdio_client(params) as channels, ClientSession(*channels) as session:
        await session.initialize()
        names = [t.name for t in (await session.list_tools()).tools]
        assert {"sw_operation_mode", "sw_sketch_inspect", "sw_feature_dependencies", "sw_mate_inspect"} <= set(names)
        controls = {"sw_pick", "sw_views", "sw_show_feature", "sw_compare_models", "sw_project_audit"}
        assert set(names).intersection(controls) == (controls if args.controls else set())
        prompt = await session.get_prompt("solidworks_parametric_review")
        assert "sw_parametric_audit" in prompt.messages[0].content.text
        print("tools", names, flush=True)

        async def call(name, options, pictures=0):
            response = await session.call_tool(name, options)
            if response.isError:
                raise RuntimeError(f"{name}: {response.content[0].text}")
            data = response.structuredContent or json.loads(response.content[0].text)
            images = [block for block in response.content if block.type == "image"]
            assert len(images) == pictures
            for image in images:
                with Image.open(BytesIO(base64.b64decode(image.data, validate=True))) as png:
                    assert png.format == "PNG"
                    png.verify()
            print(name, "OK", pictures, flush=True)
            return data

        assert (await call("sw_operation_mode", {}))["mode"] == "visible"
        dialogs = await call("sw_dialogs", {"process_id": args.pid})
        if dialogs["dialogs"]:
            raise RuntimeError("先处理该进程的弹窗")
        audit = await call("sw_parametric_audit", {**target, "component_name": args.component})
        assert audit["delivery_verified"] is False and audit["feature_count"]
        print("audit", audit["title"], audit["status"], "sketches", len(audit["sketches"]), flush=True)
        before = await call("sw_baseline", target, 1)
        diff = await call("sw_compare", {"baseline_id": before["baseline_id"]}, 2)
        assert not diff["added"] and not diff["removed"] and not diff["changes"]
        print("unchanged pixel delta", diff["changed_fraction"], flush=True)
        if args.sketch:
            await call("sw_sketch_inspect", {**target, "sketch_name": args.sketch})
        if args.mate:
            await call("sw_mate_inspect", {**target, "mate_name": args.mate})
        if args.feature:
            await call("sw_feature_dependencies", {**target, "feature_name": args.feature})
        if args.controls:
            if args.feature:
                shown = await call("sw_show_feature", {**target, "feature_name": args.feature}, 1)
                assert shown["selection_restored"]
            if args.models:
                await call("sw_compare_models", dict(process_id=args.pid, left=args.models[0], right=args.models[1]))
            if args.project:
                page = await call("sw_project_audit", dict(process_id=args.pid, directory=args.project, limit=2))
                assert len(page["files"]) == page["page_summary"]["files"] <= 2
                assert "report_path" not in page
            if args.point:
                frame = await call("sw_see", target, 1)
                hit = await call("sw_pick", {**target, "x": args.point[0], "y": args.point[1],
                                            "frame_id": frame["frame_id"], "crop_box": frame["crop_box"]})
                print("pick", hit, flush=True)
                assert hit["hit"] and hit["feature"]
            views = await call("sw_views", {**target, "names": ["front", "current"], "scale": 0.4,
                                           "yaw": 5, "plane": args.plane, "focus": args.component,
                                           "offset_mm": args.offset}, 2)
            assert views["restored"]
            after = await call("sw_see", target, 1)
            assert before["view_key"] == after["view_key"]
            print("camera restored", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", required=True, type=int)
    parser.add_argument("--title", required=True)
    parser.add_argument("--component", default="")
    parser.add_argument("--controls", action="store_true")
    parser.add_argument("--sketch")
    parser.add_argument("--feature")
    parser.add_argument("--mate")
    parser.add_argument("--models", nargs=2, metavar=("LEFT", "RIGHT"))
    parser.add_argument("--project")
    parser.add_argument("--plane", default="")
    parser.add_argument("--offset", type=float, default=0)
    parser.add_argument("--point", nargs=2, type=float)
    args = parser.parse_args()
    if (args.models or args.project) and not args.controls:
        parser.error("--models and --project require --controls")
    asyncio.run(asyncio.wait_for(verify(args), timeout=420 if args.models or args.project else 150))
