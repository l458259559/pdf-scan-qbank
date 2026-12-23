#!/usr/bin/env python3
"""导出题库 CSV / Markdown / 单文件 HTML 题图核对页。

用法：
  python3 export_bank.py --bank output/qbank.accepted.json --out output
  python3 export_bank.py --bank output/qbank.review.json --out output --prefix review
"""
import argparse
import base64
import csv
import html
import json
from pathlib import Path

TYPE_LABEL = {
    "single_choice": "单选题",
    "multi_choice": "多选题",
    "true_false": "判断题",
    "fill_blank": "填空题",
    "short_answer": "简答题",
}


def rel_or_abs(path_str: str, base: Path) -> str:
    if not path_str:
        return ""
    p = Path(path_str)
    try:
        return p.relative_to(base.resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def data_uri(path_str: str) -> str:
    if not path_str or not Path(path_str).is_file():
        return ""
    raw = Path(path_str).read_bytes()
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def fmt_answer(q) -> str:
    a = q.get("answer")
    if isinstance(a, list):
        return "".join(str(x) for x in a)
    if isinstance(a, bool):
        return "正确" if a else "错误"
    return str(a if a is not None else "")


def fmt_options(q) -> str:
    opts = q.get("options") or {}
    return "  ".join(f"{k}. {v}" for k, v in sorted(opts.items()))


def main() -> int:
    ap = argparse.ArgumentParser(description="导出题库与题图核对页")
    ap.add_argument("--bank", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("output"))
    ap.add_argument("--evidence", type=Path, help="evidence_index.json")
    ap.add_argument("--prefix", default="qbank", help="输出文件名前缀")
    args = ap.parse_args()

    bank = json.loads(args.bank.read_text(encoding="utf-8"))
    questions = bank.get("questions", [])
    evidence = json.loads(args.evidence.read_text(encoding="utf-8")) if args.evidence and args.evidence.is_file() else {}
    args.out.mkdir(parents=True, exist_ok=True)

    # CSV
    csv_path = args.out / f"{args.prefix}.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["题号ID", "题型", "题干", "选项", "答案", "解析", "知识点", "PDF页码", "配图编号", "置信度", "原文引文", "复核说明"])
        for q in questions:
            src = q.get("source", {})
            figs = src.get("figures") or []
            w.writerow([
                q["id"], TYPE_LABEL.get(q.get("type"), q.get("type", "")),
                q.get("stem", ""), fmt_options(q), fmt_answer(q), q.get("explanation", ""),
                " / ".join(q.get("knowledge_points") or []), src.get("page", ""),
                " / ".join(x["id"] for x in figs), q.get("confidence", ""),
                src.get("quote", ""), q.get("review_note", ""),
            ])

    # Markdown
    md_path = args.out / f"{args.prefix}.md"
    lines = [f"# {bank.get('document', {}).get('name', '题库')} · {args.prefix}", ""]
    for q in questions:
        src = q.get("source", {})
        figs = src.get("figures") or []
        lines.append(f"## {q['id']}（{TYPE_LABEL.get(q.get('type'), q['type'])}）")
        lines.append("")
        lines.append(q.get("stem", ""))
        lines.append("")
        if q.get("options"):
            lines.append(fmt_options(q))
            lines.append("")
        for fig in figs:
            p = rel_or_abs(evidence.get(q["id"], {}).get("bundle", ""), args.out)
            if p:
                lines.append(f"![{fig['id']}]({p})")
                lines.append("")
            elif fig.get("caption"):
                lines.append(f"> 配图 {fig['id']}：{fig['caption']}")
                lines.append("")
        lines.append(f"- **答案**：{fmt_answer(q)}")
        if q.get("explanation"):
            lines.append(f"- **解析**：{q['explanation']}")
        lines.append(f"- **出处**：p{src.get('page')}｜置信度 {q.get('confidence')}" + (f"｜{q['review_note']}" if q.get("review_note") else ""))
        lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")

    # 单文件 HTML 题图核对页
    cards = []
    for q in questions:
        src = q.get("source", {})
        ev = evidence.get(q["id"], {})
        bundle = data_uri(ev.get("bundle", ""))
        fig_tags = "".join(
            f'<span class="tag">{html.escape(f["id"])} · {html.escape(f.get("role", "stem_figure"))}</span>'
            for f in (src.get("figures") or [])
        )
        img_html = f'<img src="{bundle}" alt="题图核对图"/>' if bundle else '<div class="warn">无 bundle 核对图</div>'
        cards.append(f"""
<article class="card" id="{html.escape(q['id'])}">
  <div class="head"><span class="qid">{html.escape(q['id'])}</span>
    <span class="type">{html.escape(TYPE_LABEL.get(q.get('type'), q.get('type', '')))}</span>
    <span class="conf">置信度 {q.get('confidence')}</span>
    <span class="page">p{src.get('page', '?')}</span></div>
  <div class="stem">{html.escape(q.get('stem', ''))}</div>
  {('<div class="opts">' + html.escape(fmt_options(q)) + '</div>') if q.get('options') else ''}
  <div class="figs">{fig_tags or '<span class="tag muted">无配图</span>'}</div>
  <div class="bundle">{img_html}</div>
  <div class="ans"><b>答案：</b>{html.escape(fmt_answer(q))}
      {('<br/><b>解析：</b>' + html.escape(q['explanation'])) if q.get('explanation') else ''}
      {('<br/><b>出处引文：</b>' + html.escape(src.get('quote', ''))) if src.get('quote') else ''}
      {('<br/><b class="warn">复核原因：</b>' + html.escape(q['review_note'])) if q.get('review_note') else ''}</div>
</article>""")

    doc_html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"/>
<title>{html.escape(bank.get('document', {}).get('name', '题库'))} · 题图核对页</title>
<style>
body{{font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;margin:24px;background:#f6f7f9;color:#1f2937}}
h1{{font-size:20px}} .meta{{color:#6b7280;font-size:13px;margin-bottom:18px}}
.card{{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:16px;margin-bottom:16px}}
.head{{display:flex;gap:10px;align-items:center;margin-bottom:10px;font-size:13px}}
.qid{{font-weight:700;color:#111827}} .type,.conf,.page,.tag{{background:#eef2ff;color:#3730a3;padding:2px 8px;border-radius:5px;font-size:12px}}
.conf{{background:#ecfdf5;color:#065f46}} .page{{background:#f3f4f6;color:#374151}}
.tag.muted{{background:#f3f4f6;color:#6b7280}}
.stem{{font-size:15px;line-height:1.7;white-space:pre-wrap}} .opts{{margin:8px 0;color:#374151;white-space:pre-wrap}}
.figs{{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}}
.bundle{{margin:10px 0;border:1px dashed #cbd5e1;border-radius:6px;padding:8px;background:#fafafa}}
.bundle img{{max-width:100%;height:auto;display:block}} .ans{{font-size:13px;color:#374151;line-height:1.7}}
.warn{{color:#b91c1c;font-size:12px}}
</style></head><body>
<h1>{html.escape(bank.get('document', {}).get('name', '题库'))} · {html.escape(args.prefix)}</h1>
<div class="meta">共 {len(questions)} 题 · 配图题 {sum(1 for q in questions if q.get('source', {}).get('figures'))} 题 · 每题展示「题干 + 归属插图」原页裁图用于肉眼验收</div>
{''.join(cards)}
</body></html>"""
    html_path = args.out / f"{args.prefix}_review.html"
    html_path.write_text(doc_html, encoding="utf-8")

    print(json.dumps({
        "count": len(questions),
        "csv": str(csv_path.resolve()),
        "markdown": str(md_path.resolve()),
        "html_review": str(html_path.resolve()),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
