#!/usr/bin/env python3
"""按题目 bbox 裁出证据图、题-图绑定 bundle 与带框核对图。

对配图题最关键的输出是 bundles/<QID>_bundle.png：把题干裁图与该题归属的全部插图
纵向拼成一张图，供视觉回读核对「题和图是否真的对应、是否漏图/串图」。

用法：
  python3 crop_evidence.py --bank work/qbank.raw.json --manifest work/manifest.json --out output
"""
import argparse
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def load_font(size: int):
    for candidate in (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def to_px_box(bbox, width, height, pad=8):
    x0 = clamp(float(bbox[0]) * width - pad, 0, width)
    y0 = clamp(float(bbox[1]) * height - pad, 0, height)
    x1 = clamp(float(bbox[2]) * width + pad, 0, width)
    y1 = clamp(float(bbox[3]) * height + pad, 0, height)
    if x1 - x0 < 4 or y1 - y0 < 4:
        raise ValueError(f"无效的 bbox：{bbox}")
    return (int(x0), int(y0), int(x1), int(y1))


def stack_bundle(parts: list, out_path: Path, font):
    """将 [(label, Image), ...] 纵向拼接为一张核对图。"""
    if not parts:
        return
    width = max(im.width for _, im in parts)
    gap = 10
    total_h = sum(im.height + (34 if label else 0) for label, im in parts) + gap * (len(parts) - 1)
    canvas = Image.new("RGB", (width, total_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    y = 0
    for label, im in parts:
        if label:
            draw.rectangle([0, y, width, y + 32], fill=(35, 55, 85))
            draw.text((10, y + 3), label, fill=(255, 255, 255), font=font)
            y += 34
        canvas.paste(im, ((width - im.width) // 2, y))
        y += im.height + gap
    canvas.save(str(out_path))


def main() -> int:
    ap = argparse.ArgumentParser(description="裁切题目证据图、题-图 bundle 与核对标注图")
    ap.add_argument("--bank", type=Path, required=True, help="题库 JSON（含 source.bbox / source.figures）")
    ap.add_argument("--manifest", type=Path, required=True, help="prepare.py 输出的 manifest.json")
    ap.add_argument("--out", type=Path, default=Path("output"), help="输出目录")
    args = ap.parse_args()

    bank = json.loads(args.bank.read_text(encoding="utf-8"))
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    pages = {p["page"]: p["image"] for p in manifest["pages"]}

    ev_dir = args.out / "evidence"
    bundle_dir = args.out / "bundles"
    rv_dir = args.out / "review"
    for d in (ev_dir, bundle_dir, rv_dir):
        d.mkdir(parents=True, exist_ok=True)

    font = load_font(20)
    label_font = load_font(24)
    img_cache = {}
    index = {}
    errors = []
    page_boxes = {}

    def get_image(page_no):
        if page_no not in pages:
            raise FileNotFoundError(f"manifest 中缺少第 {page_no} 页渲染图，请先运行 prepare.py")
        if page_no not in img_cache:
            img_cache[page_no] = Image.open(pages[page_no]).convert("RGB")
        return img_cache[page_no]

    def crop(page_no, bbox, pad=8):
        img = get_image(int(page_no))
        return img.crop(to_px_box(bbox, img.width, img.height, pad=pad))

    for q in bank.get("questions", []):
        qid = q.get("id", "UNKNOWN")
        src = q.get("source", {})
        entry = {"id": qid, "stem": None, "answer": None, "figures": [], "bundle": None}

        # 1) 题干与答案证据
        for role, page_key, box_key in (
            ("stem", "page", "bbox"),
            ("answer", "answer_page", "answer_bbox"),
        ):
            page_no, bbox = src.get(page_key), src.get(box_key)
            if not page_no or not bbox:
                continue
            try:
                im = crop(page_no, bbox)
                out = ev_dir / f"{qid}_{role}_p{int(page_no):04d}.png"
                im.save(str(out))
                entry[role] = str(out.resolve())
            except Exception as exc:  # noqa: BLE001
                errors.append({"id": qid, "role": role, "error": str(exc)})

        # 2) 归属插图：source.figures = [{id, page, bbox, role, option_key, caption}]
        bundle_parts = []
        if entry["stem"]:
            bundle_parts.append((f"{qid} 题干与选项（p{src.get('page')}）", Image.open(entry["stem"]).convert("RGB")))
        for fig in src.get("figures", []):
            fid = fig.get("id", f"fig-{len(entry['figures']) + 1}")
            fpage, fbbox = fig.get("page", src.get("page")), fig.get("bbox")
            if not fbbox:
                errors.append({"id": qid, "role": "figure", "figure": fid, "error": "缺少 bbox"})
                continue
            try:
                im = crop(fpage, fbbox, pad=6)
                out = ev_dir / f"{qid}_fig_{fid}.png"
                im.save(str(out))
                role = fig.get("role", "stem_figure")
                caption = fig.get("caption", "")
                entry["figures"].append({
                    "id": fid, "role": role, "page": fpage,
                    "option_key": fig.get("option_key"), "caption": caption,
                    "path": str(out.resolve()),
                })
                bundle_parts.append((f"{qid} 配图 {fid}｜{role}｜{caption}", im))
                page_boxes.setdefault(int(fpage), []).append(
                    (qid, fbbox, "figure", f"{fid}←{qid}")
                )
            except Exception as exc:  # noqa: BLE001
                errors.append({"id": qid, "role": "figure", "figure": fid, "error": str(exc)})

        if entry["stem"] or entry["figures"]:
            bundle_path = bundle_dir / f"{qid}_bundle.png"
            stack_bundle(bundle_parts, bundle_path, font)
            entry["bundle"] = str(bundle_path.resolve())

        index[qid] = entry
        if src.get("page") and src.get("bbox"):
            page_boxes.setdefault(int(src["page"]), []).append((qid, src["bbox"], "stem", qid))
        ap_, ab_ = src.get("answer_page"), src.get("answer_bbox")
        if ap_ and ab_:
            page_boxes.setdefault(int(ap_), []).append((qid, ab_, "answer", qid))

    # 3) 逐页带框核对图：红=题干，蓝=答案，绿=归属插图
    colors = {"stem": (220, 40, 40), "answer": (20, 120, 220), "figure": (20, 160, 70)}
    annotated = []
    for page_no, items in sorted(page_boxes.items()):
        try:
            img = get_image(page_no).copy()
            draw = ImageDraw.Draw(img)
            for qid, bbox, role, label in items:
                box = to_px_box(bbox, img.width, img.height, pad=0)
                color = colors.get(role, (120, 120, 120))
                draw.rectangle(box, outline=color, width=4)
                tw = max(80, draw.textbbox((0, 0), label, font=label_font)[2] + 10)
                ty = max(0, box[1] - 30)
                draw.rectangle([box[0], ty, box[0] + tw, ty + 30], fill=color)
                draw.text((box[0] + 5, ty + 2), label, fill=(255, 255, 255), font=label_font)
            out = rv_dir / f"page-{page_no:04d}-annotated.png"
            img.save(str(out))
            annotated.append(str(out.resolve()))
        except Exception as exc:  # noqa: BLE001
            errors.append({"id": "PAGE-ANNOTATION", "page": page_no, "error": str(exc)})

    result = {
        "evidence_index": str((ev_dir / "evidence_index.json").resolve()),
        "questions_with_evidence": sum(1 for v in index.values() if v["stem"]),
        "questions_with_figures": sum(1 for v in index.values() if v["figures"]),
        "bundles": sum(1 for v in index.values() if v["bundle"]),
        "annotated_pages": annotated,
        "errors": errors,
    }
    (ev_dir / "evidence_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
