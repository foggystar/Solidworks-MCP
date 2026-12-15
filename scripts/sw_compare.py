"""Compare two in-memory vision snapshots from one stdio session."""
import base64
from io import BytesIO


def compare(before, after, required, forbidden):
    from PIL import Image, ImageChops

    if before["meta"]["view_key"] != after["meta"]["view_key"]:
        raise ValueError("文档、配置、视角或窗口已变化，请恢复原视图或重新记录基准")

    def pixels(frame):
        with Image.open(BytesIO(base64.b64decode(frame["png"], validate=True))) as image:
            return image.convert("RGB")

    a, b = pixels(before), pixels(after)
    resampled = a.size != b.size
    if resampled:
        if before["meta"].get("source_size") != after["meta"].get("source_size"):
            raise ValueError("源窗口尺寸变化，请恢复原窗口")
        # PNG byte budgets can downsample the two images by different amounts.
        size = tuple(min(x, y) for x, y in zip(a.size, b.size))
        a, b = (im.resize(size, Image.Resampling.LANCZOS) for im in (a, b))
    r, g, blue = ImageChops.difference(a, b).split()
    strongest = ImageChops.lighter(ImageChops.lighter(r, g), blue)
    mask = strongest.point(lambda value: 255 if value > 8 else 0)
    w, h = mask.size
    bounds = mask.getbbox()
    region = [v / side for v, side in zip(bounds, (w, h, w, h))] if bounds else None
    output = BytesIO()
    mask.convert("1", dither=Image.Dither.NONE).save(output, "PNG")

    old, new = before["audit"], after["audit"]
    names = {f["name"] for f in old["features"]}
    current = {f["name"] for f in new["features"]}
    unmet = ["缺少 " + n for n in required if n not in current]
    unmet += ["仍存在 " + n for n in forbidden if n in current]
    changes = {key: {"before": old.get(key), "after": new.get(key)}
               for key in ("equations", "sketches", "needs_rebuild", "feature_issues", "unit_system", "components")
               if old.get(key) != new.get(key)}
    meta = dict(title=after["meta"].get("title"), size=mask.size, changed_region=region, resampled=resampled,
                changed_fraction=mask.histogram()[255] / (w * h), added=sorted(current - names),
                removed=sorted(names - current), changes=changes, unmet=unmet,
                audit_status=new.get("status"), errors=new.get("errors", []),
                image="白色为像素变化区，包含界面变化。名称检查不证明几何和设计意图正确。")
    return {"meta": meta, "png": base64.b64encode(output.getvalue()).decode("ascii")}
