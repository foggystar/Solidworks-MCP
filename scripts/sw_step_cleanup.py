"""Conservative cleanup for a failed sketch-and-extrude step, never a document-wide undo."""
from .sw_connect import get_com_member as read
from .sw_part import clear_sketch_selection_cache


def _id(feature):
    value = read(feature, "GetID")
    if type(value) is not int or value <= 0:
        raise ValueError("Missing native feature identity")
    return value


class PendingExtrusion:
    """Only delete the observed additions following the old end of this part's feature tree."""

    def __init__(self, model, guard):
        self.model = model
        self.guard = guard
        self.ids = []
        self.before = None
        self.unavailable = None

    def begin(self):
        self.guard()
        try:
            self.before = read(self.model, "GetFeatureCount")
            self.anchor = _id(self._tail(0))
        except Exception as exc:
            # Missing ownership evidence never authorizes a best-effort delete.
            self.unavailable = str(exc)

    def _tail(self, index):
        return read(self.model, "FeatureByPositionReverse", index)

    def _check_tail(self):
        count = read(self.model, "GetFeatureCount")
        if count != self.before + len(self.ids):
            raise RuntimeError("Feature count changed")
        for index, expected in enumerate([*reversed(self.ids), self.anchor]):
            if _id(self._tail(index)) != expected:
                raise RuntimeError("Feature history or identity changed")

    def track_sketch(self, ref):
        if self.unavailable is not None:
            return
        try:
            active = read(self.model, "GetActiveSketch2")
            feature = self._tail(0)
            if (read(feature, "GetTypeName2") != "ProfileFeature" or read(feature, "Name") != str(ref)
                    or read(active, "Name") != str(ref)):
                raise RuntimeError("Cannot identify new sketch")
            self.ids.append(_id(feature))
            self._check_tail()
        except Exception as exc:
            self.unavailable = str(exc)

    def track_extrusion(self, feature):
        if self.unavailable is not None:
            return
        try:
            self.ids.append(_id(feature))
            self._check_tail()
        except Exception as exc:
            self.unavailable = str(exc)

    def _check_children(self):
        for index, expected in enumerate(self.ids):
            feature = self._tail(len(self.ids) - index - 1)
            if _id(feature) != expected:
                raise RuntimeError("Unexpected feature")
            children = {_id(child) for child in read(feature, "GetChildren") or ()}
            if children != set(self.ids[index + 1:]):
                raise RuntimeError("Unexpected feature dependencies")

    def cleanup(self):
        """Keep the original failure and report refusal or partial removal alongside it."""
        removed = []
        try:
            if self.before is None or self.unavailable is not None or not self.ids:
                raise RuntimeError(self.unavailable or "Cannot confirm ownership of new sketch")
            model = self.model
            self.guard()
            if len(self.ids) == 1 and read(model, "GetFeatureCount") == self.before:
                # SolidWorks can discard an empty sketch itself on leaving sketch mode.
                if _id(self._tail(0)) == self.anchor:
                    return dict(status="already_absent", removed=[])
            while self.ids:
                self.guard()
                self._check_tail()
                self._check_children()
                feature = self._tail(0)
                expected = self.ids[-1]
                name = read(feature, "Name")
                read(model, "ClearSelection2", True)
                if not read(feature, "Select2", False, 0):
                    raise RuntimeError("Cannot select owned feature")
                self.guard()
                selection = read(model, "SelectionManager")
                if (read(selection, "GetSelectedObjectCount2", -1) != 1
                        or _id(read(selection, "GetSelectedObject6", 1, -1)) != expected):
                    raise RuntimeError("Selection no longer matches the owned feature")
                # No child/absorbed deletion flags. Remove the extrusion first, then its sketch.
                if not read(read(model, "Extension"), "DeleteSelection2", 0):
                    raise RuntimeError("SolidWorks refused to remove the incomplete feature")
                self.ids.pop()
                removed.append(dict(id=expected, name=name))
                self.guard()
                self._check_tail()
            if not read(model, "EditRebuild3"):
                raise RuntimeError("Rebuild failed after removal")
            self.guard()
            self._check_tail()
            return dict(status="cleaned", removed=removed)
        except Exception as exc:
            return dict(status="incomplete" if removed else "skipped", removed=removed, reason=str(exc))
        finally:
            try:
                clear_sketch_selection_cache(self.model)
                self.guard()
                read(self.model, "ClearSelection2", True)
            except Exception:
                pass
