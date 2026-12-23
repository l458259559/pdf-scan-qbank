---
name: pdf-scan-qbank
description: >-
  把扫描件/图片版 PDF（尤其是小学数学配图题、试卷、讲义）高准确度转成结构化题库。
  核心机制：逐页高清渲染 + 插图候选框检测 + 题-图绑定 + 逐题「题干+配图」bundle 视觉回读 +
  硬校验隔离低置信度题目。当用户说「把这份 PDF 做成题库」「扫描卷录入题库」「图片版试卷出题」
  「配图数学题整理成题库」「PDF 转题目 JSON/CSV/Excel」「把卷子里的图和题对上」时使用。
  产出：可入卷题库 JSON/CSV/Markdown、待复核队列、题图核对页 HTML 与逐页证据裁图。
license: MIT
metadata:
  version: "1.1-marvis"
  target: "Tencent Marvis Agent (NAS / Desktop)"
---

# 扫描件 PDF → 高准确度题库（配图题专用强化）

把扫描版 / 图片版 PDF 转成结构化题库，**首要目标不是题量，而是「题干、选项、答案、插图」四者严格对应**。
适用于小学数学配图题、几何/统计图/线段图试卷、拍照讲义与混合扫描件。

## 为什么这样做才准

普通做法是「PDF 抽文字 → 整篇丢给模型出题」，对扫描配图题会系统性出错：漏图、把相邻题的图配错、
选项图丢失、图内数字没读进题干、跨页题干与答案串行。本 Skill 用五道闸门控制：

1. **不靠单一 OCR**：逐页 300 DPI 渲染，交给多模态视觉逐页读取；本地 OCR 仅作可选交叉核对。
2. **插图先定位再绑定**：CV 给出插图候选框 `F-pX-n`，视觉确认后逐题绑定，明确处理一图多题、选项图、跨页图。
3. **证据锚定**：每题记录 `页码 + 题干 bbox + 插图 bbox + 逐字引文`，可回溯到原页。
4. **逐题 bundle 回读**：把「题干 + 本题全部归属插图」拼成一张图，逐题视觉核对题图对应，通过才设 `figure_verified=true`。
5. **硬校验隔离**：置信度、阻塞标记、图归属冲突、重复题任一不达标即进入 `review` 池，禁止入卷。

## 环境与依赖（Marvis / NAS 适配）

先做一次依赖自检（通过 Marvis 的 shell_executor 执行）：

```bash
python3 -c "import fitz, cv2, numpy, PIL, jsonschema; print('deps ok')"
```

若报 `ModuleNotFoundError`，执行 `python3 -m pip install --user pymupdf opencv-python-headless numpy pillow jsonschema`；
NAS 上若没有 sudo 权限，不要尝试 sudo，改用 `--user` 或让 Marvis 自行补装缺失依赖。
**不需要**安装中文 tesseract 语言包，主路径是 Marvis 的多模态图片识别能力；
只有需要交叉核对时才用 `text_layer/*.txt` 或本地 OCR。

## 工作目录与脚本路径

- 所有输入 PDF 与产出目录必须位于 **Marvis 已授权的文件夹**内（NAS 上先在「授权文件夹设置」里添加，
  并确保有读写权限），否则脚本会报权限错误。
- 在输入 PDF 同目录建立 `work/`（中间产物）与 `output/`（交付物）。
- 下文 `scripts/xxx.py` 指**本技能包根目录下的脚本**，实际执行时替换为技能的绝对路径，
  例如 `/vol1/@appshare/marvis-app/skills/pdf-scan-qbank/scripts/prepare.py`。

```
<input.pdf 所在目录>/
├── work/                    # 中间产物（manifest、逐页 PNG、qbank.raw.json）
└── output/                  # 交付物（accepted/review、evidence、bundles、review、CSV/MD/HTML）
```

## Marvis NAS 运行要点

- **AI 模式**：优先使用基础模式或效率模式（云端多模态），以保证逐页图片识别与图内数字读取的准确度；
  低配 NAS 的本地模式通常不具备同等视觉精度，不建议用于配图题。
- **视觉读取**：Phase 0/1/4 需要读取 PNG 图片，请用 Marvis 的图片识别能力**一次只读 1 张**，
  不要一次塞多页，否则分辨率与题图对应关系都会下降。
- **脚本执行**：用 Marvis 的 shell_executor / python_executor 执行本技能包内的 Python 脚本，
  命令中的路径使用 NAS 上的绝对路径，避免相对路径指错目录。

---

## Phase 0 — 预检与逐页渲染

```bash
python3 scripts/prepare.py "/abs/输入.pdf" --work work --scan-dpi 300 --dpi 220
```

读取 `work/manifest.json`：
- `strategy`：`scan_visual_first`（整份扫描）/ `hybrid_page_wise`（混合）/ `native_text_crosscheck`（文字型）
- 每页 `figure_candidates` 与 `figure_preview`（带 `F-pX-n` 编号框的图）

**先逐页视觉查看 `figure_preview`**（用 Marvis 的图片识别能力，一次只读 1 张图），确认候选框是否框全图形、是否把文字行误判成插图、
是否有漏检的图；记下每页实际的图编号与边界。这一步是防止「题图错位」的第一道锁。

若某页模糊或图太小，单独提高 DPI 重渲染：

```bash
python3 scripts/prepare.py "/abs/输入.pdf" --work work --only-pages 3,7 --scan-dpi 400
```

## Phase 1 — 逐页视觉读题（一次只看 1 页）

按 `references/prompts.md` 第 1 节，对 `work/pages/page-XXXX.png` 逐页调用视觉读取，记录：
题干、选项、卷面答案、解析、`bbox`、`source.figures[]`、`quote`、`confidence`、`flags`。

**硬性要求**：
- 一次只处理 1 页，禁止把多页拼图或整份 PDF 一次读完；
- 所有题必须来自图上确实可见的内容，读不清标 `[unclear]`，绝不猜测；
- 图中关键数值（边长、角度、坐标、刻度、份数）必须转写进 `stem` 或 `caption`；
- 遇到选项本身是图，用 `option_figure` + `option_key` 绑定，选项文本写 `[图]`。

把各页结果汇总成 `work/qbank.raw.json`，格式见 `references/schema.md`。

## Phase 2 — 题号连续性与跨页配对

- 按卷面题号排序，检查跳号；跳号时重读相邻页，确认是否跨页题干或漏读；
- 题干跨页时合并题干，`flags` 加 `cross_page`，`source.page` 记题干起始页；
- 答案在卷末时，按 `references/prompts.md` 第 2 节单独读答案表，按题号精确匹配，填 `answer_page` / `answer_bbox`；
  题干旁答案与答案表冲突时设 `answer_conflict`；找不到答案设 `answer=null` + `missing_answer`；
- 逐页看 `review/page-XXXX-annotated.png`（Phase 3 生成后）复核红框/绿框是否覆盖全部题目与插图。

## Phase 3 — 裁证据图与题-图 bundle

```bash
python3 scripts/crop_evidence.py \
  --bank work/qbank.raw.json --manifest work/manifest.json --out output
```

产出：
- `output/evidence/<QID>_stem_pXXXX.png`：题干与文字选项裁图
- `output/evidence/<QID>_fig_<FID>.png`：每题归属的单幅插图裁图
- `output/evidence/<QID>_answer_pXXXX.png`：答案裁图（若有）
- `output/bundles/<QID>_bundle.png`：**题干 + 本题全部归属插图拼图**（题图核对的核心）
- `output/review/page-XXXX-annotated.png`：红框题干 / 蓝框答案 / 绿框归属插图（标 `图号←题号`）

## Phase 4 — 逐题 bundle 视觉回读（配图题不得跳过）

对**每一道含配图题**，用 Marvis 的图片识别能力逐张看 `output/bundles/<QID>_bundle.png`（一次只读 1 张），按 `references/prompts.md` 第 3 节核对：
- 图是否确实属于本题（不是上一题/下一题的图）；
- 是否漏图、多图、裁切不完整；
- 图内数字与 `stem` / `caption` 转写是否一致；
- 题干、选项、答案是否逐字一致。

全部通过才把该题 `figure_verified` 设为 `true`；任何一项存疑则加相应 `flags`（如 `figure_conflict` /
`figure_unverified` / `unclear`）并在 `review_note` 写明，绝不强行放行。

无配图的纯文字题同样需要回读 `evidence/<QID>_stem_pXXXX.png` 抽查题干与答案。

## Phase 5 — 硬校验并拆分合格池

```bash
python3 scripts/validate_bank.py \
  --bank work/qbank.raw.json --manifest work/manifest.json \
  --evidence output/evidence/evidence_index.json --out output
```

输出：
- `output/qbank.accepted.json`：可入卷题池
- `output/qbank.review.json`：待人工复核队列（**默认禁止组卷**）
- `output/validation_report.json`：入卷门槛、逐题失败原因、图归属冲突清单

门槛要点：普通题 `confidence >= 0.90`，**配图题 `>= 0.92` 且必须 `figure_verified == true`**；
阻塞标记包括 `unclear`、`answer_conflict`、`no_evidence`、`duplicate`、`missing_answer`、
`figure_conflict`、`figure_missing`、`figure_unverified`。

若 `review` 比例偏高，优先修正 bbox 与图归属、重渲染模糊页后重跑 Phase 3~5，**不要靠调低阈值刷通过率**。

## Phase 6 — 导出交付物

```bash
python3 scripts/export_bank.py \
  --bank output/qbank.accepted.json --out output \
  --evidence output/evidence/evidence_index.json
python3 scripts/export_bank.py \
  --bank output/qbank.review.json --out output --prefix review \
  --evidence output/evidence/evidence_index.json
```

产出 `qbank.csv`（UTF-8 BOM，Excel 可直开）、`qbank.md`、`qbank_review.html`（单文件，内嵌每题题干+配图 bundle，
可肉眼验收题图对应）；review 池对应 `review.csv` / `review_review.html`。

最后把 `output/qbank_review.html` 与 `output/qbank.csv` 作为产出物交付给用户（给出 NAS 绝对路径，
并可附上文件），并在回复中给出：合格题数 / 待复核题数 / 配图题数 / 图归属冲突数 / 疑似漏读题号，
以及需要用户人工确认的条目。若确实无法辨认，如实列出，不编造。

---

## 准确性红线

- 不猜字符、不补图、不自行解答卷面未给答案的题；
- 标不出出处的题不得标 `official`；
- 插图归属存疑一律进 `review`，不进合格池；
- 不把低置信度题静默混入题库，不用调低阈值换取通过率；
- 每页渲染图与证据裁图保留在 `output/`，结论必须可回溯到原 PDF 页。
