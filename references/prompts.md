# 视觉读题与题-图核对提示词

扫描件/图片版小学数学题禁止凭记忆或推测补题。每次视觉读取只处理 **1 页**（复杂页可再裁局部放大），
严格按下列提示词输出 JSON，不做额外解释。

## 1. 逐页读题（题干页，含题-图归属）

```
你是扫描小学数学试卷的结构化录入员。这一页有大量配图，题与图必须准确对应。
请仔细看这一页图片，输出纯 JSON（不要 Markdown 代码块）：

1. 逐题抄录本页每一道题：题号、题干、全部选项、卷面答案与解析（若有），逐字照抄，
   保留数字、单位、图形标注（边长、角度、坐标、份数、刻度）、标点符号；不确定的字用 [unclear]，绝不猜测。
2. 先读本页的插图候选框编号（如 F-p3-1、F-p3-2；若无编号则自行给出 F-p3-manual1…），
   核对每个框是否完整包住图形、是否误框了文字行，可按实际图形修正 bbox。
3. 为每道题列出 source.figures：只放**真正属于本题**的图：
   - 图在题干上方 → 归紧邻其下方的题；图在题干右侧 → 归同行题；图在题干下方 → 归紧邻其上方的题。
   - 一图服务多小题（如"看图回答(1)(2)(3)"）→ 复用同一 id，role 填 "shared_figure"。
   - 选项是图 → role 填 "option_figure" 并写 option_key（A/B/C/D），该选项文本写 "[图]"。
   - 图在下一页而题干在本页末尾 → page 填下一页，figure_binding_rule 填 "cross_page"，flags 加 "cross_page"。
   - 拿不准图属于哪题时，不要硬配：flags 加 "figure_conflict" 并在 review_note 写明两个候选图号。
4. 把图中解题关键数据转写进 stem 或 caption（如"长方形长 8cm、宽 5cm"），不能只写"如下图"。
5. 每道题的 bbox 覆盖题干与全部文字选项（不含插图）；source.figures[].bbox 覆盖对应插图。
6. quote 填写该页与题干逐字一致的原文片段（≤200 字），不可包含不属于本题的内容。
7. confidence 保守打分，取「文字清晰度 × 配图归属确定性 × 答案匹配」最低值：
   - 0.95~1.00：字迹清晰、配图归属明确、有明确答案
   - 0.92~0.94：整体清楚但个别细节需留意
   - <0.92：模糊、图归属存疑、公式/图表不清、答案缺失
8. 答案不在本页时 answer 设 null，flags 加 "missing_answer"，不要自行解答。

输出格式：
{"page": <页码>, "questions": [
  {"q_no": "<卷面题号>", "type": "single_choice|multi_choice|true_false|fill_blank|short_answer",
   "stem": "...", "options": {"A":"..."}, "answer": null, "explanation": "",
   "bbox": [0.0,0.0,0.0,0.0], "quote": "...", "confidence": 0.0,
   "figure_binding_rule": "proximity|explicit|shared|cross_page",
   "figures": [{"id": "F-p3-1", "page": 3, "bbox": [0.0,0.0,0.0,0.0],
                "role": "stem_figure|option_figure|shared_figure", "option_key": null, "caption": ""}],
   "flags": [], "review_note": ""}
]}
```

## 2. 答案表读取（答案在卷末/单独页）

```
这是试卷的答案页/答案表。请逐条抄录题号与答案，输出纯 JSON：
{"page": <页码>, "answers": [{"q_no": "<题号>", "answer": "...", "bbox": [0,0,0,0], "confidence": 0.0}]}
要求：答案不确定时用 [unclear]，绝不推算；选择题答案写成字母或字母列表；判断题写 正确/错误。
```

## 3. 题-图 bundle 回读核对（所有含配图题必做，逐题一张图）

```
下面是某道题的结构化记录，以及从原页裁出的 bundles/<QID>_bundle.png
（上半部分是题干与选项，下半部分是本题归属的全部插图）。
请只依据这张图逐项核对，输出纯 JSON：
{"id": "<题号>", "stem_match": true/false, "options_match": true/false,
 "figure_belonging": "correct|wrong|unclear", "figure_complete": true/false,
 "figure_data_match": true/false, "answer_match": true/false,
 "confirmed_confidence": 0.0, "discrepancies": ["具体不一致项"], "verdict": "accept|review"}

核对清单：
- 题干文字、数字、单位、选项顺序与图中是否逐字一致；
- 图中配图是否**确实属于本题**（不是上一题或下一题的图），是否漏了本题的图或多放了邻题的图；
- 图内标注的边长、角度、坐标、刻度、份数是否与 stem / caption 转写一致；
- 答案与卷面是否一致。
任何一项为 false 或 figure_belonging != "correct"，verdict 必须为 "review"；
裁图不完整或看不清时 confirmed_confidence 不得高于 0.89，verdict 为 "review"。
不得因为「看起来应该如此」而放行；只认图上确实可见的内容。
```

## 4. 题号连续性与全页漏题检查（Phase 2）

读完全部题干页后，按卷面题号排序检查：
- 若题号跳号（如 12 直接到 14），检查是否跨页或漏读，必要时重读相邻页；
- 若同一题号在多页出现，判断是题干续页还是答案页，合并题干并记录 `cross_page`；
- 看 `review/page-XXXX-annotated.png` 核对每页红框（题干）与绿框（归属插图）是否覆盖了全部题目与插图，
  特别留意「图在页首但属于上一页最后一题」和「一图多小题」；
- 仍找不到缺失题号时，在 `output/review_report.md` 明确列出「疑似漏读：第 X 题」，不得静默忽略。
