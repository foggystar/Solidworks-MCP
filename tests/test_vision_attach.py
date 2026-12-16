"""Windows regression tests for the sw_see worker. Never activate SolidWorks."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pythoncom
from PIL import Image

from scripts import sw_vision


class VisionAttachTests(unittest.TestCase):
    def setUp(self):
        def mock(target, **kwargs):
            p = patch(target, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        env = patch.dict(os.environ, SW_ATTACH_EXISTING_DISPATCH="1")
        env.start()
        self.addCleanup(env.stop)
        self.app = SimpleNamespace(GetProcessID=101, RevisionNumber="32.3.1",
                                   ActiveDoc=SimpleNamespace(GetTitle="part", GetType=1))
        mock("scripts.sw_vision.solidworks_processes", return_value={101: 2024})
        self.processes = mock("scripts.sw_connect.solidworks_processes", return_value={101: 2024})
        self.rot = mock("pythoncom.GetRunningObjectTable", return_value=[])
        self.active = mock("win32com.client.GetActiveObject",
                           side_effect=pythoncom.com_error(-2147221021, "unavailable", None, None))
        self.dispatch = mock("win32com.client.Dispatch", return_value=self.app)
        mock("scripts.sw_camera.view_key", return_value="key")
        self.render = mock("scripts.sw_live_preview._capture_model_window",
                           return_value=Image.new("RGB", (4, 3)))

    def capture(self, title="part"):
        return sw_vision._request({"action": "capture", "options": {
            "process_id": 101, "expected_title": title}})

    def test_opt_in_capture(self):
        self.assertTrue(self.capture()["png"].startswith("iVBOR"))
        self.dispatch.assert_called_once_with("SldWorks.Application.32")

    def test_passive_probe_never_activates_even_when_opted_in(self):
        with self.assertRaisesRegex(RuntimeError, "ROT"):
            sw_vision._request({"action": "probe", "options": {"process_id": 101}})
        self.dispatch.assert_not_called()

    def test_default_never_activates(self):
        os.environ.pop("SW_ATTACH_EXISTING_DISPATCH")
        with self.assertRaisesRegex(RuntimeError, "ROT"):
            self.capture()
        self.dispatch.assert_not_called()

    def test_active_object_needs_no_activation(self):
        self.active.side_effect = None
        self.active.return_value = self.app
        self.assertEqual(self.capture()["meta"]["process_id"], 101)
        self.dispatch.assert_not_called()

    def test_wrong_active_object_never_triggers_activation(self):
        self.active.side_effect = None
        self.active.return_value = self.app
        self.app.GetProcessID = 102
        with self.assertRaisesRegex(RuntimeError, "SW_ACTIVE_OBJECT_MISMATCH"):
            self.capture()
        self.dispatch.assert_not_called()
        self.render.assert_not_called()

    def test_access_denied_never_triggers_activation(self):
        self.active.side_effect = pythoncom.com_error(-2147024891, "access denied", None, None)
        with self.assertRaises(pythoncom.com_error):
            self.capture()
        self.dispatch.assert_not_called()

    def test_pid_moniker_preferred(self):
        entry, obj = Mock(), Mock()
        entry.GetDisplayName.return_value = "!SolidWorks_PID_101"
        table = self.rot.return_value = Mock()
        table.__iter__ = Mock(return_value=iter([entry]))
        table.GetObject.return_value.QueryInterface.return_value = obj
        self.capture()
        self.active.assert_not_called()
        self.dispatch.assert_called_once_with(obj)

    def test_invalid_process_lists_do_not_activate(self):
        for state in (None, {}, {102: 2024}, {101: None}, {101: 2024, 102: 2024}):
            with self.subTest(state=state), self.assertRaises(RuntimeError):
                self.processes.return_value = state
                self.capture()
        self.dispatch.assert_not_called()

    def test_wrong_pid(self):
        self.app.GetProcessID = 102
        with self.assertRaisesRegex(RuntimeError, "SW_FALLBACK_PID_MISMATCH"):
            self.capture()
        self.render.assert_not_called()

    def test_wrong_version(self):
        self.app.RevisionNumber = "34.0"
        with self.assertRaisesRegex(RuntimeError, "SW_FALLBACK_VERSION_MISMATCH"):
            self.capture()
        self.render.assert_not_called()

    def test_process_list_changed(self):
        self.processes.side_effect = [{101: 2024}, {101: 2024, 102: 2024}]
        with self.assertRaisesRegex(RuntimeError, "SW_FALLBACK_PROCESS_CHANGED"):
            self.capture()
        self.render.assert_not_called()

    def test_title_still_checked(self):
        with self.assertRaisesRegex(ValueError, "expected_title"):
            self.capture("other")
        self.render.assert_not_called()


if __name__ == "__main__":
    unittest.main()
