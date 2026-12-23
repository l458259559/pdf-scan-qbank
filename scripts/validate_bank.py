#!/usr/bin/env python3
"""题库契约校验、题-图绑定审计与合格池 / 待复核池拆分。

用法：
  python3 validate_bank.py --bank work/qbank.raw.json --manifest work/manifest.json \
      --evidence output/evidence/evidence_index.json --out output
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

try:
    import jsonschema
except ImportError:
    jsonschema = None

QUESTION_SCHEMA = {
    "type": "object",
    "required": ["id", "source_type", "type", "stem", "answer", "confidence", "source"],
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "source_type": {"enum": ["official", "practice"]},
        "type": {"enum": ["single_choice", "multi_choice", "true_false", "fill_blank", "short_answer"]},
        "stem": {"type": "string", "minLength": 2},
        "options": {"type": "object", "minProperties": 2},
        "answer": {},
        "explanation": {"type": "string"},
        "knowledge_points": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "figure_verified": {"type": "boolean"},
        "source": {
            "type": "object",
            "required": ["file", "page", "bbox", "quote"],
            "properties": {
                "file": {"type": "string"},
                "page": {"type": "integer", "minimum": 1},
                "printed_page": {"type": "string"},
                "bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                "quote": {"type": "string"},
                "answer_page": {"type": "integer", "minimum": 1},
                "answer_bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                "figure_binding_rule": {"enum": ["proximity", "explicit", "shared", "cross_page"]},
                "figures": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["id", "bbox"],
                        "properties": {
                            "id": {"type": "string"},
                            "page": {"type": "integer", "minimum": 1},
                            "bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                            "role": {"enum": ["stem_figure", "option_figure", "shared_figure", "answer_figure"]},
                            "option_key": {"type": "string"},
                            "caption": {"type": "string"},
                        },
                    },
                },
            },
        },
        "flags": {"type": "array", "items": {"type": "string"}},
        "review_note": {"type": "string"},
    },
}

BLOCKING_FLAGS = {
    "unclear", "answer_conflict", "no_evidence", "duplicate",
    "missing_answer", "figure_conflict", "figure_missing", "figure_unverified",
}
NESSARY_FIGURE_FLAGS = {"figure_dependent", "figure_conflict", "figure_missing", "figure_unverified"}


def normalize_text(s: str) -> str:
    return re.sub(r"[\s，。、；：？！,.;:?!()（）\[\]【】\"'“”‘’]+", "", str(s))


def bbox_center(bbox):
    return ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)


def check_answer(q):
    t, ans = q.get("type"), q.get("answer")
    opts = q.get("options") or {}
    if t in ("single_choice", "multi_choice") and not opts:
        return "选择题缺少 options"
    if t == "single_choice":
        if not isinstance(ans, str) or ans not in opts:
            return f"单选答案 {ans!r} 不在选项键中"
    elif t == "multi_choice":
        if not isinstance(ans, list) or len(ans) < 2 or any(a not in opts for a in ans) or len(set(ans)) != len(ans):
            return f"多选答案 {ans!r} 与选项不一致"
    elif t == "true_false":
        if not isinstance(ans, (bool, str)) or (isinstance(ans, str) and ans not in {"正确", "错误", "对", "错", "T", "F", "true", "false"}):
            return f"判断题答案 {ans!r} 非法"
    elif t in ("fill_blank", "short_answer"):
        if not isinstance(ans, str) or not ans.strip():
            return "填空/简答题答案为空"
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="校验题库并拆分合格池/复核池")
    ap.add_argument("--bank", type=Path, required=True, help="qbank.raw.json")
    ap.add_argument("--manifest", type=Path, required=True, help="prepare.py 的 manifest.json")
    ap.add_argument("--evidence", type=Path, help="crop_evidence.py 的 evidence_index.json")
    ap.add_argument("--out", type=Path, default=Path("output"))
    ap.add_argument("--min-confidence", type=float, default=0.90)
    ap.add_argument("--figure-min-confidence", type=float, default=0.92)
    args = ap.parse_args()

    bank = json.loads(args.bank.read_text(encoding="utf-8"))
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    evidence = json.loads(args.evidence.read_text(encoding="utf-8")) if args.evidence and args.evidence.is_file() else {}
    pages = {p["page"]: p for p in manifest.get("pages", [])}
    questions = bank.get("questions", [])

    args.out.mkdir(parents=True, exist_ok=True)
    schema_errors = []
    if jsonschema:
        for q in questions:
            try:
                jsonschema.validate(q, QUESTION_SCHEMA)
            except jsonschema.ValidationError as exc:
                schema_errors.append({"id": q.get("id", "?"), "error": exc.message})
    else:
        for q in questions:
            for key in ("id", "source_type", "type", "stem", "answer", "confidence", "source"):
                if key not in q:
                    schema_errors.append({"id": q.get("id", "?"), "error": f"缺少必需字段 {key}"})

    if schema_errors:
        print(json.dumps({"fatal": "schema_error", "errors": schema_errors[:20]}, ensure_ascii=False, indent=2))
        return 2

    # 题号唯一性
    id_counts = defaultdict(int)
    for q in questions:
        id_counts[q["id"]] += 1

    # 图归属冲突：同一图被多题独占声明
    fig_owners = defaultdict(list)
    for q in questions:
        for fig in q.get("source", {}).get("figures", []):
            if fig.get("role", "stem_figure") == "stem_figure":
                fig_owners[fig["id"]].append(q["id"])

    # 重复题检测
    norm_stems = [normalize_text(q["stem"]) for q in questions]
    dup_flags = [False] * len(questions)
    for i in range(len(questions)):
        for j in range(i + 1, len(questions)):
            if len(norm_stems[i]) < 6 or len(norm_stems[j]) < 6:
                continue
            if norm_stems[i] == norm_stems[j] or SequenceMatcher(None, norm_stems[i], norm_stems[j]).ratio() >= 0.88:
                dup_flags[i] = dup_flags[j] = True

    accepted, review = [], []
    report = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "total": len(questions),
        "accepted": 0,
        "review": 0,
        "issues": [],
        "figure_conflicts": {k: v for k, v in fig_owners.items() if len(v) > 1},
    }

    for idx, q in enumerate(questions):
        issues = []
        flags = set(q.get("flags") or [])
        src = q.get("source", {})
        qid = q["id"]
        figures = src.get("figures") or []
        has_figure = bool(figures) or bool(flags & NESSARY_FIGURE_FLAGS)

        if id_counts[qid] > 1:
            issues.append("id 重复")
        ans_err = check_answer(q)
        if ans_err:
            issues.append(ans_err)

        if q.get("source_type") == "official" and not (src.get("quote") or "").strip():
            flags.add("no_evidence")
            issues.append("原文题缺少 source.quote")
        if src.get("page") not in pages:
            issues.append(f"source.page={src.get('page')} 不在 manifest 中")
        if dup_flags[idx]:
            flags.add("duplicate")
            issues.append("与同批次其他题高度相似")

        # 题-图绑定审计
        for fig in figures:
            fid = fig["id"]
            fpage = fig.get("page", src.get("page"))
            if fpage not in pages:
                issues.append(f"配图 {fid} 的页码不在 manifest 中")
                continue
            if fig.get("role", "stem_figure") == "stem_figure" and len(fig_owners.get(fid, [])) > 1:
                flags.add("figure_conflict")
                issues.append(f"配图 {fid} 被多道题独占：{fig_owners[fid]}")
            if fpage != src.get("page") and src.get("figure_binding_rule") != "cross_page":
                flags.add("figure_conflict")
                issues.append(f"配图 {fid} 在 p{fpage} 而题干在 p{src.get('page')}，未声明跨页绑定")
            if fpage == src.get("page") and src.get("bbox") and fig.get("role", "stem_figure") != "shared_figure":
                qc = bbox_center(src["bbox"])
                fc = bbox_center(fig["bbox"])
                if abs(qc[1] - fc[1]) > 0.55 or abs(qc[0] - fc[0]) > 0.75:
                    flags.add("figure_conflict")
                    issues.append(f"配图 {fid} 与题干距离过远，疑似串图")
            if fig.get("role") == "option_figure" and not fig.get("option_key"):
                issues.append(f"选项图 {fid} 缺少 option_key")

        if flags & {"figure_dependent"} and not figures:
            flags.add("figure_missing")
            issues.append("标记为依赖插图但 source.figures 为空")

        ev = evidence.get(qid, {})
        if args.evidence and args.evidence.is_file():
            if not ev.get("stem"):
                issues.append("缺少题干证据裁图")
            for fig in figures:
                if not any(f.get("id") == fig["id"] and f.get("path") for f in ev.get("figures", [])):
                    issues.append(f"配图 {fig['id']} 缺少证据裁图")
            if has_figure and not ev.get("bundle"):
                flags.add("figure_unverified")
                issues.append("缺少题-图 bundle 核对图")

        # 配图题必须完成 bundle 视觉回读核对
        if has_figure and q.get("figure_verified") is not True:
            flags.add("figure_unverified")
            issues.append("配图题未完成 bundle 视觉回读（figure_verified != true）")

        threshold = args.figure_min_confidence if has_figure else args.min_confidence
        if float(q["confidence"]) < threshold:
            issues.append(f"置信度 {q['confidence']} 低于阈值 {threshold}")
        blocked = sorted(flags & BLOCKING_FLAGS)
        if blocked:
            issues.append("阻塞标记：" + ", ".join(blocked))

        q["flags"] = sorted(flags)
        q["status"] = "accepted" if not issues else "review"
        q["review_note"] = "；".join(issues) if issues else ""
        (accepted if not issues else review).append(q)
        if issues:
            report["issues"].append({"id": qid, "status": "review", "reasons": issues})

    report["accepted"] = len(accepted)
    report["review"] = len(review)
    report["figure_questions"] = sum(1 for q in questions if q.get("source", {}).get("figures"))
    report["gate"] = {
        "min_confidence": args.min_confidence,
        "figure_min_confidence": args.figure_min_confidence,
        "figure_verified_required": True,
        "blocking_flags": sorted(BLOCKING_FLAGS),
    }

    def dump(path, items):
        out = dict(bank)
        out["questions"] = items
        path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    dump(args.out / "qbank.accepted.json", accepted)
    dump(args.out / "qbank.review.json", review)
    (args.out / "validation_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({
        "total": report["total"],
        "accepted": report["accepted"],
        "review": report["review"],
        "figure_questions": report["figure_questions"],
        "figure_conflicts": report["figure_conflicts"],
        "report": str((args.out / "validation_report.json").resolve()),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
