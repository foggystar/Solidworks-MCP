"""Connection lifecycle tests. Never start, manipulate or close a CAD instance."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import pythoncom
import win32com.client
from win32com.server.util import wrap

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import batch
import instance
import operation_mode
import server
from document_identity import DocumentIdentity, bind_document
from scripts import sw_binding as binding, sw_connect as connection, sw_diagnostics as diagnostics
from scripts.sw_process import process_created


def fake(pid):
    return NS(GetProcessID=pid, RevisionNumber="32.3.1", ActiveDoc=None, Visible=False,
              _oleobj_=object(), ExitApp=Mock())


@contextmanager
def conversation():
    state = operation_mode.Preference()
    token = operation_mode._current.set(state)
    try:
        yield state
    finally:
        if state.binding:
            state.binding.release()
        operation_mode._current.reset(token)


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        def mock(target, **kwargs):
            p = patch(target, **kwargs)
            self.addCleanup(p.stop)
            return p.start()
        self.app = fake(101)
        self.new = fake(202)
        self.processes = mock("scripts.sw_connect.solidworks_processes", return_value={101: 2024})
        self.rot = mock("scripts.sw_connect._pid_object", return_value=self.app)
        self.active = mock("win32com.client.GetActiveObject",
                           side_effect=pythoncom.com_error(-2147221021, "unavailable", None, None))
        self.dispatch = mock("win32com.client.Dispatch", return_value=self.app)
        self.launch = mock("win32com.client.DispatchEx", return_value=self.new)
        self.popen = mock("scripts.sw_connect.subprocess.Popen", side_effect=AssertionError("Unexpected new process"))
        mock("scripts.sw_connect.ensure_solidworks_installed")
        self.born = mock("scripts.sw_connect.process_created", return_value=123)
        self.git = mock("scripts.sw_binding._git").return_value
        self.git.RegisterInterfaceInGlobal.return_value = 77
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SW_ATTACH_EXISTING_DISPATCH", None)

    def test_auto_unique_rot_default(self):
        sw, _, info = instance.connect(explicit=True, return_metadata=True)
        self.assertIs(sw, self.app)
        self.assertEqual(info["method"], "pid_rot")
        self.assertFalse(sw.Visible)
        self.active.assert_not_called()
        self.launch.assert_not_called()

    def test_auto_multiple_require_pid_even_if_one_is_active(self):
        self.processes.return_value = {101: 2024, 202: 2024}
        with self.assertRaisesRegex(RuntimeError, "SW_AMBIGUOUS_INSTANCE"):
            instance.connect(explicit=True)
        self.active.assert_not_called()
        self.launch.assert_not_called()
        self.dispatch.assert_not_called()
        self.assertIs(instance.connect(process_id=101, explicit=True)[0], self.app)

    def test_auto_no_process_launches_once(self):
        self.processes.side_effect = [{}, {202: 2024}]
        with conversation() as state:
            state.visible = False
            app, _, info = instance.connect(explicit=True, return_metadata=True)
            self.assertIs(app, self.new)
            self.assertTrue(info["started_by_cad_studio"])
            self.assertFalse(app.Visible)
        self.launch.assert_called_once()

    def test_auto_fallback_explicit_only(self):
        self.rot.return_value = None
        with self.assertRaisesRegex(RuntimeError, "SW_INSTANCE_NOT_READY"):
            instance.connect()
        self.dispatch.assert_not_called()
        _, _, info = instance.connect(explicit=True, return_metadata=True, process_id=101)
        self.assertEqual(info["method"], "guarded_dispatch")
        self.dispatch.assert_called_once_with("SldWorks.Application.32")
        os.environ["SW_ATTACH_EXISTING_DISPATCH"] = "0"
        with self.assertRaisesRegex(RuntimeError, "SW_INSTANCE_NOT_READY"):
            instance.connect(explicit=True)
        self.dispatch.assert_called_once()

    def test_existing_never_activates_even_if_env_is_set(self):
        os.environ["SW_ATTACH_EXISTING_DISPATCH"] = "1"
        self.rot.return_value = None
        with self.assertRaisesRegex(RuntimeError, "SW_INSTANCE_NOT_READY"):
            instance.connect(mode="existing", explicit=True)
        self.processes.return_value = {}
        with self.assertRaisesRegex(RuntimeError, "SW_NO_INSTANCE"):
            instance.connect(mode="existing", explicit=True)
        with self.assertRaisesRegex(RuntimeError, "SW_PID_UNAVAILABLE"):
            instance.connect(mode="auto", process_id=101, explicit=True)
        self.dispatch.assert_not_called()
        self.launch.assert_not_called()

    def test_explicit_generic_object_with_correct_identity(self):
        self.rot.return_value = None
        self.active.side_effect = [pythoncom.com_error(-2147221021, "unavailable", None, None), self.app]
        _, _, info = instance.connect(mode="existing", explicit=True, return_metadata=True)
        self.assertEqual(info["method"], "active_object")
        self.dispatch.assert_not_called()

    def test_mismatched_pid_rot_and_unverifiable_state_stop(self):
        self.rot.return_value = self.new
        with self.assertRaisesRegex(RuntimeError, "SW_ACTIVE_OBJECT_MISMATCH"):
            instance.connect(mode="auto", explicit=True)
        self.processes.return_value = None
        with self.assertRaisesRegex(RuntimeError, "SW_PROCESS_STATE_UNAVAILABLE"):
            instance.connect(mode="isolated", explicit=True)
        self.dispatch.assert_not_called()
        self.launch.assert_not_called()

    def test_selection_by_version_and_explicit_pid_version_conflict(self):
        self.processes.return_value = {101: 2024, 202: 2026}
        self.assertIs(instance.connect(explicit=True, version=2024)[0], self.app)
        with self.assertRaisesRegex(RuntimeError, "SW_VERSION_MISMATCH"):
            instance.connect(explicit=True, process_id=101, version=2026)
        self.launch.assert_not_called()

    def test_isolated_rejects_existing_pid_without_changing_visibility(self):
        self.launch.return_value = self.app
        with self.assertRaisesRegex(RuntimeError, "SW_NEW_PROCESS_REQUIRED"):
            instance.connect(mode="isolated", explicit=True, wait_seconds=0)
        self.assertFalse(self.app.Visible)
        self.app.ExitApp.assert_not_called()
        with self.assertRaises(ValueError):
            server.SolidWorksConnectInput(mode="isolated", process_id=101)

    def test_isolated_executable_fallback_accepts_only_the_launched_process(self):
        self.launch.return_value = self.app
        self.processes.side_effect = [{101: 2024}, {101: 2024}, {101: 2024, 202: 2024}]
        self.popen.side_effect = None
        self.popen.return_value = NS(pid=202, poll=lambda: None)
        self.rot.side_effect = [self.app, self.new]
        with patch.object(connection, "process_image", return_value="C:/SW/SLDWORKS.exe"), \
             patch.object(Path, "resolve", lambda p, **kwargs: p), patch.object(Path, "is_file", return_value=True):
            app, _, info = instance.connect(mode="isolated", explicit=True, return_metadata=True)
        self.assertIs(app, self.new)
        self.assertEqual(info["method"], "process_pid")
        self.assertEqual(info["process_id"], 202)
        self.popen.assert_called_once()
        self.assertFalse(self.app.Visible)
        self.app.ExitApp.assert_not_called()

    def test_ambiguous_activation_never_launches_again(self):
        self.launch.return_value = self.app
        self.processes.side_effect = [{101: 2024}, {101: 2024, 202: 2024}]
        with self.assertRaisesRegex(RuntimeError, "SW_LAUNCH_AMBIGUOUS"):
            instance.connect(mode="isolated", explicit=True)
        self.popen.assert_not_called()

    def test_isolated_cached_for_subsequent_tools_and_new_conversation_independent(self):
        self.processes.side_effect = [{101: 2024}, {101: 2024, 202: 2024}]
        with conversation() as state:
            self.dispatch.return_value = self.new
            sw, _, info = instance.connect(explicit=True, mode="isolated", return_metadata=True)
            self.assertTrue(sw.Visible)
            self.assertFalse(info["reused"])
            self.assertEqual(state.binding.pid, 202)
            self.assertIs(server._session_connect()[0], self.new)
            self.assertTrue(instance.connect(explicit=True, mode="isolated", return_metadata=True)[2]["reused"])
            with conversation():
                self.assertIsNone(instance.current())
            self.assertEqual(instance.current().pid, 202)
            self.git.RevokeInterfaceFromGlobal.assert_not_called()
        self.git.RevokeInterfaceFromGlobal.assert_called_once_with(77)
        self.launch.assert_called_once()
        self.rot.assert_not_called()
        self.new.ExitApp.assert_not_called()

    def test_no_implicit_retarget_on_wrong_pid_dead_process_or_reused_pid(self):
        with conversation():
            instance.connect(explicit=True, process_id=101)
            with self.assertRaisesRegex(RuntimeError, "SW_SESSION_PID_MISMATCH"):
                batch.connect(202)
            with self.assertRaisesRegex(RuntimeError, "SW_SESSION_PID_MISMATCH"):
                with instance.vision_reference("capture", dict(process_id=202)):
                    self.fail("must not start worker")
            with bind_document(DocumentIdentity(202, str(Path.cwd() / "D.SLDPRT"))):
                with self.assertRaisesRegex(RuntimeError, "SW_SESSION_PID_MISMATCH"):
                    server._session_connect()
            self.born.return_value = 789
            with self.assertRaisesRegex(RuntimeError, "SW_PROCESS_REPLACED"):
                server._session_connect()
            self.born.side_effect = OSError("terminated")
            with self.assertRaisesRegex(RuntimeError, "SW_PID_UNAVAILABLE"):
                server._session_connect()
            self.git.GetInterfaceFromGlobal.assert_not_called()
            self.launch.assert_not_called()
            self.rot.assert_called_once()

    def test_switch_releases_old_reference_and_invalidates_baseline(self):
        with conversation() as state:
            instance.connect(explicit=True)
            state.baseline = ("old", {})
            self.processes.return_value = {101: 2024, 202: 2024}
            self.rot.return_value = self.new
            instance.connect(explicit=True, process_id=202, mode="existing")
            self.assertIsNone(state.baseline)
            self.assertEqual(state.binding.pid, 202)
            self.git.RevokeInterfaceFromGlobal.assert_called_once()
            self.app.ExitApp.assert_not_called()

    def test_failed_switch_pauses_operations_until_successful_selection(self):
        with conversation():
            instance.connect(explicit=True, process_id=101)
            with self.assertRaisesRegex(RuntimeError, "SW_PID_UNAVAILABLE"):
                instance.connect(explicit=True, process_id=202)
            self.assertTrue(instance.connection_pending())
            with self.assertRaisesRegex(RuntimeError, "SW_SELECTION_REQUIRED"):
                server._session_connect()
            with self.assertRaisesRegex(RuntimeError, "SW_SELECTION_REQUIRED"):
                batch.connect(101)
            with self.assertRaisesRegex(RuntimeError, "SW_SELECTION_REQUIRED"):
                with instance.vision_reference("views", {}):
                    self.fail("must not operate on the old window")
            with instance.vision_reference("windows", {}) as reference:
                self.assertIsNone(reference)
            self.assertIs(instance.connect(explicit=True, process_id=101)[0], self.app)
            self.assertFalse(instance.connection_pending())
            self.assertIs(server._session_connect()[0], self.app)
        self.launch.assert_not_called()

    def test_failed_initial_existing_does_not_implicitly_launch(self):
        self.processes.return_value = {}
        with conversation():
            with self.assertRaisesRegex(RuntimeError, "SW_NO_INSTANCE"):
                instance.connect(explicit=True, mode="existing")
            with self.assertRaisesRegex(RuntimeError, "SW_SELECTION_REQUIRED"):
                server._session_connect()
        self.launch.assert_not_called()

    def test_explicit_reconnect_isolated_creates_another_verified_pid(self):
        self.processes.side_effect = [{}, {101: 2024}, {101: 2024}, {101: 2024, 202: 2024}]
        self.launch.side_effect = [self.app, self.new]
        with conversation() as state:
            instance.connect(explicit=True, mode="isolated")
            self.assertEqual(state.binding.pid, 101)
            _, _, info = instance.connect(explicit=True, mode="isolated", reconnect=True, return_metadata=True)
            self.assertFalse(info["reused"])
            self.assertEqual(state.binding.pid, 202)
        self.assertEqual(self.launch.call_count, 2)
        self.app.ExitApp.assert_not_called()

    def test_cached_health_check_uses_bound_workers(self):
        with conversation():
            instance.connect(explicit=True)
            reference = {"process_id": 101, "local_dispatch": "test"}
            response = dict(process_id=101, revision="32.3.1")
            with patch.object(binding, "worker_reference") as export, \
                 patch.object(diagnostics, "_vision", return_value=response) as vision, \
                 patch.object(diagnostics, "run_bridge", return_value=response) as native:
                export.return_value.__enter__.return_value = reference
                report = diagnostics.probe_channels(binding=instance.current())
                self.assertEqual(report["source"], "session")
                self.assertEqual(report["status"], "ok")
                vision.assert_called_once_with(101, reference)
                native.assert_called_once_with(dict(action="probe", **reference), timeout=15)
                self.active.assert_not_called()


class SampleAutomation:
    """A real IDispatch test object hosted here, with no dependency on a CAD installation."""
    _public_methods_ = ["GetProcessID", "RevisionNumber"]

    def GetProcessID(self):
        return os.getpid()

    def RevisionNumber(self):
        return "32.3.1"


class TransportTests(unittest.TestCase):
    def test_real_git_retrieves_same_dispatch_on_separate_com_thread(self):
        app = win32com.client.Dispatch(wrap(SampleAutomation(), iid=pythoncom.IID_IDispatch))
        pid = os.getpid()
        metadata = dict(process_id=pid, created_filetime=str(process_created(pid)), actual_version=2024)
        session = binding.Binding(app, metadata)
        self.addCleanup(session.release)

        def read_pid():
            pythoncom.CoInitialize()
            try:
                return connection.get_com_member(session.application(), "GetProcessID")
            finally:
                pythoncom.CoUninitialize()

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(read_pid)
            while not result.done():
                pythoncom.PumpWaitingMessages()
                time.sleep(.01)
            self.assertEqual(result.result(), pid)

    def test_real_git_and_local_dispatch_transfer_to_vision_process(self):
        app = win32com.client.Dispatch(wrap(SampleAutomation(), iid=pythoncom.IID_IDispatch))
        pid = os.getpid()
        metadata = dict(process_id=pid, created_filetime=str(process_created(pid)), actual_version=2024)
        session = binding.Binding(app, metadata)
        self.addCleanup(session.release)
        with binding.worker_reference(session.application(), metadata) as reference:
            request = dict(action="probe", options=dict(process_id=pid), binding=reference)
            with subprocess.Popen([sys.executable, "-X", "utf8", "-m", "scripts.sw_vision"],
                                  cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                proc.stdin.write(json.dumps(request))
                proc.stdin.close()
                deadline = time.monotonic() + 10
                # Unlike the real CAD server, this STA test object lives on this thread.
                while proc.poll() is None:
                    if time.monotonic() > deadline:
                        proc.kill()
                        self.fail("Worker did not finish")
                    pythoncom.PumpWaitingMessages()
                    time.sleep(.01)
                self.assertEqual(proc.returncode, 0, proc.stderr.read())
                self.assertEqual(json.loads(proc.stdout.read()), dict(process_id=pid, revision="32.3.1"))

    def test_worker_release_on_error_and_reject_unknown_com_formats(self):
        app = win32com.client.Dispatch(wrap(SampleAutomation(), iid=pythoncom.IID_IDispatch))
        pid = os.getpid()
        metadata = dict(process_id=pid, created_filetime=str(process_created(pid)), actual_version=2024)
        with patch.object(pythoncom, "CoReleaseMarshalData", wraps=pythoncom.CoReleaseMarshalData) as release:
            with self.assertRaisesRegex(RuntimeError, "worker timeout"):
                with binding.worker_reference(app, metadata):
                    raise RuntimeError("worker timeout")
            release.assert_called_once()
        with patch.object(pythoncom, "CoUnmarshalInterface") as unmarshal:
            with self.assertRaisesRegex(ValueError, "local standard"):
                binding.from_worker_reference(dict(metadata, local_dispatch="AAAA"), pid)
            unmarshal.assert_not_called()
