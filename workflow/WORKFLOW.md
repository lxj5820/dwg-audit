# 审图流程

> 本文件只讲「怎么跑」。判据在 `../standards/`，报告格式在 `../output/`。
> 入口命令集中在 `run_all.py`，六步全自动；判定由调用方按 standards 完成。

## 六步流水线

### 1. 跑流水线

```bash
python workflow/run_all.py "<图纸.dwg>" "<工作目录>"
python workflow/run_all.py "<图纸.dwg>" "<工作目录>" --engine cadcraft   # 强制 cadcraft
python workflow/run_all.py "<图纸.dwg>" "<工作目录>" --engine oda        # 强制 ODA
python workflow/run_all.py "<图纸.dwg>" "<工作目录>" --keep-ole          # 不剥离负载（只给看图用）
# 记录本次审核模型（写入 review_provenance.json，报告顶部显示「审核模型」；可重复传多个模型）
python workflow/run_all.py "<图纸.dwg>" "<工作目录>" --review-model "Example-Audit-Model" --review-version "2026-11"
python workflow/run_all.py "<图纸.dwg>" "<工作目录>" --review-model "Example-Audit-Model" --review-result "external/visual_result.json"
python workflow/run_all.py "<图纸.dwg>" "<工作目录>" --review-rule-only   # 明确纯规则机检、未调用模型
```
自动完成六步：DWG→DXF（**含 OLE 抽取**）、逐页矢量图（`img/`）、叉号检测（`voids.json`）、`facts.json` 要素抽取、
`pages_analysis.json` + `cabinets.json`、OLE 回贴。

**`--resume` 的运行记录**：工作目录会写 `run_manifest.json`，逐步记录输入哈希、有效参数、相关上游产物哈希和技能/脚本版本；
只有指纹与产物哈希全部一致才跳过该步。旧工作目录没有清单或清单损坏时不会按「文件存在」复用，全部重跑；
换图、换 `--hw` / `--overrides-dir` / `--no-overrides` / `--as-of` 或工具/技能版本变化都只重跑受影响步骤及其下游；
`tools/text_metrics.py`（实际字形度量的共享模块）也计入渲染与事实提取步骤的代码版本哈希，变更时对应步骤失效重跑。
换审核模型时事实产物可按指纹复用，但旧 `report.json` / `report.html` 不得沿用：`report.py` / `build_html.py` 默认拒绝把未变化的旧报告标成新模型或新图纸；被拒绝的模型变更不会写入来源记录。

**换图与来源隔离**：`review_provenance.json` 绑定已处理图纸的名称与原始内容哈希（`source`）。同一工作目录换图后旧模型记录不再沿用；新图未声明模型时来源写为 `unrecorded` 并显示「未记录」，同图有效 `--resume` 仍复用产物并保留该图已记录模型；新声明或外部返回按本次来源显示。带 `run_manifest.json` 的目录中未绑定图纸或绑定到其他图纸的旧来源记录会被忽略。

输出目录结构：

```
<工作目录>/
  drawing.dxf | <图名>.dxf      ← 已剥离 OLE 负载，ezdxf 与渲染都用这一份
  raw/<图名>.dxf                ← 转换原件（含全部 OLE），备查，不进后续流程
  ole/01_<handle>.png           ← 嵌入对象预览图（回贴用）
  ole/01_<handle>.bin           ← 单条 CFB 原始载荷，人工打启用
  ole/manifest.json             ← 逐条 bbox / 像素 / 比例误差
  ole_pages.json                ← 每个 OLE 归属哪一页（含页外清单）
  voids.json                    ← 打叉作废的叉号：bbox / 覆盖页 / 分级
  facts.json  facts_summary.json  pages_analysis.json  cabinets.json
  img/pageN.svg | pageN_night.svg | pageN_blue.svg  pages.json
```

> `facts.json` 与精简版 `facts_summary.json` 同步包含 `active_overrides[]`（命中的生效特批规则及 `applied_effects`）与 `override_diagnostics[]`（拒载/禁用/未生效/过期/超 180 天诊断记录）。

**引擎策略**：`auto`（默认）先用 cadcraft；若 DXF 里检出天正/浩辰自定义对象痕迹（`_TCH_`、`$TCH`、`$TwtSys$`、`IAEC_`、`AEC_WALL`），自动改用 ODA 重转 —— cadcraft 会静默丢弃这类对象，宁可慢也不能少墙少门。两条路都缺时报错并给安装指引。

实测同一份 11MB 橱柜图：cadcraft 与 ODA 抽出的 `contact_hits` / `order_no` / `key_info` / `cabinets.json` / `pages_analysis.json` **完全一致**，仅列表顺序不同；耗时 15.9s vs 19s。cadcraft 产物声明编码 `cp1252`、ODA 为 `gbk`，ezdxf 两边都能正确解出中文。

**耗时与内存**：六步合计，普通橱柜图（8–27 页）约 20–25s，叉线密集的图（10 万条线段级）约 50s。
第 2 步分页渲染默认多进程（`min(4, CPU 数)`），峰值内存 1.2–1.4GB；机器内存紧张时设
`DWG_AUDIT_WORKERS=1` 或 `2` 再跑，结果完全一样，只是慢一些。

分页不对时用参数覆盖：

```bash
--force "客户姓名"                      # 指定图框锚点文字
--frames "x0,y0,x1,y1;x0,y0,x1,y1"      # 直接给页框矩形（最后手段，见下方警告）
--hw "产品库.json"                      # 临时换用别的五金库；默认用内置库
--overrides-dir "<目录>"                # 指定局部口径覆盖目录（默认 standards/overrides/）
--no-overrides                          # 关闭局部口径覆盖，严格按主标准执行
--as-of YYYY-MM-DD                      # 指定有效期判定基准日（默认今天，便于回溯复测）
```

以 `.dxf` 作为输入也可，跳过转换。

分页会依次尝试：**重复插入的大块（图框块）→ 「图框」图层实体聚类 → 重复锚点文字 → 单页兜底**。
前两步能覆盖绝大多数情况；只有图框既无块、又没有稳定锚点时才用 `--frames`。

> ⚠️ `--frames` 会**覆盖** `pages.json`，而它是分页的唯一真相源。传错一帧，之后所有页码（页标题、红线所在页、分页备注）都会整体错位，而图片看上去完全正常。脚本会自动备份为 `pages.json.bak`，但更稳的做法是先确认 `img/pages.json` 的 `anchor` 字段是否合理。

### 2. 判定红线

**先看 `pages_analysis[].ole_count`。** 大于 0 的页有 OLE 嵌入图，剥离后矢量只剩信息栏，
看着像空页但不是——别判空图框、别扣 A2。

**再看 `voids.json`。** `level: "strong"` 的叉号表示整页作废，该页直接跳过，不判红不扣分；
覆盖不足半页的叉不成立（业务上只有整页作废）。叉号判的是形状（两条线段中点重合、四端点成矩形并连对角），
不看大小和角度。详细口径见 `standards/redlines.md`「不复核区域」。


读 `standards/redlines.md`，对照 `facts.json`、`pages_analysis.json`、`cabinets.json` 逐条判红线（12 条生效：R1–R7、R9–R10、R13、R15–R16；**R8、R14 已停用**）。

**第一步永远是定范围：只判图框内，原图区不判。**

图框外、以及已被叉掉的**客户原图区**（`texts[].page == 0`）**不参与任何判定** —— 不判经销商名、
不判电话、不判字号、不判标注格式、不判视图齐全。原图是参考资料，它必然带着客户方的抬头、
设计师电话和旧标注体系；对它设红线会与「原图必须保留」直接矛盾，实操上无图可通过。

`facts.json` 已经把两类拆开，直接取用，不要自己按坐标再筛一遍：

| 取这个 | 不要取这个 |
|---|---|
| `contact_hits[]`（图框内） | `contact_hits_original[]`（原图区，只看不判） |
| `other_hits` | `other_hits_original` |
| `dim_layers_frame` | `dim_layers`（含原图旧标注） |
| `title_block[]`（仅右侧信息栏，已排除原图图签与底部固定栏） | 手工按坐标配对的图签字段或底部固定栏名行 |
| `key_info` | 全图 `texts` 里捞 |
| `cabinets[]`（按图纸名称归柜；花色表等归 `kind: "cover"` 豁免） | `pages_analysis[].views` 单页视图 |

原图区不做任何判断。R8（是否保留并画叉）已于 2026-11-20 停用——无法可靠识别哪块是原图区。

**必须做的检查 1**：`contact_hits[].allowed` / `field_owner`

- `allowed: true`（`ours_drawing`，制图/绘图栏，或与制图栏同人的「设计师」栏）→ **放行，不判红线、不扣分**
- `customer_side` 且 `allowed: false` → 命中 R2
- `ours`（审核/业务/店长等）→ 不命中，也不扣分
- `unknown` → 看 `field` 字段人工确认

这一条曾把「制图栏里的我方设计师电话」误判成红线，又改成降级扣分；2026-11-18 起统一完全放行。

**必须做的检查 2**：视图完整性读 `cabinets.json`（看 `required`/`missing`），不读单页 `views`

- 一个柜放不进一个图框时会拆成多张图框（图纸名称相同），视图分散在各页；按页判会把这类柜子误判成缺视图
- 逐柜看 `complete` / `missing`；`missing` 非空才命中 R6，`pages` 写明是几页合并后仍缺
- `kind: "cover"`（封面/目录/说明/报价/布置/水电点位及花色表/汇总表/清单等 A/B 两类非柜体页）`judgeable: false`，双重豁免 R6 视图检查与 A2 留白，且 `visual_verify.py --auto` 自动跳过
- 门图 ≡ 立面图（已移除 `door_source` / `door_weak`，不再作为独立视图类型判定）
- 图纸名称为空的页不单独成柜、不参与 R6 判定，统一归入 `cabinets.json.unassigned_pages`（`judgeable: false`）；缺图纸名称按 R13 / C2 处置，不得重复判 R6

**尺寸一致性核对（R17）**。读 `facts_summary.json.scope.dimension_check` 和 `view_dim_checks[]`，只核同柜同面三视图直接标注的对应总宽、总高、总深。跨页或看图复核也遵守同一口径。缺少直接标注时跳过该方向。18 mm 板厚允许留空，禁止把内空或分段尺寸相加、补板厚、算差额。旧报告若据此扣分，按剩余证据重评并重新汇总，不能只删说明。

### 3. 打分

读 `standards/scoring.md`，按六组架构（A–E 五组计分共 100 分，**34 个有效计分点**；F 组只检验不计分）打分。每点按达成度五档（100/75/50/25/0）× 权重，不要凭感觉给 60%、80%。红线命中后仍要算分（诊断用），**结论由红线决定**。

打分范围和红线一致：**原图区不扣分，底部固定栏与左侧边框不审，E1 字高审核已停用**。A3 已停用（5 分并入 A1/A2/A4）；E1 已停用（E 组 5 分重分配为 E2=1/E3=2/E4=2）；R6/R7 缺视图不在 B 组重复扣分（具体样本集算分口径见 `standards/scoring.md`）；A2 不对 `kind == "cover"` 非柜体页因留白过多扣分；D 组看 `dim_layers_frame`；E4 看图框内图层与块使用情况。

### 4. 写 report.json

按 `output/report-schema.md` 写 `<工作目录>/report.json`。要点：

- `evidence` 写实测值和位置，不写"不符合要求"
- `fix` 写具体改法，不写"请整改"
- A–E 五组 `get` 之和必须等于 `score`，`max` 之和为 100（F 组不进 `scores[]`，只在 `issues[]` 出结论）
- **每组都要写 `items`**（子项 id/name/get/max，对应 34 个有效计分点，原 37 条含 A3/E1 停用与 F 组不计分；**严禁写入 E1**），报告的「分项得分」会展开成彩色标签，审图人一眼能看到是哪个子项丢的分。组内 items 之和必须等于该组 `get`
- `manual[]` 必须列机检覆盖不到的项（PDF 打印样式、内外标注位置、视图完整性语义含 `door_assumed` 与 `unassigned_pages`、未加载产品库时的五金名称终核；R8、R14、E1 已停用，五金规格不强制审核，均不得写入）
- R6 的证据按柜写（「主卧衣柜 第3、4页 合并后仍缺立面图/结构图/剖面图/侧视图」），不要写成「第3页缺某视图」
- 五金只核厂家/名称，不强制规格、不产生缺规格提示；客户自备直接放行无提示
- **原图区的发现不得进 `redlines[]` 或 `issues[]`**，也不得因此扣分。要说明「本次未对原图区判定」，在 `manual[]` 里写一句，不要写成一堆问题项

### 5. 标注问题点（自动，不必手写 marks.json）

写完 `report.json` 后直接跑：

```bash
python workflow/report.py "<工作目录>" --out "<输出>.html"
# 对外分享：明确生成脱敏版（缺省写 <工作目录>/report_redacted.html，不覆盖完整版）
python workflow/report.py "<工作目录>" --redact --out "<输出>.html"
# 推荐同时声明本次审核模型（写入 review_provenance.json，报告顶部「审核模型」显示模型名/版本/来源）
python workflow/report.py "<工作目录>" --out "<输出>.html" --review-model "Example-Audit-Model" --review-version "2026-11"
python workflow/report.py "<工作目录>" --out "<输出>.html" --review-model "Example-Audit-Model" --review-result "external/visual_result.json"
python workflow/report.py "<工作目录>" --out "<输出>.html" --review-rule-only
```

它会依次做三件事：`auto_marks.py` 从 `issues[]` 反推图面位置 → `markup_issues.py` 画框 →
`build_html.py` 出报告。锚点挑选顺序：issue 自带的 `anchor` → problem 里引号包住的值 →
手机号 → 条款对应的栏名 → 信息栏兜底栏名（制图/审核/日期）。

**审核模型标签**：顶部显示可核实的来源，区分「调用方声明」（`--review-model` / `report.json.meta.review_models`）与「外部返回」（`--review-result` 解析到的模型字段）；可重复传多个模型，逐个列出并带已有版本。未声明且当前图纸无记录时显示「未记录」，只有明确 `--review-rule-only` 或 `meta.review_mode: "rule_only"` 才显示「纯规则」。报告生成器/开发助手的模型不会被自动写入。换模型或换图但 `report.json` 未重新判定时会被拒绝（提示先重新判定，或显式 `--allow-stale-report` 确认只是更正标签）；拒绝不污染现有来源，无参数重试仍正常。

**挑不到锚点的条目不标**，不猜坐标——标错位置比不标更糟。要手工微调就改 `marks.json`
再单独跑 `markup_issues.py`，格式见下。

打叉作废的页默认跳过（那些页不进报告，标了也没处显示），要标加 `--with-void`。

#### 手工标注（可选）

红线与扣分项必须**用精准框标在图上**，审图人不用来回对照文字找位置。写 `<工作目录>/marks.json`，然后：

```bash
python tools/markup_issues.py "<工作目录>"
```

`marks.json` 按页给问题，优先用**图上原文锚点**自动定位 bbox，不用手量坐标：

```json
{
  "3": [
    {"no":"P3-1","anchor":"柜体颜色","pad":40,"sev":"致命","title":"R15 柜体材料颜色空白","desc":"…"},
    {"no":"P3-2","anchor":"B面立面图","pad":260,"sev":"一般","title":"B3 立面图表达不完整","desc":"…"},
    {"no":"P3-3","anchor":"水阀","pad":160,"sev":"一般","title":"D4 俯视图标注遗漏","desc":"…"},
    {"no":"P3-4","bbox":[145200,-41475,146640,-41325],"sev":"致命","title":"…","desc":"…"}
  ]
}
```

- `anchor` 子串匹配，可加 `exact: true`（全等）、`max_h`（只要小于该字高的文字，专抓小字）、`pad`
- 多个匹配自动取并集（如散落的水阀标注），并夹在本页范围内
- 没有文字可锚的（空图框、缺失视图、空白栏）直接给 `bbox`，用区域框标「此处应补」
- 每页 2–5 个框为宜；同一问题在多页出现时，标典型页 + 描述里写「共 N 页」

`markup_issues.py` 会把标注图写入 `img/marked/`，把 `marked_variants` / `marked_issues` 写回 `pages_analysis.json`；
随后 `build_html.py` 自动用标注图，每页标题栏出现「标注 N」开关（默认开），图纸下方渲染「本页问题点」卡片。

### 6. 生成报告

```bash
# 默认：内部完整版（含完整图页/附件/原文；顶部有敏感信息提示）
python tools/build_html.py "<工作目录>" "<工作目录>/report.json" "<工作目录>/report.html"
python tools/build_html.py "<工作目录>" "<工作目录>/report.json" "<工作目录>/report.html" --single
# 明确可选：对外脱敏版（省略原图页/标注图/OLE/复核截图，正文替换敏感值，保留模型标签与位置示意）
python workflow/report.py "<工作目录>" --redact --out "<工作目录>/report_redacted.html"
python tools/build_html.py "<工作目录>" "<工作目录>/report.json" "<输出>.html" --single --redact
```

**默认给单文件**（`--single`）：全部矢量图与嵌入图以 data URI 内联，产物是一个自包含 HTML，
发给别人不用带 `img/`、`ole/` 目录，双击即看。不带 `--single` 时才用相对路径引用（适合本地反复改图重看）。

**内部完整版与对外脱敏版**：
- 默认仍是内部完整版，不改旧命令行为；顶部新增「敏感信息提示」，工作目录含原文时由 `run_all.py` / `report.py` / `build_html.py` 写入 `SENSITIVE_NOTICE.txt`，说明留存边界与脱敏入口，**不自动删除或改写原图与原始记录**。
- 对外脱敏版必须显式加 `--redact`。正文替换敏感栏位值（客户/联系人/电话/地址/订单/制图审核等）、联系方式/订单号/证件号/邮箱、文件标识、审批人与非通用图纸原文；原图矢量页（文字已转成轮廓路径）、标注图、OLE 位图、复核截图无法可靠脱敏，全部省略并在报告顶部提示，不改写工作目录里的原文件。保留审核模型标签、评分/红线/问题表与按 `marks.json`+页框生成的空白问题位置示意；写出前对最终 HTML 做残留自检（敏感词、号码、图片/base64/矢量路径、原图文件名），不通过则不写出。
- 对外版不运行 `markup_issues.py`（避免只输出对外报告时额外写 marked 图），`marks.json` 可由 `auto_marks.py` 生成位置示意；正文脱敏无法保证覆盖所有自由文本，发送前仍需人工复核。

单文件的体积控制：位图按 `ole_overlay.py --thumb-px 1200` 压成 JPEG 缩略图（默认已开），
一张 11MB 级橱柜图实测产出约 11MB——三套配色的矢量图占大头，位图只占 1MB 左右。

用 `present_files` 打开 HTML。报告自带上限 8 倍的缩放平移、暗夜彩/蓝图/白底彩/白底线稿四套配色。

### 7. 汇报

先给结论（分数、判定、红线条数），再列红线，再点出做得对的地方，最后说明需要人工复核的项。
视图完整性结论按柜说（「主卧衣柜 2 张图框合并后缺结构图/剖面图」），不要按页报。五金只核厂家/名称，不强求规格。

## OLE 嵌入对象（2.0 新增）

图纸里的 `OLE2FRAME` 通常是**客户提供的效果图、产品实拍、Excel 明细**。1.3.x 为了性能把它们整条删掉，
报告里那块永远是空白 —— 审图人看不到内容，也不知道那里本来有东西。2.0 改成**先抽出、再剥离**：
内容落成独立 PNG，负载照旧从 DXF 里剥离（性能不变），再按原始坐标回贴到分页图。

实测样本（11MB 级橱柜图，11 个 OLE）：42.7MB → 2.9MB，抽取 11/11 成功，回贴位置误差 <0.25%。

### DXF 里的结构

```
OLE2FRAME
  10/20  角点 1 世界坐标   \
  11/21  角点 2 世界坐标   /  → 回贴矩形，直接用，不要自己算
  90     载荷字节数
  310 ×N 十六进制分块        → 拼接 = ACAD 头（128B） + CFB 复合文档
```

CFB 内按优先级取预览流：

| 流 | 内容 | 处理 |
|---|---|---|
| `CONTENTS` | 位图（DIB/BMP） | **主路径**，PIL 直接转 PNG |
| `\x03OlePres000` | 元文件（EMF/WMF） | 本机无纯 Python 光栅化器 → 落 L3 兜底 |
| `\x01Ole10Native` | 打包原件（xlsx/jpg/png） | 按魔数截取 |

`ole/` 里同时留 `.bin`（CFB 原始载荷），L3 兜底时人工可直接打开。

### 回贴规则

- **落在页框内**（与页框重叠 ≥50%）→ 记进 `ole_pages.json`，由 `build_html.py` 在 `.stage` 里
  用绝对定位的 `<img>` 叠在矢量图之上，位置按百分比跟随缩放
- **落在页框外** → 多半属于客户原图区或图外孤立对象，**不进页面**，列进 `ole_pages.json` 的 `outside`
- **位图不进 SVG**。这是硬约束：报告用 `<img src="pageN.svg">` 引用矢量图，SVG 处于静态图像模式，
  内部任何 `<image href="data:...">` 都会被 Chromium 静默丢弃（PNG/JPEG 都试过，一样）。
  位图放在 HTML 层叠加，既绕开这个限制，又能让同一张图只存一份（不随三套配色各存一遍）

### 判定口径

- OLE 里的内容**不参与红线判定**。它们是位图，文字不可提取，判不了字号/联系方式/五金名
- 页内的 OLE 说明「该页有外部素材」，进 `manual[]` 人工复核一句即可
- 页外的 OLE 属原图区/图外，按既有口径**不判、不扣分**
- 唯一例外：OLE 的 bbox 若明显压在信息栏上（遮挡栏位文字），按「图面整洁」E3 提示，不判红线

### 单独重跑

```bash
python tools/ole.py "<raw/原件.dxf>" "<工作目录>"       # 只抽不剥
python tools/ole_overlay.py "<工作目录>"                # 只算位置（幂等，可反复跑）
python tools/ole_overlay.py "<工作目录>" --embed         # 把位图塞进 SVG（只在本地直接开 SVG 时用）
```

## 常见坑

- **最容易犯的错：把原图区当图纸内容判**。图框外那块已叉掉的客户原图，通常带着客户方或经销商的图签（品牌名、LOGO、设计师姓名+手机号、「门铰类型 / 抽轨类型」这类栏名）。曾据此误发 R1（经销商名）与 R2（设计师电话）两条红线——号码旁确实写着「设 计 师」，但它属于原图，不属于本次出图。`audit.py` 已按 `page` 拆成 `contact_hits` / `contact_hits_original`，**判 R1/R2 只读前者**。
- **原图图签会污染 `title_block`**：它同样有「客户信息 / 设计 师 / 客户姓名」等栏名，坐标配对时会混进真信息栏，把空的读成有值。`pair_title_block` 已跳过 `page == 0`，别去掉这个过滤。
- **MTEXT 会在子文档里“消失”**：把实体导入临时文档再渲染时，带内联字体/颜色码的 MTEXT（典型是图框「设计信息」）会被矢量后端整段跳过，画出来是空白，且不报错。`render_pages.py` 已用 `plain_text()` 重建全部 MTEXT 规避。改渲染逻辑时别把这段删了。
- **ATTRIB 必须读**：块属性值（`INSERT.attribs`）常存着视图标题（如「a剖面图」）和信息栏值。`txt_of()` 若不认 `ATTRIB`，这些文字会被整条丢弃 —— 曾因此把 13 页都有的剖面图判成「全缺侧视」，误发 R6 红线。
- **信息栏配对会错行**：`title_block` 按坐标猜，实测把「订单编号」配成了下一栏的「图特」，把空的读成有值。判 R13 的四个字段前，用 `texts` 复核该栏附近的原文，别只信配对结果。
- **信息栏的值藏在 ATTDEF 里**：有的模板把填写内容写进 ATTDEF 的 tag（组码 2），组码 1 只是栏名。只读 text 会把「图纸名称 = 入户鞋柜」读成空，进而误判 R13。`audit.py` 已同时采集 tag，遇到「图纸名称/订单编号为空」时先用 `texts` 复核一遍。
- **字体必须按声明渲染**：`render_pages.py` 不再统一改 `simhei.ttf` / 清空 `bigfont`，而是由 `text_fonts.py` 按原样式字体解析：TTF/TTC 用原文件，SHX 用真实笔画字形，`font + bigfont` 按 CAD 规则混合渲染中文（如 `gbenor.shx + gbcbig.shx`、`tssdeng.shx + hztxt.shx`）。字体目录自动找本机 CAD Fonts + `DWG_AUDIT_FONT_DIRS` + 图纸目录，找不到声明字体才回退并在 `pages.json.font_warnings` 记录；不要改回统一黑体。
- **分页放大发糊**：ezdxf 产出的是矢量 SVG，发糊来自报告缩放曾用 CSS `transform: scale()` + `will-change: transform` 把整层当位图放大。`build_html.py` 现改为放大时设置 `.stage` 的 width/height 布局尺寸并仅做平移，让浏览器按矢量重绘；改动缩放逻辑时不要恢复 `scale()` 缩放整层。
- **线条发灰**：ezdxf 的 viewBox 宽约 100 万单位，原始 `stroke-width` 换算后是亚像素。`themes.py` 用 `non-scaling-stroke` 锁成屏幕固定 px，不要改成乘系数。
- **分页切丢内容**：图框块 bbox 只覆盖信息栏时（块名可能是 `WRRW`、`1212` 这类乱码），自动分页会把内容裁掉。改用 `--frames` 手工给矩形。
- **整图入每页导致 5–9MB/页**：必须按页框裁剪实体，`render_pages.py` 已做，别直接渲染整图。
- **报告页数对不上**：`--frames` 的矩形顺序即页码顺序，按「先上后下、再左到右」给。
- **图没渲染出来会连带判错分**：曾因 MTEXT 渲染缺陷看不到「设计信息」，把写全的灯带型号判成缺失，白扣分。判定前先确认关键栏目在图上确实可见；`facts.json` 里有值而图上空白 = 渲染问题，不是数据问题。
- **页标题优先取信息栏「图纸名称」**：`page_analysis.py` 已这么做。如果报告里页标题是「俯视图 · 立面图」这类视图拼接，说明该页信息栏没填图纸名称（本身是 C2/A4 的问题），不是脚本出错。
- **按页判视图完整性会误伤跨图框的柜子**：一个柜放不进一张图框时会拆两张，俯视在第3页、结构图在第4页；按页判就会给两份「缺视图」。判 R6 只读 `cabinets.json`（按「图纸名称」归柜、跨页合并视图），不要拿 `pages_analysis[].views` 逐页比。
- **制图栏的姓名+电话是正常的**：`contact_hits[].allowed == true` 表示这是制图/绘图栏署名（或与制图栏同人的「设计师」栏），放行，不进红线也不扣分；只有 `customer_side` 且未放行的才判 R2。
- **五金只核厂家/名称**：`key_info["五金"].verdict` 为 `name_mismatch` 才命中 R16；`need_confirm` 表示名称无法归类、只写了规格或没加载产品库，转人工，不要硬判；规格不强制审核且无缺规格提示，客户自购直接放行。整改建议直接取 `items[].suggest`。
- **产品库更新后要重跑编译**：`hardware-library.json` 由 `tools/build_hw_library.py` 生成，手工改会在下次重建时被覆盖。
- **云端更新清单与校验**：`manifest.json` 的 `update.manifest_url` 默认已指向 GitHub 仓库 `lxj5820/dwg-audit` 的 `release/manifest.json`（自托管时替换成自有 HTTPS 地址，勿留占位地址）。云端 manifest 必须带 zip 的 SHA256；zip 默认裸根（`SKILL.md` 在第一层），旧的多层 `dwg-audit/` 布局更新器同样接受。
- **标注框别只框住标题文字**：`anchor` 只能定位文字本身，标「视图缺失/结构表达不全/小字密集」这类问题时，框要圈住视图或文字块（用 `bbox` 或加大 `pad`），否则框看起来像标了个标签。出图后用 Edge 无头截图目检一遍再交付。
- **OLE 负载会让整条流水线变慢甚至卡死**：`OLE2FRAME`（嵌入的 Excel/图片）会带几十 MB 二进制进 DXF。样本 11 个 OLE 占 42.7MB 的 39.8MB，几何只有 0.6MB。`dwg2dxf.py` 已自动**先抽取再剥离**（42.7MB → 2.9MB），原件留 `raw/`、嵌入对象留 `ole/`。剥离按组码对步进 2 删除，**不要改成按行遍历**——切在值行上会写出非法 DXF（`Invalid group code ""`），ezdxf 直接打不开。
- **OLE 的 bbox 两个 y 端顺序与 pages.json 相反**：`pages.json` 是 `[x0, y_bottom, x1, y_top]`，`OLE2FRAME` 是 `[x0, y_top, x1, y_bottom]`。直接套 `min/max` 会算成负高度、重叠面积恒为 0，于是所有 OLE 被判成「页外」而不报错。`ole_overlay.py` 的 `norm()` 已统一，别去掉。
- **OLE 位图绝不能塞进 SVG**：报告用 `<img src="pageN.svg">`，SVG 处于静态图像模式，
  内部 `<image href="data:...">` 会被 Chromium 静默丢弃 —— 页面正常、那块就是黑的，且不报错。
  PNG/JPEG、大图小图都试过，一样。位图必须放 HTML 层叠加。
- **单文件模式别在 `<script>` 里再套 `<script>`**：`var IMG={...}` 必须作为赋值语句插进已有脚本块，
  内层出现 `</script>` 会让解析器提前收尾，整段 JS 变语法错误 → 全站图片不显示（首屏还看着正常，很有迷惑性）。
- **`ole_overlay.py` 必须可重复执行**：它把图包在 `<g id="ole-layer">` 里，重跑先摘掉再插。改成直接 append 会让同一张图叠十几遍，SVG 体积翻倍且渲染变慢。
- **OLE 里多半是位图，不要指望抽文字**：实测 11 个全是产品实拍/效果图（`CONTENTS` 流 BMP）。想从 OLE 里读 Excel 明细需要走 `\x01Ole10Native`，且 Excel 版本可能解不出，此时按 L3 兜底列清单，不要硬判。
- **引擎差异只在自定义对象上**：cadcraft 与 ODA 对普通 AutoCAD 图的抽取结果等价；但天正/浩辰图的墙、门窗在 cadcraft 里会被静默丢弃，`auto` 已按名字痕迹自动回退 ODA。判定前想确认走的是哪条路，看流水线首行的 `[引擎]` 输出。

## 判定口径速查（单一真相源在 `standards/`）

> **单一真相源**：完整条文与例外一律以 `standards/redlines.md`、`standards/scoring.md`、`standards/README.md` 为准；本节仅作流程执行时的关键防呆索引，不另造口径。

- **判定范围（最高优先级）**：只判图框内（`page >= 1`），客户原图区（`page == 0`）不判不扣分；打叉作废区只认 `voids.json` 的 `strong`（整页跳过）与 `noise`（忽略），无局部作废。
- **R2 联系方式**：只禁止客户及客户方设计师，只读 `contact_hits[]`（图框内且已排作废页）；制图/绘图栏等我方署名（`allowed: true`）完全放行不扣分。
- **R5 一框多柜**：允许同柜多面同页（不判 R5、不扣 A2），仅跨柜同框未拆分命中 R5。
- **R6 视图完整性（按图纸名称跨页合并）**：读 `cabinets.json` 的 `required`/`missing`/`complete`；门图 ≡ 立面图，取消「剖面代侧视」（不以 `side_ok`/`side_source` 替代判定）；无图纸名称页统一归入 `unassigned_pages`（`judgeable: false`，按 R13/C2 处置不重复判 R6）；缺视图命中 R6/R7 时不在 B 组重复扣分。
- **R9 / R10 / R13 / R15 / R16（R8、R14 已停用）**：R9 仅核对实际插入的图框块名是否为 `泛微图框-2026新`（`frame_state` 为 `new` 或全部旧块获特批的 `allowed` 通过；`old`、`mixed` 新旧混用、`none` 均命中，不得因混用中有新框整图通过，页/块见 `template.old_frames` / `old_frame_pages` / `old_frame_blocks`）；图框仅审核右侧信息栏（底部固定栏与左侧边框不审）；R10 同查 `dim_layers_frame` 与 `dim_layers_frame_override`（防剔除放行层后空数组误判）；R13 订单号/订单编号逐页读 `order_no`（`ZD-`/`BJ-` + 6 位数字）；R15/R16 读 `key_info`（`facts_summary.key_info_by_page` 任意页数均逐页完整保留，不再按 80 页阈值整批省略；五金只核厂家/名称，`match_by: "override"` 放行须留痕，`hints` 仅提示不判红，不强求规格，客户自备直接放行，设计信息栏允许空白）。
- **E 组（E1 字高审核已停用，5 分重分配为 E2=1 / E3=2 / E4=2）**：不再审核字高 <60；E2 打印样式查 PDF，未提供按 50% 计。
- **局部口径覆盖（`standards/overrides/`）**：有效白名单为 `R9`/`R13`/`R16`/`R6`/`R10` + `notes_for_reviewer`（旧配置中的 `R14`/`E1` 平滑忽略并报 `deprecated_rule`/`deprecated_only` warning）；凡 `active_overrides[]` 含非空 `applied_effects`（或 `cabinets[].override_ids` 非空），写 `report.json` 时必须披露到 `policy_overrides[]`（与视觉复核 `overrides[]` 严格分轨）并在 `line` 注明放宽项数；治理边界见 `standards/README.md`。

## 问题点精准标注（默认必做，见第 5 步）

> 2026-11-18 起由「可选」改为默认。除非用户明确说「不要标注」，每份报告都要有精准框。

- 输入是 `<工作目录>/marks.json`，按文字锚点自动定位，不再手写 ISSUES 字典
- 无文字可锚的（空图框、缺视图、空栏位）用 `bbox` 区域框，标「此处应补」
- `markup_issues.py` 输出 `img/marked/`，并写回 `marked_variants` / `marked_issues`
- `build_html.py` 自动切换标注图，页头有「标注 N」开关，图纸下方渲染问题卡；
  `page_notes` 与问题卡按 4 字窗口去重，未覆盖的作为「其他观察」淡色列出
- 坐标映射：页框 bbox → SVG viewBox `(x-x0)/(x1-x0)*1e6`，Y 轴翻转；
  框用 `non-scaling-stroke`，缩放平移不失真
- 原图区（图框外）的问题标不进分页图，写在 `manual[]` / `page_notes` 里说明

目检标注位置：Windows 无 cairo，SVG 用 Edge 无头截图（`--headless=new --screenshot`）转 PNG 看一眼，
不要只信坐标换算。


## 2.3.3 流程补充

1. **优先读取 `facts_summary.json`**：`run_all.py` 在保留完整 `facts.json` 的同时自动生成精简版 `facts_summary.json`（含右侧信息栏配对、关键项、三视图尺寸候选 `view_dim_checks`、以及 `active_overrides[]` / `override_diagnostics[]`），审图判定优先读它。
2. **存疑页视觉复核**：遇到信息栏配对为空、视图缺失（含 `door_assumed: true`）或 `view_dim_checks` 候选冲突时，运行 `python tools/visual_verify.py "<工作目录>" --auto` 导出高清 PNG 二次核验（自动跳过 `kind == "cover"` 非柜体/花色表页，精确按页框裁切防串页，并自动将白底纯白/近白 TrueColor 实体反色为清晰深色）；若有改判，在 `report.json` 中写入 `overrides[]` 留痕（注意与局部口径覆盖 `policy_overrides[]` 严格分轨）。
3. **自动校验**：`workflow/report.py` 出报告前会自动运行 `tools/validate_report.py` 校验 `report.json`（含 `overrides[]` 与 `policy_overrides[]` 漏报交叉检查，如需跳过可传 `--skip-validate`）。
