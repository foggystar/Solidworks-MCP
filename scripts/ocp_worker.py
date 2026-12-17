"""Isolate native OCCT diagnostics and faults from the MCP stdio transport."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def run_ocp(operation: str, source: Path, output: Path) -> dict:
    with TemporaryDirectory(prefix="sw-ocp-") as temp:
        result = Path(temp) / "result.json"
        try:
            completed = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "scripts.ocp_worker",
                 operation, str(source), str(output), str(result)],
                cwd=Path(__file__).resolve().parents[1],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=180,
            )
        except subprocess.TimeoutExpired:
            return dict(status="error", error_code="ocp_worker_timeout", retryable=False,
                        message="OCCT exceeded 180 seconds. Inspect partial output before retrying.")
        if completed.returncode or not result.is_file():
            return dict(status="error", error_code="ocp_worker_failed", retryable=False,
                        message=f"OCCT worker exited with {completed.returncode}",
                        detail=completed.stderr[-2000:].decode("utf-8", errors="replace"))
        return json.loads(result.read_text(encoding="utf-8"))


def main(operation, source, output, result):
    if operation == "loft":
        from .advanced_geometry_ocp import execute_ocp_loft as execute
    elif operation == "surface":
        from .advanced_surface_ocp import execute_advanced_surface as execute
    else:
        raise ValueError("Unknown OCCT operation")
    payload = execute(Path(source), Path(output))
    Path(result).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
