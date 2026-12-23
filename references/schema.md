# 题库 JSON 契约（v1.1，含题-图绑定）

所有题目记录统一写入 `work/qbank.raw.json`，由 `scripts/validate_bank.py` 校验并拆分为
`output/qbank.accepted.json`（可入卷）与 `output/qbank.review.json`（待人工复核）。

## 顶层结构

```json
{
  "schema_version": "1.1",
  "document": {
    "name": "三年级数学.pdf",
    "sha256": "<文件 SHA-256>",
    "total_pages": 8,
    "page_map": { "1": "1" }
  },
  "generated_at": "2026-12-23T17:00:00+08:00",
  "questions": [ ... ]
}
```

`page_map` 可选，用于记录「PDF 页序 → 印刷页码」的映射；引用出处时以 PDF 页序为准，
印刷页码写入 `source.printed_page`。

## 题目对象

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 | 全局唯一，建议 `Q-0001`；跨页合并后沿用首个题号 |
| `source_type` | enum | 是 | `official`（原文题，逐字照搬） / `practice`（自拟题） |
| `type` | enum | 是 | `single_choice` / `multi_choice` / `true_false` / `fill_blank` / `short_answer` |
| `stem` | string | 是 | 题干原文；保留题号、公式、单位、图表说明；图中关键数字须转写进题干 |
| `options` | object | 条件 | 选择题必填，键为 `A`..`H`；若某选项是图片，值写 `[图]` 并用 `option_figure` 绑定 |
| `answer` | string / array / bool | 是 | 单选 `"B"`；多选 `["A","C"]`；判断 `true/false`；填空/简答为字符串 |
| `explanation` | string | 否 | 解析或原文依据；无原文解析时留空，禁止编造 |
| `knowledge_points` | array[string] | 否 | 知识点标签 |
| `confidence` | number | 是 | 0.0~1.0，取「文字识别 × 配图归属 × 答案匹配」中的最低值 |
| `figure_verified` | boolean | 条件 | 含配图题必填；必须在看完 `bundles/<QID>_bundle.png` 后设为 `true` |
| `source` | object | 是 | 证据锚点，见下 |
| `flags` | array[string] | 否 | 风险标记，见下 |
| `review_note` | string | 否 | 存疑原因说明，便于人工复核 |

### `source` 证据锚点

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `file` | string | 是 | 源 PDF 文件名 |
| `page` | integer | 是 | PDF 页序，1-based |
| `printed_page` | string | 否 | 卷面印刷页码 |
| `bbox` | array[number] | 是 | `[x0,y0,x1,y1]` 归一化 0~1 坐标，覆盖题干与全部文字选项 |
| `quote` | string | 条件 | `official` 必填，逐字原文引文；标不出处则不得标 `official` |
| `answer_page` | integer | 否 | 答案所在页（如卷末答案表） |
| `answer_bbox` | array[number] | 否 | 答案区域归一化坐标 |
| `figure_binding_rule` | enum | 否 | `proximity` / `explicit` / `shared` / `cross_page`；图在别页时必填 `cross_page` |
| `figures` | array[object] | 条件 | 本题归属的全部插图，见下 |

### `source.figures[]` 题-图绑定

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 | 用 `prepare.py` 候选框编号（如 `F-p3-1`）；CV 漏检时自建 `F-p3-manual1` |
| `page` | integer | 是 | 插图所在 PDF 页序 |
| `bbox` | array[number] | 是 | 插图归一化坐标 `[x0,y0,x1,y1]`，必须完整包住图形与图内标注 |
| `role` | enum | 否 | `stem_figure`（题干配图，默认）/ `option_figure`（选项图）/ `shared_figure`（一图多题共用）/ `answer_figure` |
| `option_key` | string | 条件 | `option_figure` 必填，如 `"B"` |
| `caption` | string | 否 | 图内关键数据转写，如「长方形长 8cm、宽 5cm，阴影为三角形」 |

### `flags` 风险标记

| 标记 | 含义 |
|---|---|
| `unclear` | 字符、公式、表格或图像模糊，无法确认 |
| `answer_conflict` | 题干标注答案与答案表不一致 |
| `no_evidence` | 缺少 `quote` 或证据图 |
| `duplicate` | 与同批次其他题高度相似 |
| `cross_page` | 题干或答案跨页，已人工合并 |
| `missing_answer` | 未找到对应答案 |
| `figure_dependent` | 题目依赖插图/表格，必须核对裁图 |
| `figure_conflict` | 图归属冲突（多题独占同图 / 图与题干距离过远 / 跨页未声明） |
| `figure_missing` | 标记依赖插图但 `source.figures` 为空 |
| `figure_unverified` | 未完成 bundle 视觉回读 |

## 题-图对应判定规则（小学数学配图题的核心）

1. **候选框只是锚点**：`prepare.py` 用 CV 给出 `F-pX-n` 候选框，必须看 `figure_preview` 视觉确认
   边界是否框全图形、是否把文字行误框进来，可自行修正 bbox 或补漏检的图。
2. **归属范围**：以「上一道题结束位置 → 本题结束位置」为纵向区间，区间内的图归本题；
   图位于题干上方时优先归紧邻其下方的题，位于题干右侧时归同行题。
3. **一图多题**：如「看图列式计算 (1)(2)(3)」，三题都引用同一 `id`，且 `role` 均设为 `shared_figure`，
   `figure_binding_rule` 设为 `shared`，避免被判为串图冲突。
4. **选项图**：图形选择题的每个选项图须单独绑定 `option_figure + option_key`，
   该选项文本写 `[图]`，并在 `caption` 描述图形内容。
5. **跨页图**：图在下一页顶部而题干在上一页末尾时，必须 `source.figures[].page` 填图所在页、
   `figure_binding_rule` 填 `cross_page`，并在 `flags` 加 `cross_page`。
6. **图内数据转写**：几何题的边长、角度、坐标、统计图的数值、线段图的份数，必须读进 `stem` 或 `caption`，
   不能只写「如下图」；读不清时标 `unclear` 并复核。
7. **bundle 回读**：`crop_evidence.py` 为每题生成 `bundles/<QID>_bundle.png`（题干 + 全部归属图），
   必须逐题视觉核对「图是否属于本题、是否漏图/多图、图内数字与转写是否一致」，通过后才设 `figure_verified=true`。

## 入卷硬门槛

`validate_bank.py` 将满足以下**全部**条件的题标记为 `accepted`，否则进入 `review`：

1. Schema 校验通过且题号唯一；
2. `answer` 与 `type` / `options` 逻辑一致；
3. 普通题 `confidence >= 0.90`，**含配图题 `confidence >= 0.92`**；
4. `flags` 不含 `unclear` / `answer_conflict` / `no_evidence` / `duplicate` / `missing_answer` /
   `figure_conflict` / `figure_missing` / `figure_unverified`；
5. `source_type == "official"` 时 `source.quote` 非空且证据裁图可生成；
6. 未命中重复题检测（题干归一化相似度 >= 0.88）；
7. **含配图题必须有 `bundle` 且 `figure_verified == true`**。

`review` 池中的题**默认禁止组卷**，必须先人工核对并修正后重新校验。
