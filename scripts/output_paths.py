"""Constrain generated names to one child of the caller's output directory."""
import os
from pathlib import Path

if __package__:
    from .sw_file_rename import _valid_filename
else:
    from sw_file_rename import _valid_filename


def output_name(name: str) -> str:
    # Check Windows names even when an offline worker runs on another platform.
    if (not isinstance(name, str) or not _valid_filename(name)
            or os.path.expandvars(name) != name
            or getattr(os.path, "isreserved", lambda _: False)(name)):
        raise ValueError("Expected a single valid output filename without a directory")
    return name


def child_path(directory: Path, name: str) -> Path:
    path = directory / output_name(name)
    if path.is_symlink() or path.resolve() != directory.resolve() / name:
        raise ValueError("Refusing a redirected output path")
    return path


def versioned_target(out_dir: Path, name: str, extension: str, overwrite: bool = False) -> Path:
    output_name(name)
    target = child_path(out_dir, f"{name}.{extension}")
    version = 2
    while not overwrite and target.exists():
        target = child_path(out_dir, f"{name}_v{version}.{extension}")
        version += 1
    return target
