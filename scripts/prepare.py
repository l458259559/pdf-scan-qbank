#!/usr/bin/env python3
"""扫描件/图片版 PDF 预检、逐页高清渲染与插图候选框检测。

输出：
  <work>/manifest.json                    每页类型判定、文字层统计、渲染图、图块候选
  <work>/pages/page-0001.png              逐页渲染图（扫描页默认 300 DPI）
  <work>/figure_candidates/page-0001-figures.png  标有 F-p1-1 / F-p1-2 候选框的核对图
  <work>/text_layer/page-0001.txt         有文字层页面的文本（供交叉核对）

用法：
  python3 prepare.py input.pdf --work work --dpi 220 --scan-dpi 300
  python3 prepare.py input.pdf --work work --only-pages 3,7 --dpi 300
  python3 prepare.py input.pdf --work work --no-figures
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

try:
    import fitz  # PyMuPDF
except ImportError:
    sys.exit("缺少 PyMuPDF：pip install pymupdf")
try:
    import cv2
except ImportError:
    cv2 = None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def page_kind(char_count: int, image_ratio: float) -> str:
    if char_count < 20:
        return "scan"
    if char_count >= 80 and image_ratio < 0.35:
        return "text"
    return "mixed"


def load_font(size: int):
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def estimate_line_height(binary: np.ndarray) -> float:
    """用水平投影估计正文单行高度，用于排除文字行被误判为插图。"""
    row_density = (binary > 0).mean(axis=1)
    active = row_density > 0.015
    runs = []
    start = None
    for idx, val in enumerate(active):
        if val and start is None:
            start = idx
        elif not val and start is not None:
            runs.append(idx - start)
            start = None
    if start is not None:
        runs.append(len(active) - start)
    runs = [r for r in runs if 4 <= r <= 120]
    return float(np.median(runs)) if runs else 18.0


def detect_figure_candidates(png_path: Path, out_path: Path, page_no: int) -> list:
    """检测可能的插图区域（候选，必须由视觉确认），并输出带编号的核对图。"""
    if cv2 is None:
        return []
    img = cv2.imread(str(png_path))
    if img is None:
        return []
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    binary = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 12
    )
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    cleaned = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel, iterations=1)
    line_h = estimate_line_height(binary)

    contours, _ = cv2.findContours(cleaned, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    for cnt in contours:
        x, y, bw, bh = cv2.boundingRect(cnt)
        area = bw * bh
        ratio = area / max(1, h * w)
        if not (0.004 <= ratio <= 0.55):
            continue
        if bw < 0.06 * w or bh < 0.035 * h:
            continue
        if bh < 1.8 * line_h and bw / max(1, bh) > 6.0:
            continue
        if bw > 0.92 * w and bh > 0.85 * h:
            continue
        boxes.append((x, y, bw, bh))

    # 线段图 / 数轴：由长水平直线构成，容易被误判成文字行，按「长水平线簇」补检
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, int(w * 0.12)), 1))
    hlines = cv2.morphologyEx(binary, cv2.MORPH_OPEN, h_kernel, iterations=1)
    h_contours, _ = cv2.findContours(hlines, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    segments = []
    for cnt in h_contours:
        x, y, bw, bh = cv2.boundingRect(cnt)
        if bw > 0.14 * w and bh <= 10:
            segments.append((x, y, x + bw, y + bh))
    segments.sort(key=lambda s: s[1])
    clusters = []
    for seg in segments:
        placed = False
        for i, cl in enumerate(clusters):
            if abs(seg[1] - (cl[1] + cl[3]) / 2) < 0.055 * h:
                clusters[i] = (min(cl[0], seg[0]), min(cl[1], seg[1]),
                               max(cl[2], seg[2]), max(cl[3], seg[3]))
                placed = True
                break
        if not placed:
            clusters.append(seg)
    for x0, y0, x1, y1 in clusters:
        pad_y = max(18, int(h * 0.012))
        boxes.append((x0, max(0, y0 - pad_y), x1 - x0, min(h, y1 + pad_y) - max(0, y0 - pad_y)))

    boxes = sorted(boxes, key=lambda b: b[0] * b[1])
    merged = []
    for x, y, bw, bh in boxes:
        x2, y2 = x + bw, y + bh
        hit = False
        for i, (mx, my, mx2, my2) in enumerate(merged):
            ix = max(0, min(x2, mx2) - max(x, mx))
            iy = max(0, min(y2, my2) - max(y, my))
            if ix * iy > 0.35 * min(bw * bh, (mx2 - mx) * (my2 - my)):
                merged[i] = (min(x, mx), min(y, my), max(x2, mx2), max(y2, my2))
                hit = True
                break
        if not hit:
            merged.append((x, y, x2, y2))

    merged = [
        b for b in merged
        if not ((b[3] - b[1]) < 1.8 * line_h and (b[2] - b[0]) / max(1, b[3] - b[1]) > 6.0)
    ]
    merged = sorted(merged, key=lambda b: (b[1], b[0]))

    font_size = max(18, int(h * 0.014))
    font = load_font(font_size)
    vis = Image.open(png_path).convert("RGB")
    draw = ImageDraw.Draw(vis)
    figures = []
    for idx, (x0, y0, x1, y1) in enumerate(merged, start=1):
        fid = f"F-p{page_no}-{idx}"
        bbox = [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)]
        figures.append({"id": fid, "page": page_no, "bbox": bbox, "confirmed": False})
        draw.rectangle([x0, y0, x1, y1], outline=(220, 40, 40), width=3)
        tw = draw.textbbox((0, 0), fid, font=font)[2] + 10
        ty = max(0, y0 - font_size - 8)
        draw.rectangle([x0, ty, x0 + tw, ty + font_size + 6], fill=(220, 40, 40))
        draw.text((x0 + 5, ty + 2), fid, fill=(255, 255, 255), font=font)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    vis.save(str(out_path))
    return figures


def main() -> int:
    ap = argparse.ArgumentParser(description="扫描件 PDF 预检、逐页渲染与插图候选检测")
    ap.add_argument("pdf", type=Path, help="输入 PDF 路径")
    ap.add_argument("--work", type=Path, default=Path("work"), help="工作目录")
    ap.add_argument("--dpi", type=int, default=220, help="普通页渲染 DPI")
    ap.add_argument("--scan-dpi", type=int, default=300, help="扫描页渲染 DPI")
    ap.add_argument("--only-pages", default="", help="仅渲染指定页，逗号分隔，1-based")
    ap.add_argument("--no-figures", action="store_true", help="跳过插图候选检测")
    args = ap.parse_args()

    if not args.pdf.is_file():
        sys.exit(f"找不到 PDF：{args.pdf}")

    pages_dir = args.work / "pages"
    text_dir = args.work / "text_layer"
    fig_dir = args.work / "figure_candidates"
    pages_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)

    only = set()
    if args.only_pages.strip():
        only = {int(x) for x in args.only_pages.split(",") if x.strip()}

    doc = fitz.open(str(args.pdf))
    if doc.is_encrypted:
        sys.exit("PDF 已加密，请先解密后再处理")

    manifest = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "document": {
            "name": args.pdf.name,
            "path": str(args.pdf.resolve()),
            "sha256": sha256_file(args.pdf),
            "total_pages": len(doc),
        },
        "strategy": "",
        "pages": [],
    }

    kind_counts = {"scan": 0, "text": 0, "mixed": 0}
    for i, page in enumerate(doc, start=1):
        text = page.get_text("text").strip()
        char_count = len("".join(text.split()))
        rect = page.rect
        area = max(rect.width * rect.height, 1.0)
        img_area = sum(
            max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
            for b in (blk["bbox"] for blk in page.get_text("dict")["blocks"] if blk.get("type") == 1)
        )
        image_ratio = round(min(1.0, img_area / area), 3)
        kind = page_kind(char_count, image_ratio)
        kind_counts[kind] += 1

        if only and i not in only:
            continue

        dpi = args.scan_dpi if kind == "scan" else args.dpi
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        png_path = pages_dir / f"page-{i:04d}.png"
        pix.save(str(png_path))

        txt_path = None
        if char_count >= 20:
            txt_path = text_dir / f"page-{i:04d}.txt"
            txt_path.write_text(text, encoding="utf-8")

        figures = []
        fig_vis = None
        if not args.no_figures:
            fig_vis = fig_dir / f"page-{i:04d}-figures.png"
            figures = detect_figure_candidates(png_path, fig_vis, i)

        manifest["pages"].append({
            "page": i,
            "kind": kind,
            "char_count": char_count,
            "image_ratio": image_ratio,
            "dpi": dpi,
            "width_px": pix.width,
            "height_px": pix.height,
            "image": str(png_path.resolve()),
            "text_layer": str(txt_path.resolve()) if txt_path else None,
            "figure_preview": str(fig_vis.resolve()) if fig_vis else None,
            "figure_candidates": figures,
        })

    total = max(1, len(doc))
    if kind_counts["scan"] / total >= 0.8:
        manifest["strategy"] = "scan_visual_first"
    elif kind_counts["text"] / total >= 0.8:
        manifest["strategy"] = "native_text_crosscheck"
    else:
        manifest["strategy"] = "hybrid_page_wise"

    manifest["page_kind_counts"] = kind_counts
    manifest["figure_warning"] = (
        "插图候选框由 CV 启发式给出，仅作定位锚点；必须用 figure_preview 视觉确认归属后再绑定题目。"
    )

    out = args.work / "manifest.json"
    if only and out.is_file():
        old = json.loads(out.read_text(encoding="utf-8"))
        by_page = {p["page"]: p for p in old.get("pages", [])}
        by_page.update({p["page"]: p for p in manifest["pages"]})
        manifest["pages"] = [by_page[k] for k in sorted(by_page)]
        manifest["document"] = old["document"]
        manifest["strategy"] = old.get("strategy", manifest["strategy"])
        manifest["page_kind_counts"] = old.get("page_kind_counts", kind_counts)

    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "manifest": str(out.resolve()),
        "strategy": manifest["strategy"],
        "page_kind_counts": kind_counts,
        "rendered": len(manifest["pages"]),
        "figure_candidates_total": sum(len(p["figure_candidates"]) for p in manifest["pages"]),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
