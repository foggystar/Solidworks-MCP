"""Read local native files serially in a specific running instance; never save CAD data."""
from collections import Counter
from contextlib import contextmanager
import html
import json
import os
from pathlib import Path
from time import monotonic
from uuid import uuid4

from ..sw_camera import check_active
from ..sw_com import CommandRestoreError
from ..sw_inspection import configuration, inspect_model
from ..sw_live_preview import _same_document, get_com_member as read
from .native import dimensions, end_conditions, native_reads, optional, SKETCH

TYPES = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}


class StopReview(RuntimeError):
    """Stop before touching another window."""


def local_path(value, directory=False):
    path = Path(value)
    if not path.is_absolute() or str(path).startswith(("//", "\\\\")):
        raise ValueError("请输入本地绝对路径")
    if os.name == "nt" and ":" in str(path)[2:]:
        raise ValueError("不支持备用数据流")
    path = path.resolve(strict=True)
    if str(path).startswith(("//", "\\\\")):
        raise ValueError("不支持网络路径")
    if directory:
        if not path.is_dir() or path == path.parent:
            raise ValueError("请选择具体项目目录")
    elif not path.is_file() or path.name.startswith("~$") or path.suffix.lower() not in TYPES:
        raise ValueError("仅接受原生零件、装配体或工程图，不支持锁文件")
    return path


def project_paths(root, recursive):
    result = []
    for parent, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if recursive and not d.startswith((".", "~$", "_backup"))
                   and d.casefold() not in {"backup", "backups", "备份"}
                   and (Path(parent)/d).resolve() == Path(parent)/d]
        for name in names:
            f = Path(parent)/name
            if (f.suffix.lower() in TYPES and not name.startswith("~$")
                    and not f.is_symlink() and f.resolve().is_relative_to(root)):
                result.append(f)
        if len(result) > 10000:
            raise ValueError("目录超过 10000 个模型，请缩小范围")
    return sorted(result, key=lambda f: str(f).casefold())


def same(a, b):
    if a is None or b is None:
        return a is b
    return _same_document(a, b)


def _guard(sw, previous):
    active = read(sw, "ActiveDoc")
    if not same(active, previous):
        raise StopReview("活动文档发生变化，停止批量读取")
    if active is not None and read(active, "GetType") in (1, 2):
        check_active(sw, active)


def _activate(sw, doc):
    import pythoncom
    from win32com.client import VARIANT

    error = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    # swDontRebuildActiveDoc. Verify COM identity instead of trusting the title alone.
    current = sw.ActivateDoc3(read(doc, "GetTitle"), False, 1, error)
    if not same(current, doc) or not same(read(sw, "ActiveDoc"), doc):
        raise StopReview("不能安全激活目标文档，请先手动切换")


@contextmanager
def native_file(sw, path, visible):
    from ..sw_connect import open_document

    original = read(sw, "ActiveDoc")
    existing = list(read(sw, "GetDocuments") or ())
    for doc in existing:
        saved = read(doc, "GetPathName")
        if saved and Path(saved).resolve() == path:
            if read(doc, "GetSaveFlag"):
                raise ValueError("文档有未保存更改，跳过以免与磁盘版本混淆")
            # Do not turn hidden assembly components into open tabs.
            switch = (visible and original is not None and not same(original, doc)
                      and bool(read(doc, "Visible")))
            if switch:
                _activate(sw, doc)
            try:
                yield doc, "open_document"
            finally:
                if switch:
                    _guard(sw, doc)
                    if read(doc, "GetSaveFlag"):
                        raise StopReview("用户修改了当前文档，已暂停")
                    _activate(sw, original)
            return
        if (saved and Path(saved).name.casefold() == path.name.casefold()) or (
                not saved and read(doc, "GetTitle").casefold() in {path.stem.casefold(), path.name.casefold()}):
            raise ValueError("存在同名文档，无法安全打开另一文件")
    doc_type = TYPES[path.suffix.lower()]
    previous = bool(read(sw, "GetDocumentVisible", doc_type))
    try:
        if previous != visible:
            sw.DocumentVisible(visible, doc_type)
        doc = open_document(sw, str(path), read_only=True, silent=True, raise_on_error=True)
    finally:
        if previous != visible:
            sw.DocumentVisible(previous, doc_type)
    if (not read(doc, "IsOpenedReadOnly") or Path(read(doc, "GetPathName")).resolve() != path
            or any(same(doc, old) for old in existing)):
        raise StopReview("打开目标或只读状态不符，已停止，请检查窗口")
    title = read(doc, "GetTitle")
    try:
        if visible and not same(read(sw, "ActiveDoc"), doc):
            raise StopReview("未能在指定窗口显示文档")
        yield doc, "temporary_read_only"
    finally:
        if (read(doc, "GetSaveFlag") or read(doc, "GetTitle") != title
                or Path(read(doc, "GetPathName")).resolve() != path
                or (visible and not same(read(sw, "ActiveDoc"), doc))):
            raise StopReview("文档已切换或发生变化，保留窗口并暂停")
        sw.CloseDoc(title)


def snapshot(model, detail=False, fields=(), dimension_limit=200, full=False, mass_accuracy="default"):
    """One feature traversal for both project/active reads and file comparison."""
    fields = set(fields)
    if read(model, "GetType") == 3:
        result = dict(title=read(model, "GetTitle"), sheets=list(read(model, "GetSheetNames") or ()),
                      scope="sheet_names", delivery_verified=False)
        if fields:
            result.update(status="partial", unavailable_fields=sorted(fields))
        return result
    stamp, config = read(model, "GetUpdateStamp"), configuration(model)
    dims, ends, blocks, errors = {}, {}, {}, []
    truncated = False

    def visit(feature, name, code):
        nonlocal truncated
        if detail:
            if code in SKETCH:
                sketch = read(feature, "GetSpecificFeature2")
                for inst in read(sketch, "GetSketchBlockInstances") or ():
                    blocks[name + "/" + read(inst, "Name")] = optional(inst, "Scale2")
            conditions = end_conditions(feature)
            if conditions:
                ends[name] = conditions
        if truncated:
            return
        try:
            for d in dimensions(feature):
                key = d["name"] + "@" + d["owner"]
                if key in dims and dims[key] != d:
                    errors.append(f"同名尺寸不唯一：{key}")
                elif detail or len(dims) < dimension_limit:
                    dims[key] = d
                elif key not in dims:
                    truncated = True
                    break
        except Exception as exc:
            if detail:
                raise
            errors.append(f"{name}: {exc}")

    report = inspect_model(model, visit if detail or "dimensions" in fields else None)
    report["errors"].extend(errors)
    if detail:
        report.update(dimensions=dims, end_conditions=ends, block_scales=blocks)
    if fields:
        from ..sw_measure import collect_bounding_box, collect_mass_properties
        extra = dict(update_stamp=stamp, unavailable_fields=[])
        if "equation_dependencies" in fields:
            from ..sw_formula import inventory
            extra["equation_dependencies"] = inventory(report["equations"])
        if "feature_health" in fields:
            extra["feature_health"] = report["features"] if full else report["feature_issues"]
        if "sketch_state" in fields:
            extra["sketch_state"] = [s for s in report["sketches"] if full or s["state"] != "fully" or s["fix_count"]]
        if "dimensions" in fields:
            extra.update(dimensions=dims, dimensions_truncated=truncated)
            if errors or truncated:
                extra["unavailable_fields"].append("dimensions.complete")
        if "bounds_mm" in fields:
            box = collect_bounding_box(model)
            extra.update(bounds_mm=box, bounds_approximate=True)
            if box["size_mm"] is None:
                extra["unavailable_fields"].append("bounds_mm")
        metrics = fields & {"mass_g", "volume_mm3"}
        if metrics:
            mass = collect_mass_properties(model, accuracy=mass_accuracy)
            extra["mass_accuracy"] = mass_accuracy
            for key in sorted(metrics):
                extra[key] = mass[key]
                if mass[key] is None:
                    extra["unavailable_fields"].append(key)
            extra.update(material=mass["material"], material_assigned=mass["material_assigned"],
                         measurement_warnings=mass.get("warnings", []), measurement_errors=mass["errors"])
        if extra["unavailable_fields"] or errors:
            report["status"] = "partial"
        report["requested"] = extra
    if stamp != read(model, "GetUpdateStamp") or config != configuration(model):
        raise StopReview("采集过程中模型或配置发生变化")
    return report


def difference(before, after):
    changes = {}
    for key in ("configuration", "unit_system", "units", "equations", "sketches", "feature_issues",
                "needs_rebuild", "components", "sheets"):
        if before.get(key) != after.get(key):
            changes[key] = [before.get(key), after.get(key)]
    for key in ("dimensions", "end_conditions", "block_scales", "features"):
        a, b = before.get(key, {}), after.get(key, {})
        if key == "features":
            a, b = ({f["name"]: f["type"] for f in rows} for rows in (a, b))
        delta = {n: [a.get(n), b.get(n)] for n in sorted(set(a) | set(b))
                 if n not in a or n not in b or a[n] != b[n]}
        if delta:
            changes[key] = delta
    return dict(changes=changes, errors=[before.get("errors", []), after.get("errors", [])],
                note="按同名特征和尺寸初筛，值按左右排列。核对几何角色与配置，未比较实体等价性或公差。")


def summary(report):
    if "sheets" in report:
        return report
    sketches = report["sketches"]
    return dict(title=report["title"], configuration=report["configuration"], units=report["units"],
                status=report["status"], needs_rebuild=report["needs_rebuild"],
                feature_count=report["feature_count"], issues=report["feature_issues"],
                sketch_count=len(sketches), sketch_flags=[s for s in sketches if s["state"] != "fully" or s["fix_count"]],
                globals=report["globals"], global_states=report.get("global_states", {}),
                unused_globals=report.get("unused_globals"), errors=report["errors"],
                equation_warnings=report.get("equation_warnings", []),
                equation_review=report.get("equation_review"),
                component_count=len(report.get("components", [])), **report.get("requested", {}))


def page_summary(rows):
    return dict(files=len(rows),
                statuses=dict(Counter(r.get("status", "drawing") for r in rows)),
                sketches=sum(r.get("sketch_count", 0) for r in rows),
                flagged_sketches=sum(len(r.get("sketch_flags", [])) for r in rows))


def write_report(root, result):
    # New file in the selected project only. No remote assets or model-provided markup.
    path = root / ("solidworks-review-" + uuid4().hex[:12] + ".html")
    with path.open("x", encoding="utf-8") as f:
        f.write('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>SolidWorks 项目审查</title>'
                '<style>body{font:16px/1.6 system-ui;max-width:980px;margin:3em auto;padding:1em;color:#14393d}'
                'input{padding:.7em;width:90%}summary{cursor:pointer}details{border-bottom:1px solid #ccc;padding:1em}'
                'pre{white-space:pre-wrap;overflow-wrap:anywhere}</style><h1>SolidWorks 项目审查</h1>'
                '<p>本页只读结果，未执行重建或交付验收。工程图仅列图纸名。</p>'
                '<input aria-label="搜索" placeholder="搜索文件、状态、草图或特征" '
                'oninput="for(const d of document.querySelectorAll(\'details\')) d.hidden='
                '!d.textContent.toLowerCase().includes(this.value.toLowerCase())">')
        counts = page_summary(result["files"])
        f.write(f'<p>本页 {counts["files"]} 个文件，读取 {counts["sketches"]} 个草图，'
                f'其中 {counts["flagged_sketches"]} 个草图需复核。</p>')
        for row in result["files"]:
            f.write("<details><summary>" + html.escape(row["path"]) + " · " +
                    html.escape(row.get("status", "图纸")) + "</summary><pre>" +
                    html.escape(json.dumps(row, ensure_ascii=False, indent=2)) + "</pre></details>")
        f.write("</html>")
    return str(path)


def run_files(sw, action, visible, deadline, **options):
    before = read(sw, "ActiveDoc")
    _guard(sw, before)
    if action == "compare_models":
        paths = [local_path(options[key]) for key in ("left", "right")]
        if paths[0].suffix.lower() != paths[1].suffix.lower() or paths[0] == paths[1]:
            raise ValueError("请选择两个不同的同类型文件")
    else:
        root = local_path(options["directory"], directory=True)
        all_paths = project_paths(root, options["recursive"])
        start = options["offset"]
        paths = all_paths[start:start + options["limit"]]
    reports, sources = [], []
    for path in paths:
        if monotonic() >= deadline - 1:
            if action == "compare_models":
                raise TimeoutError("对比超时")
            break
        _guard(sw, before)
        try:
            with native_file(sw, path, visible) as (doc, source):
                with native_reads(sw):
                    report = snapshot(doc, detail=action == "compare_models",
                                      fields=options.get("fields") or (),
                                      mass_accuracy=options.get("mass_accuracy", "default"),
                                      dimension_limit=options.get("dimension_limit", 200),
                                      full=options.get("detail") == "full")
                sources.append(source)
                if action == "compare_models":
                    reports.append(report)
                else:
                    reports.append(dict(path=str(path.relative_to(root)), source=source, **summary(report)))
        except (StopReview, CommandRestoreError):
            raise
        except Exception as exc:
            if action == "compare_models":
                raise
            reports.append(dict(path=str(path.relative_to(root)), status="error", error=str(exc)))
        _guard(sw, before)
    if action == "compare_models":
        return dict(left=str(paths[0]), right=str(paths[1]), sources=sources,
                    configurations=[r.get("configuration") for r in reports], **difference(*reports))
    end = start + len(reports)
    result = dict(files=reports, page_summary=page_summary(reports), total=len(all_paths), offset=start,
                  next_offset=end if end < len(all_paths) else None, delivery_verified=False)
    if options["save_report"]:
        result["report_path"] = write_report(root, result)
    return result
