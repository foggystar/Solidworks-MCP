"""Explicit, isolated sketch timing and rollback-bar steps for a bound part."""
from statistics import median
from time import perf_counter
from typing import Literal

from pydantic import Field, model_validator

from .sw_cancellation import checkpoint
from .sw_connect import get_com_member as read
from .sw_poses import Name, Strict
from .sw_review_tools.native import SKETCH, kind


class Benchmark(Strict):
    op: Literal["benchmark_sketch"]
    sketch_name: Name
    repeats: int = Field(default=3, strict=True, ge=1, le=20)


class Rollback(Strict):
    op: Literal["rollback_feature_tree"]
    position: Literal["before", "after", "end"]
    feature_name: Name | None = None

    @model_validator(mode="after")
    def valid_target(self):
        if (self.position == "end") != (self.feature_name is None):
            raise ValueError("Supply an exact feature name only for before/after")
        return self


def _feature(model, name):
    feature = read(model, "FeatureByName", name)
    if feature is None or read(feature, "Name") != name:
        raise ValueError("Cannot confirm exact feature: " + name)
    return feature


def prepare(model, step):
    if read(model, "GetActiveSketch2") is not None:
        raise ValueError("Exit the active sketch first")
    if isinstance(step, Benchmark):
        feature = _feature(model, step.sketch_name)
        if kind(feature) not in SKETCH or read(feature, "IsSuppressed"):
            raise ValueError("Choose an unsuppressed native sketch")
    elif step.feature_name:
        _feature(model, step.feature_name)
    return dict(**step.model_dump(), dirty_before=bool(read(model, "GetSaveFlag")))


def apply(model, step, guard, result):
    if isinstance(step, Rollback):
        guard()
        position = {"end": 1, "before": 3, "after": 4}[step.position]
        if not read(read(model, "FeatureManager"), "EditRollback", position, step.feature_name or ""):
            raise RuntimeError("SolidWorks rejected rollback bar move")
        result.update(position=step.position, feature_name=step.feature_name)
        return
    samples = []
    result.update(samples_ms=samples, dirty_before=bool(read(model, "GetSaveFlag")))
    for _ in range(step.repeats):
        checkpoint()
        guard()
        if read(model, "GetActiveSketch2") is not None:
            raise RuntimeError("Unexpected sketch in edit mode")
        feature = _feature(model, step.sketch_name)
        if not read(feature, "Select2", False, 0):
            raise RuntimeError("Cannot select specified sketch")
        begin = perf_counter()
        try:
            read(model, "EditSketch")
            active = read(model, "GetActiveSketch2")
            if active is None or read(active, "Name") != step.sketch_name:
                raise RuntimeError("Could not verify edited sketch")
        finally:
            guard(exiting_sketch=True)
            current = read(model, "GetActiveSketch2")
            if current is not None and read(current, "Name") == step.sketch_name:
                read(read(model, "SketchManager"), "InsertSketch", True)
        end = perf_counter()
        if read(model, "GetActiveSketch2") is not None:
            raise RuntimeError("Sketch still active, inspect before continuing")
        samples.append(round((end - begin) * 1000, 3))
    result.update(median_ms=median(samples), dirty_after=bool(read(model, "GetSaveFlag")))


def verify(model, step, result):
    if isinstance(step, Benchmark):
        if read(model, "GetActiveSketch2") is not None or len(result["samples_ms"]) != step.repeats:
            raise RuntimeError("Incomplete sketch benchmark")
        result["dirty_after"] = bool(read(model, "GetSaveFlag"))
    elif step.feature_name:
        rolled = read(_feature(model, step.feature_name), "IsRolledBack")
        result["feature_rolled_back"] = bool(rolled)
        if bool(rolled) != (step.position == "before"):
            raise RuntimeError("Rollback state mismatch")
    else:
        from .sw_review_tools.native import features
        if any(read(f, "IsRolledBack") for f in features(model)):
            raise RuntimeError("Some features remain rolled back")
