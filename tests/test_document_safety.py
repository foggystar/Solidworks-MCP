"""Regression checks use simulated documents only, never the user's running CAD."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
import server
from scripts import sw_connect, sw_document_data


def document(name, *, dirty=True):
    return NS(GetTitle=name, GetPathName=str(Path.cwd() / name), GetSaveFlag=dirty,
              IsOpenedReadOnly=False, Save3=Mock())


class DocumentSafety(unittest.TestCase):
    def setUp(self):
        self.model = document("A.SLDPRT")
        self.docs = [self.model]
        self.sw = NS(ActiveDoc=self.model, GetDocuments=lambda: tuple(self.docs),
                     CloseAllDocuments=Mock(side_effect=self.close_all), CloseDoc=Mock())
        self.save = Mock(side_effect=self.save_ok)
        self.cache = Mock()
        for key, value in dict(_active_model_required=lambda: (self.sw, self.model),
                               _load_automation_modules=lambda: None, _coinitialize=lambda: None,
                               get_com_member=sw_connect.get_com_member,
                               save_document=self.save, clear_sketch_selection_cache=self.cache).items():
            p = patch.object(server, key, value, create=True)
            p.start()
            self.addCleanup(p.stop)

    def close_all(self, include_unsaved):
        self.docs[:] = [d for d in self.docs if d.GetSaveFlag and not include_unsaved]
        return True

    def save_ok(self, doc):
        doc.GetSaveFlag = False
        return True

    def close(self, all_docs=False, save=False):
        return json.loads(server.solidworks_close_documents(
            server.SolidWorksCloseDocumentsInput(close_all=all_docs, save_changes=save)))

    def test_saves_dirty_only_before_safe_close(self):
        self.docs.append(document("B.SLDPRT", dirty=False))
        result = self.close(True, True)
        self.save.assert_called_once_with(self.model)
        self.sw.CloseAllDocuments.assert_called_once_with(False)
        self.assertEqual(result["status"], "ok")

    def test_failed_or_still_dirty_save_never_closes(self):
        for saved in (False, True):
            self.save.side_effect = None
            self.save.return_value = saved
            self.assertNotEqual(self.close(True, True)["status"], "ok")
            self.sw.CloseAllDocuments.assert_not_called()

    def test_partial_save_reports_written_files_without_closing(self):
        for failure in (False, RuntimeError("Save3 failed")):
            with self.subTest(failure=failure):
                self.model.GetSaveFlag = True
                self.docs[:] = [self.model, document("B.SLDPRT")]
                def save(doc):
                    if doc is self.model:
                        return self.save_ok(doc)
                    if isinstance(failure, Exception):
                        raise failure
                    return failure
                self.save.side_effect = save
                result = self.close(True, True)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["saved_paths"], [self.model.GetPathName])
                self.assertEqual(result["closed"], [])
                self.sw.CloseAllDocuments.assert_not_called()

    def test_untitled_or_read_only_document_stops_before_first_save(self):
        other = document("B.SLDPRT")
        self.docs.append(other)
        for key, value in [("IsOpenedReadOnly", True), ("GetPathName", "")]:
            with patch.object(other, key, value):
                self.assertNotEqual(self.close(True, True)["status"], "ok")
                self.save.assert_not_called()
                self.sw.CloseAllDocuments.assert_not_called()

    def test_no_implicit_discard_or_save(self):
        for all_docs in (False, True):
            self.assertNotEqual(self.close(all_docs)["status"], "ok")
            self.sw.CloseDoc.assert_not_called()
            self.assertIn(self.model, self.docs)
            self.save.assert_not_called()

    def test_custom_property_that_does_not_set_save_flag_is_protected(self):
        self.model.GetSaveFlag = False
        self.model.SetSaveFlag = Mock(side_effect=lambda: setattr(self.model, "GetSaveFlag", True))
        with patch.object(sw_document_data, "_property_manager") as manager, \
             patch.object(sw_document_data, "read_custom_property", return_value={"exists": True, "raw": "B"}):
            manager.return_value.Add3.return_value = 0
            sw_document_data.set_custom_properties(self.model, {"Revision": "B"})
        self.assertTrue(self.model.GetSaveFlag)
        self.assertNotEqual(self.close()["status"], "ok")
        self.sw.CloseDoc.assert_not_called()

    def test_document_opened_during_save_is_never_closed(self):
        def changed(doc):
            self.docs.append(document("Other.SLDPRT", dirty=False))
            return self.save_ok(doc)
        self.save.side_effect = changed
        self.assertNotEqual(self.close(True, True)["status"], "ok")
        self.sw.CloseAllDocuments.assert_not_called()

    def test_active_save_and_close(self):
        self.sw.CloseDoc.side_effect = lambda title: self.docs.clear()
        self.assertEqual(self.close(save=True)["status"], "ok")
        self.save.assert_called_once_with(self.model)
        self.sw.CloseDoc.assert_called_once_with(self.model.GetTitle)

    def test_false_close_result_not_reported_as_success(self):
        self.model.GetSaveFlag = False
        self.sw.CloseAllDocuments.side_effect = None
        self.sw.CloseAllDocuments.return_value = False
        self.assertNotEqual(self.close(True)["status"], "ok")

    def test_save3_and_save_as_out_parameters(self):
        self.model.Extension = NS(SaveAs=Mock())
        with patch.object(sw_connect, "pythoncom", NS(VT_BYREF=1, VT_I4=2)), \
             patch.object(sw_connect, "VARIANT", side_effect=lambda *args: NS(value=0)), \
             patch.object(sw_connect, "create_empty_dispatch_variant", return_value=None):
            for path, method in [(None, self.model.Save3), (self.model.GetPathName, self.model.Extension.SaveAs)]:
                for value, expected in [((False, 0, 0), False), ((True, 1, 0), False),
                                        ((True, 0, 2), True), (False, False), (True, True)]:
                    method.return_value = value
                    self.assertIs(sw_connect.save_document(self.model, path), expected)
                def fail(*args):
                    args[-2].value = 5
                    return True
                method.side_effect = fail
                self.assertFalse(sw_connect.save_document(self.model, path))
