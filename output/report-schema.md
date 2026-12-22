# report.json 结构与写法

写到 `<工作目录>/report.json`，然后 `build_html.py` 会渲染成报告。
所有字段都可缺省，缺省有默认值，但**缺项会让报告变空**，尽量写全。

```json
{
  "meta": {
    "file": "示例小区A期1-1-101_客户丙橱柜.dwg",
    "format": "AC1021 (AutoCAD 2007)",
    "size": "2.25 MB",
    "entities": 507,
    "layers": 167,
    "texts": 59,
    "dims": 122,
    "pages": 2,
    "date": "2026-11-07",
    "source": "深化图纸输出标准（一～九）+ 验收方案"
  },
  "score": 81,
  "verdict": "不合格",
  "action": "退回整改",
  "line": "命中 2 条红线 · 一票否决 · 含 1 项特批口径放宽（另 1 项值得表扬：联系方式已用占位符规避）",
  "scores": [
    { "name": "A 图框与页面", "get": 19, "max": 25, "note": "泛微图框可用；一框一柜；页码空",
      "items": [
        { "id": "A1", "name": "标准图框（泛微图框-2026新）", "get": 7.5, "max": 10 },
        { "id": "A2", "name": "一框一柜布满", "get": 8, "max": 8 },
        { "id": "A4", "name": "命名与页码", "get": 3.5, "max": 7 }
      ] },
    { "name": "B 视图完整性", "get": 30.5, "max": 35, "note": "缺侧视图已由 R6 否决、B4 不重复扣分；A 柜结构图/立面图表达不完整扣 4.5 分" },
    { "name": "C 图框信息栏", "get": 12, "max": 15, "note": "订单编号为占位" },
    { "name": "D 标注规范", "get": 16, "max": 20, "note": "切角未标" },
    { "name": "E 输出与技术规范", "get": 3.5, "max": 5, "note": "未提供 PDF（E2 给 0.5/1）；E3 图面整洁 1.5/2；E4 图层与块 1.5/2",
      "items": [
        { "id": "E2", "name": "monochrome.ctb", "get": 0.5, "max": 1 },
        { "id": "E3", "name": "图面整洁", "get": 1.5, "max": 2 },
        { "id": "E4", "name": "图层与块规范", "get": 1.5, "max": 2 }
      ] }
  ],
  "redlines": [
    { "id": "R13", "name": "图框信息栏缺项",
      "evidence": "订单编号、制图、审核栏 全部为空；页码仍为模板占位「**-**」（只写模板实际存在的栏位，不要写「客户签字」等模板没有的栏）",
      "pages": "全部 2 页" }
  ],
  "issues": [
    { "sev": "致命", "clause": "六 / R13", "where": "第1–2页 · 信息栏",
      "problem": "订单编号为空，无法对应简道云单号", "fix": "填简道云订单编号" }
  ],
  "page_notes": { "1": ["第1页上方备料说明写在图框外"], "2": [] },
  "manual": ["PDF 是否以 monochrome.ctb 输出", "门或内空标注是否在内侧、总尺寸是否在外侧"],
  "policy_overrides": [
    {
      "id": "OVR-2026-EXAMPLE",
      "title": "示例楼盘A 历史图框特批放宽",
      "clauses": ["R9", "A1"],
      "impact": "放行旧图框「示例历史图框-旧版」",
      "reason": "示例楼盘A 合同约定沿用既有历史图框体系，经工艺审批在有效期内放宽",
      "approver": "审批人-工艺负责人",
      "expires_at": "2027-03-01"
    }
  ]
}
```

## 字段规则

- **判定范围**：全篇只写图框内的问题。原图区（`page == 0`）的经销商名、设计师电话、旧标注一律不进 `redlines[]`、`issues[]`，也不扣分。
- **空图框**：`pages_analysis[].ole_count > 0` 的页不算空图框（嵌入图已剥出并叠回报告），
  不要写进 `issues[]`，也不要作为 A2 的扣分依据。
- **不复核区域**：`voids.json` 里 `level: "strong"` 的页整页跳过（只有整页作废，没有局部作废）。这些页不进 `redlines[]` / `issues[]`，也不写进 `manual[]` —— 报告末尾已有独立的「不复核区域」章节，不要重复。
- `score`：0–100 整数。红线命中也要给分，供诊断。
- `verdict` / `action`：按 `scoring.md` 的分级表取值。
- `line`：一句话摘要，放在英雄区副标题，写清红线条数 + 一个亮点或主因；**若本单生效了局部口径覆盖，必须在 `line` 中显性注明「含 N 项特批口径放宽」**。
- `scores`：六组架构下固定输出 A–E 五行（A25 / B35 / C15 / D20 / E5，共 **34 个有效计分点**，`max` 之和 = 100；E 组权重 `E2=1 / E3=2 / E4=2`，**E1 已于 v2.4.1 停用，禁止写入 `scores[E].items`**）；F 组只检验不计分，不进 `scores[]`，只在 `issues[]` 出结论。
  - `note`：一句话依据，显示在横条下方（灰字）。
- 报告里的分页图若出现“信息栏某栏空白”，先怀疑渲染而不是数据：`facts.json` 里有值、图上没有，就是 MTEXT 渲染被跳过，重跑 `render_pages.py` 即可（已内置修复）。
  - `items[]`（建议填）：该组下的子项明细，每项 `{id, name, get, max}`，渲染成彩色小标签，按得分率分色（满分绿 / 部分黄 / 零分红）。**子项 `get` 之和必须等于该组 `get`**，否则报告会自相矛盾。
- `redlines[]`：只放**实际命中**的，`id` 用 R1–R7、R9–R10、R13、R15–R16（共 12 条；**R8、R11/E1、R14 均已停用，禁止写入 `redlines[]` 或 `issues[]`**；R12 已降级为 E2），`evidence` 要带具体数值或原文，`pages` 标页码。
  - **R6 的证据要按检查单元写**（单元 = 一个图纸名称，可跨多张图框）：`"evidence": "主卧衣柜（第3、4页合并）已找到 俯视图、立面图、侧视图，仍缺 结构图、剖面图"`。不要把「第3页缺某视图」写成红线 —— 同名页可能分散在多页。证据直接抄 `view-integrity.md` 的对应单元；`duplicates`（跨页重复）与 `view_variants`（同一视图多种写法）只作提示，不进红线。
  - **R13 订单编号的证据要逐页**：直接抄 `order_no.reason`，它已写明哪几页填了什么 ——
    `"evidence": "第1–7页填「99999999」；只认 ZD-XXXXXX 或 BJ-XXXXXX（前缀 + 6 位数字）"`。
    `pages` 用 `bad_pages` 的范围（「第1–7页」），`good_pages` 非空时不要写「全部 N 页」。
    `fix` 给正确写法：`填 ZD-100001（前缀 + 6 位）`。
  - **R16 的证据只写名称问题**：`"evidence": "五金「抽轨：海福乐全拉托底轨」在内置产品库中无对应（最接近「托底反弹轨全拉350mm（DTC）」/「托底反弹轨全拉360mm（百隆）」）；或「铰链：悍高」（跨类品牌，悍高仅在米箱类供货）；其余五金名称一致"`。拉手 / 衣通 / 挂衣钩（`policy: "hint"`）只写入 `issues[]`（`sev: "提示"`），不得写入 R16 `redlines[]`；五金规格不强制审核、不生成提示；客户自购（`external`）直接放行无提示。
  - R16 的 `fix` 直接抄 `key_info["五金"].items[].suggest`，写「按产品库名称改为 …」，不要写"请整改"。
- **停用条款禁写（v2.4.1）**：`R8`、`R14`（模板日期标记）与 `E1`（字高审核）均已正式停用，**禁止写入 `redlines[]`、`issues[]` 或 `scores[E].items`**，`validate_report.py` 会直接报错拦截。
- **尺寸一致性只写同柜同面三视图的对应总尺寸**。例如「俯视总深 800 mm，侧视总深 820 mm，需确认基准是否相同」。18 mm 板厚允许留空。禁止在 `scores[].note`、分项、`line`、`redlines[]`、`issues[]`、`page_notes` 或 `manual[]` 中列内空分段加法、闭合结论、补板推算或差额。遇到旧的求和扣分，先重评受影响分项，再更新组分和总分。
- **三视图总体尺寸核对（R17）只作提示**：`facts.json.view_dim_checks[].candidates`（`verdict: mismatch` / `need_confirm`）是机检候选，**不得写入 `redlines[]`**；`mismatch` 写入 `manual[]` 或 `issues[].sev: "提示"` 供人工复核，`need_confirm` 一律转人工/视觉复核，不据此扣 B/D 组分数。
- **图框插入缩放（A1）不是红线**：`template.scale_exceeded_pages` / `non_uniform_scale_pages` 只作 A1 扣分/人工复核提示；若经 `A1.max_frame_scale` 特批放宽上限，须将对应 `override_id` 写入 `policy_overrides[]`（`clauses` 含 `A1`）并在 `line` 中注明。
- `issues[]`：`sev` 取值 `致命` / `严重` / `一般` / `提示`；`clause` 写条款号；`problem` 说现象，`fix` 给可执行改法。
  - `key_info["五金"].hints`（拉手/衣通/挂衣钩 名称在库中无对应）只写 `sev: "提示"`，`fix` 抄 `suggest`，不进红线。
  - `contact_hits[].allowed == true`（制图栏署名电话）不得进 `issues[]`。
  - `kind == "cover"`（非柜体/花色表/汇总表页）不得因留白过多写入 A2 扣分或 `issues[]`。
  - **普通订单不判 R3，且安装地址不查省/市**：严禁在 `issues[]`、`scores[].note`、`manual[]` 或 `line` 中输出「未写省/市」「普通订单不判 R3」类无效说明。
  - **不检查视图说明文字重叠或压线**：不得把「立面/结构图说明文字相互重叠或压线」写入 `issues[]`、`scores[].note` 或 `manual[]`。
- **页码口径**：`pages` / `page_notes` / 证据里的「第 N 页」一律用 `facts.json` 的**原始页序**（1 起）。
  报告展示时复核页会从 1 重新编号，页头会并排标「原第 N 页」，两者不要混用。
- `where` 的写法要能解析出页码：`"第1–7页 · 订单编号"`、`"第3、4页 · 设计信息"`。
  报告会据此把问题分发到对应页的页脚；写成「全部 2 页」这种没有数字的，就分发不出去，
  页面上看不到 —— 只有真的全篇命中才用「全部页」，且应同时给出 `pages` 数组。
- `page_notes`：按页号补充黄条提示，用于「本页专属问题」，没有就不写。
- `manual[]`：机检覆盖不到的项。至少包含 PDF 打印样式、内外标注位置、视图完整性语义（含 `door_assumed` 的柜与 `unassigned_pages` 无图纸名称页）、未加载产品库时的五金名称终核。
  R8、R14 与 E1 已停用，五金规格不强制审核，均不要写入。注意 `build_html.py` 目前不渲染这一节，字段仍可保留供追溯。

## 写作要求

- `evidence` 不写「不符合要求」，写实测值和位置。
- `fix` 不写「请整改」，写具体动作和数值（如「补齐结构图与剖面图；右侧信息栏订单号按 ZD-/BJ- + 6 位数字填写」）。
- 分数与分项要能对上：五项 `get` 之和 = `score`，`max` 之和 = 100。
- 有值得肯定的做法（如用占位符规避电话）写进 `line`，别只列问题。


## 对外脱敏输出（`--redact`，不改变 report.json 字段契约）

- **选用方式**：默认命令输出内部完整版 `report.html`（含完整图页/附件/原文与顶部敏感提示），并自动维护工作目录 `SENSITIVE_NOTICE.txt`。需要对外分享时显式传 `--redact`：
  ```bash
  python workflow/report.py "<工作目录>" --redact --out "<输出>.html"   # 未给 --out 时默认写 report_redacted.html
  python tools/build_html.py "<工作目录>" "<工作目录>/report.json" "<输出>.html" --single --redact
  ```
  `report.json` 无需新增字段；旧报告/旧 `facts.json` 仍可分别生成两类报告，页头「未记录」「纯规则」与审核模型标签逻辑保持不变。对外版跳过 `markup_issues.py`，不新增含原图的 marked 图。
- **正文替换范围**：递归处理报告与页面分析中所有可见字符串，包括标题、文件名、摘要、红线证据、评分说明、问题 `where/problem/fix`、页注、人工复核、`policy_overrides[].approver/reason/title`、`overrides[]` 文本。替换已知敏感栏位值（客户/姓名/电话/手机/地址/订单/制图/审核等）、联系方式命中、订单编号、邮箱/证件号模式、图纸文件名及片段、审批人与非通用图纸原文；通用栏名/视图词不整词替换，避免破坏审核语义。所有替换只在内存副本进行，工作目录原文件不动。
- **明确省略的部分**：原始矢量图页（SVG 中文字已转为轮廓路径，无法可靠逐字脱敏）、标注图、OLE 嵌入位图、复核截图与作废页缩略图全部省略，不内联也不外链；顶部「对外脱敏版」提示条列明省略数量与原因。保留审核模型标签、评分/红线/问题明细，以及由 `marks.json` bbox 与 `img/pages.json` 页框独立换算生成的空白问题位置示意图（只含页框与问题框，不含原图几何/文字）。
- **安全边界与限制**：写出前对最终 HTML 自检（已知敏感词、手机/座机/邮箱/订单/证件号模式、`<img>`、`data:image/`、`base64,`、原始 `<path>`、原图文件名），有残留则拒绝写出并报错。脱敏不能保证识别自由文本中所有可识别信息；发送前须人工复核。完整版报告提示敏感信息与留存边界；本工具不自动删除、移动或改写原始记录。
- **旧数据兼容**：不要求 `report.json` 增加字段；旧报告可默认输出完整版（新增敏感提示与工作目录提示），也可用 `--redact` 生成对外版。

## 扩展字段（可选 / 按需必填）

- **`issues[].bbox` / `issues[].xy` / `issues[].marks`**：可直接透传精确 DXF 坐标或包围盒（如 `{"bbox": [x0, y0, x1, y1]}`），`auto_marks.py` 会优先按精确坐标画框，避免关键字模糊匹配。
- **`overrides[]`（视觉复核推翻机检留痕）**：仅用于视觉复核人工改判机检结论时的留痕数组，每项必填 `{ "clause", "from", "to", "reason" }`（可选 `image` / `pages`）；`build_html.py` 会在报告中自动渲染「机检 vs 复核差异」小节，`validate_report.py` 也会校验其结构。
- **`policy_overrides[]`（局部口径覆盖留痕）**：专用于 `standards/overrides/` 特批口径放宽的披露数组。
  - **字段结构**：每项必填 `id`（非空字符串）、`clauses`（非空字符串或非空字符串列表，如 `["R9", "R16", "A1"]`）、`impact`（实际放宽影响说明）、`reason`（审批原因）、`approver`（审批人）、`expires_at`（严格 `YYYY-MM-DD` 日期）；可选 `title`（字符串）。
  - **强制留痕约束**：凡 `facts.json.active_overrides[]` 中存在 `applied_effects` 非空的条目（或 `cabinets.json[].override_ids` 非空），写 `report.json` 时**必须如实写入 `policy_overrides[]`**，并在 `report.json.line` 中显性注明「含 N 项特批口径放宽」。遗漏时 `validate_report.py` 默认报 warning，`--strict` 模式下直接阻断（error）。
  - ⚠️ **严禁双数组混用**：`overrides[]` **只记「视觉复核推翻机检结论」**，`policy_overrides[]` **只记「`standards/overrides/` 局部口径覆盖」**，两者在 `validate_report.py` 与 HTML 报告中严格分轨渲染与校验，绝不可互塞。
- **审核模型声明（可选，不写则报告显示「未记录」）**：
  - 报告顶部 `审核模型` 一行只使用可核实的来源，不猜测、也不使用报告生成器或开发助手的模型。
  - 推荐在 `workflow/run_all.py` 或 `workflow/report.py` 用命令行显式传入（会写入 `<工作目录>/review_provenance.json`）：
    ```bash
    python workflow/run_all.py "<图纸.dxf>" "<工作目录>" --review-model "Example-Audit-Model" --review-version "2026-11"
    python workflow/report.py "<工作目录>" --review-model "Example-Audit-Model" --review-version "2026-11"
    # 多个模型重复传；外部审图结果文件用 --review-result；整份来源记录用 --review-provenance；纯规则机检用 --review-rule-only
    python workflow/report.py "<工作目录>" --review-model "Example-Audit-Model" \
      --review-result "external/visual_result.json"
    ```
    外部审图结果 JSON 只认明确返回字段：`{"model": "Example-Vision-2", "model_version": "3.1"}`（或 `model_name` / `models` 数组；也支持包在 `response`/`result`/`data` 下）。解析不到模型字段会报错，不猜。
  - 也可在 `report.json` 的 `meta` 中声明（来源标注为「调用方声明」）：
    ```json
    "meta": {
      "review_models": [
        {"name": "Example-Audit-Model", "version": "2026-11"}
      ]
    }
    ```
    确认本次完全没有调用模型、仅按规则机检时写 `"review_mode": "rule_only"`（同时不得写 `review_models`），报告才显示「纯规则」。
  - 直接渲染单个报告也可用 `python tools/build_html.py "<工作目录>" "<工作目录>/report.json" "<输出>.html" --single` 并带同样的 `--review-model / --review-result / --review-provenance / --review-rule-only` 参数（只作用于本次渲染并写入 `report_stamp.json`，不改写 `review_provenance.json`）。
  - **来源记录绑定当前图纸**：`review_provenance.json` 记录 `source: {name, sha256}`（原始图纸名 + 内容哈希）。同一工作目录换图后，旧图模型记录不再沿用；新图未声明模型时写入 `mode: "unrecorded"`，报告显示「未记录」，有新声明或外部返回则按本次来源显示。同一张图有效 `--resume` 仍复用产物并保留该图已记录模型；带 `run_manifest.json` 的目录中未绑定图纸的旧记录或绑定到其他图纸的记录会被忽略并给出提示。
  - 报告顶部标签会区分 `调用方声明` 与 `外部返回`（外部结果 origin=returned），多个模型逐个列出并显示已有版本信息；`report.html`（多文件）与 `--single` 单文件使用同一段顶部来源标签。
  - 换审核模型或换图后，若 `report.json` 内容未变化（仍是上次判定），`workflow/report.py` / `tools/build_html.py` 会拒绝重建报告，避免把旧判定标成新模型/新图纸；被拒绝时不会先写来源文件，现有来源、旧报告与来源戳保持不变，下一次无参数重试仍按原模型成功。请让当前审核模型重新判定并更新 `report.json`；确认结论仍适用、只是更正/补录模型记录时才加 `--allow-stale-report`。
  - 旧报告没有上述字段且工作目录没有 `review_provenance.json` 时，报告顶部明确显示「审核模型：未记录」。
