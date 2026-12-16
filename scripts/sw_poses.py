"""Column-vector rigid transforms, millimetres. No COM or NumPy dependency."""
from math import acos, degrees, dist, isclose, sqrt
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

Vector = tuple[float, float, float]
Matrix = tuple[Vector, Vector, Vector]
ZERO = (0., 0., 0.)
I = ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.))
Name = Annotated[str, Field(min_length=1, max_length=256)]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def unit(v):
    length = sqrt(dot(v, v))
    if not 1e-12 <= length < float("inf"):
        raise ValueError("Axis cannot be zero")
    return tuple(x / length for x in v)


def angle(a, b):
    return degrees(acos(max(-1., min(1., dot(unit(a), unit(b))))))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Pose(Strict):
    rotation: Matrix = I
    translation_mm: Vector = ZERO

    @model_validator(mode="after")
    def rigid(self):
        a, b, c = self.rotation
        cross = (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])
        if any(abs(dot(x, y)-I[i][j]) > 1e-7 for i, x in enumerate(self.rotation)
               for j, y in enumerate(self.rotation)) or dot(cross, c) < 0:
            raise ValueError("Expected a right-handed orthonormal rotation")
        return self

    def vector(self, v):
        return tuple(dot(row, v) for row in self.rotation)

    def point(self, p):
        return tuple(x+y for x, y in zip(self.vector(p), self.translation_mm))

    def compose(self, local):
        return Pose(rotation=tuple(tuple(dot(row, col) for col in zip(*local.rotation))
                                   for row in self.rotation),
                    translation_mm=self.point(local.translation_mm))

    def inverse(self):
        rows = tuple(zip(*self.rotation))
        return Pose(rotation=rows, translation_mm=tuple(-dot(row, self.translation_mm) for row in rows))

    def sw_data(self):
        return (*[x for axis in zip(*self.rotation) for x in axis],
                *(t / 1000 for t in self.translation_mm), 1., 0., 0., 0.)

    @classmethod
    def from_sw(cls, data):
        if len(data) != 16 or not isclose(data[12], 1., abs_tol=1e-9):
            raise ValueError("Unexpected transform size or scale")
        return cls(rotation=tuple(zip(data[0:3], data[3:6], data[6:9])),
                   translation_mm=tuple(x * 1000 for x in data[9:12]))

    def difference(self, actual, position_mm, angle_deg):
        translation = dist(self.translation_mm, actual.translation_mm)
        trace = sum(dot(a, b) for a, b in zip(self.rotation, actual.rotation))
        rotation = degrees(acos(max(-1., min(1., (trace-1.) / 2))))
        return dict(position_error_mm=translation, rotation_error_deg=rotation,
                    passed=translation <= position_mm and rotation <= angle_deg)


class TargetFrame(Strict):
    instance: Name
    frame: Name | Pose


class Placement(Strict):
    instance: Name | None = Field(None, description="Exact existing top-level Name2")
    path: str | None = Field(None, min_length=1, description="New native component, absolute file path")
    alias: str | None = Field(None, pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$",
                              description="New instance name for checks, referenced as $alias")
    root_pose: Pose | None = None
    source_frame: Name | Pose | None = None
    target: TargetFrame | None = None
    offset: Pose = Field(default_factory=Pose)
    fix: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def unambiguous(self):
        if bool(self.instance) == bool(self.path):
            raise ValueError("Choose existing instance or new path")
        if self.alias and not self.path:
            raise ValueError("Only new components need an alias")
        if self.root_pose is not None:
            if self.target or self.source_frame or self.offset != Pose():
                raise ValueError("root_pose and frame alignment are mutually exclusive")
        elif self.target is None or self.source_frame is None:
            raise ValueError("Provide root_pose or source_frame and target")
        if self.path and isinstance(self.source_frame, str):
            raise ValueError("Use an explicit local anchor pose for a new component")
        return self


class Pin(Strict):
    pin: Name
    hole: Name
    seat_mm: Vector = Field(description="Connector-local pin axis point at the seating plane")
    axis: Vector = Field(description="Directed pin axis in connector coordinates")
    hole_mm: Vector = Field(description="Expected hole center on the PCB mounting face, PCB coordinates")
    insertion_axis: Vector = Field(description="Directed insertion normal in PCB coordinates")
    diameter_mm: float | None = Field(None, gt=0)

    @model_validator(mode="after")
    def directions(self):
        unit(self.axis)
        unit(self.insertion_axis)
        return self


class Interface(Strict):
    instance: Name
    board_instance: Name
    pins: list[Pin] = Field(min_length=1, max_length=512)
    position_mm: float = Field(gt=0)
    angle_deg: float = Field(gt=0, lt=90)
    seat_tolerance_mm: float = Field(gt=0)
    seat_offset_mm: float = Field(0, description="Signed distance along the directed board insertion axis")
    diameter_tolerance_mm: float = Field(default=.05, gt=0)

    @model_validator(mode="after")
    def unique(self):
        if self.instance == self.board_instance:
            raise ValueError("Use distinct connector and board")
        for field in ("pin", "hole"):
            if len({getattr(p, field) for p in self.pins}) != len(self.pins):
                raise ValueError(f"Duplicate {field} identifier")
        return self


def verify_pins(spec, board_from_connector, groups, used):
    """Match indexed pin datums to distinct measured B-Rep hole axes, never nearest-pin remapping."""
    from .sw_cancellation import checkpoint
    rows = []
    for p in spec.pins:
        checkpoint()
        normal = unit(p.insertion_axis)
        point = board_from_connector.point(p.seat_mm)
        axis = board_from_connector.vector(p.axis)
        candidates = []
        for index, group in enumerate(groups):
            if index % 256 == 0:
                checkpoint()
            if p.diameter_mm is not None and not any(
                    abs(d-p.diameter_mm) <= spec.diameter_tolerance_mm for d in group["diameters_mm"]):
                continue
            line = unit(group["axis"])
            if dot(line, normal) < 0:
                line = tuple(-x for x in line)
            if angle(line, normal) > spec.angle_deg:
                continue
            origin = group["position_mm"]
            t = (dot(p.hole_mm, normal)-dot(origin, normal))/dot(line, normal)
            center = tuple(o+t*v for o, v in zip(origin, line))
            if dist(center, p.hole_mm) <= spec.position_mm:
                candidates.append((index, center, line))
        row = dict(pin=p.pin, hole=p.hole, passed=False, candidates=len(candidates))
        rows.append(row)
        if len(candidates) != 1:
            row["reason"] = "missing_or_ambiguous_hole"
            continue
        index, center, line = candidates[0]
        key = (spec.board_instance, index)
        if key in used:
            row["reason"] = "hole_already_assigned"
            continue
        used.add(key)
        delta = tuple(x-y for x, y in zip(point, center))
        radial = dist(delta, tuple(dot(delta, line)*v for v in line))
        axial = abs(dot(delta, normal) - spec.seat_offset_mm)
        tilt = angle(axis, line)
        directed = angle(axis, normal)
        row.update(radial_mm=radial, seat_error_mm=axial, axis_error_deg=tilt,
                   insertion_error_deg=directed, measured_center_mm=center,
                   passed=radial <= spec.position_mm and axial <= spec.seat_tolerance_mm
                   and max(tilt, directed) <= spec.angle_deg)
    return dict(instance=spec.instance, board=spec.board_instance, pins=rows,
                passed=all(r["passed"] for r in rows))
