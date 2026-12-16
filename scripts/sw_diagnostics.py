"""Passive binding diagnostics and an inspection fallback on the validated COM object."""
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic

from .sw_connect import get_com_member as read, solidworks_processes, win32com_client
from .sw_native_wire import run_bridge


def _main():
    sw = win32com_client.GetActiveObject("SldWorks.Application")
    return dict(process_id=int(read(sw, "GetProcessID")), revision=str(read(sw, "RevisionNumber")))


def _vision(pid, reference=None):
    # Caller holds the modeling slot. Do not acquire it again via vision._worker.
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "scripts.sw_vision"],
        cwd=Path(__file__).resolve().parents[1],
        input=json.dumps(dict(action="probe", options=dict(process_id=pid), binding=reference)),
        capture_output=True, check=True, encoding="utf-8", timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    data = json.loads(result.stdout)
    if "error" in data:
        raise RuntimeError(data["error"])
    return data


def probe_channels(pid=None, binding=None):
    processes = solidworks_processes()
    report = dict(status="warning", passive=True, processes=processes,
                  auto_dispatch_allowed=os.environ.get("SW_ATTACH_EXISTING_DISPATCH") in (None, "1"),
                  dispatch_opt_in=os.environ.get("SW_ATTACH_EXISTING_DISPATCH") == "1",
                  dispatch_attempted=False)
    if binding is not None:
        from .sw_binding import worker_reference
        report.update(process_id=binding.pid, source="session", method=binding.info["method"])
        try:
            sw = binding.application(pid)
            with worker_reference(sw, binding.info) as ref:
                return _run_probes(report, binding.pid, dict(
                    main=lambda: dict(process_id=int(read(sw, "GetProcessID")), revision=str(read(sw, "RevisionNumber"))),
                    vision=lambda: _vision(binding.pid, ref),
                    native=lambda: run_bridge(dict(action="probe", **ref), timeout=15)))
        except Exception as exc:
            return dict(report, reason="binding_unavailable", message=str(exc)[:500])
    report["source"] = "passive_discovery"
    if not processes:
        return dict(report, reason="no_running_instance" if processes == {} else "process_list_unavailable")
    if pid is None and len(processes) == 1:
        pid = next(iter(processes))
    if pid not in processes:
        return dict(report, reason="specify_one_running_process_id")
    report["process_id"] = pid
    probes = dict(main=_main, vision=lambda: _vision(pid),
                  native=lambda: run_bridge(dict(action="probe", process_id=pid), timeout=15))
    return _run_probes(report, pid, probes)


def _run_probes(report, pid, probes):
    for key, probe in probes.items():
        start = monotonic()
        try:
            result = probe()
            if result["process_id"] != pid:
                raise RuntimeError(f"PID mismatch: {result['process_id']} != {pid}")
            report[key] = dict(result, status="ok")
        except Exception as exc:
            report[key] = dict(status="unavailable", stage="session" if report["source"] == "session" else "passive_attach",
                               error_type=type(exc).__name__, message=str(exc)[:500])
        report[key]["elapsed_ms"] = round((monotonic() - start) * 1000)
    if all(report[k]["status"] == "ok" for k in probes):
        report["status"] = "ok"
    return report


def inspect_bound_document(sw, path, pid):
    from .sw_inspection import configuration
    from .sw_review import _feature_health
    from .sw_review_tools.native import optional

    def guard():
        doc = read(sw, "ActiveDoc")
        if (int(read(sw, "GetProcessID")) != pid or doc is None or
                Path(read(doc, "GetPathName")) != path):
            raise RuntimeError("Active document target mismatch")
        return doc, (configuration(doc), read(doc, "GetUpdateStamp"))

    doc, state = guard()
    kind = read(doc, "GetType")
    result = dict(process_id=pid, source="python_bound", fallback_reason="native_attach_unavailable",
                  document=dict(title=read(doc, "GetTitle"), path=str(path), type=kind),
                  configuration=state[0], update_stamp=state[1], save_requested=False,
                  manual_review_required=True, unavailable_fields=[], features=[])
    missing = result["unavailable_fields"]
    feature = read(doc, "FirstFeature")
    while feature is not None:
        result["features"].append(dict(name=read(feature, "Name"), type=read(feature, "GetTypeName2"),
                                       **_feature_health(feature)))
        feature = read(feature, "GetNextFeature")
    if kind == 1:
        result["bodies"] = []
        for i, body in enumerate(read(doc, "GetBodies2", -1, False) or ()):
            mass = optional(body, "GetMassProperties", 1)
            if not mass:
                missing.append(f"bodies[{i}].volume_mm3")
            result["bodies"].append(dict(name=read(body, "Name"), type=read(body, "GetType"),
                bounds_mm=[1000 * x for x in read(body, "GetBodyBox")],
                color=optional(body, "MaterialPropertyValues2"), volume_mm3=mass[3]*1e9 if mass else None,
                face_count=read(body, "GetFaceCount")))
    elif kind == 2:
        result["components"] = []
        for i, comp in enumerate(read(doc, "GetComponents", False) or ()):
            data = optional(optional(comp, "Transform2"), "ArrayData")
            if not data:
                missing.append(f"components[{i}].transform")
            result["components"].append(dict(name=read(comp, "Name2"), path=read(comp, "GetPathName"),
                suppression=read(comp, "GetSuppression"), fixed_component=read(comp, "IsFixed"), transform=data))
    if guard()[1] != state:
        raise RuntimeError("Document changed during inspection")
    result["status"] = "partial" if missing else "ok"
    return result
