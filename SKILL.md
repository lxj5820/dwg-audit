---
name: dwg-audit
display_name: 深化图纸验收
display_name_en: DWG Shop Drawing Audit
version: 2.5.2
updated: 2026-12-22
author: 薛健
category: office
allowed-tools: Read, Write, Edit, Glob, Grep, Bash
description: "审核深化设计 DWG 图纸是否符合《深化图纸输出标准》，输出单文件 HTML 验收报告（评分、红线命中、逐页矢量预览、OLE 嵌入对象回贴、问题点精准框标注、修改意见）。当用户说「审核/验收/检查这张图纸」「这份深化图合不合规/能不能下单」「跑一遍深化图纸输出标准」，或提供 .dwg/.dxf 深化图纸路径时使用。覆盖图框分页、标准图框块名（泛微图框-2026新）、视图完整性（按图纸名称分柜、跨图框合并；门图≡立面图，带柜门须结构图+剖面图，橱柜不要求结构图，非柜体/花色表豁免）、图层、右侧信息栏缺项、订单编号格式（ZD-/BJ-）、联系方式与栏位归属、五金厂家/名称与产品库一致性；DWG 转 DXF 双引擎（cadcraft + ODA）内置，天正/浩辰图自动走 ODA。判定范围严格限定在图框内，打叉作废区域不复核、报告末尾单列。不触发：非 DWG/DXF 的图纸格式、纯绘图改图、仅要图纸转图片、与该标准无关的通用 CAD 问答。"
description_zh: "审核深化设计 DWG 图纸是否符合《深化图纸输出标准》，产出单文件 HTML 验收报告（评分、红线命中、逐页矢量预览、OLE 回贴、问题框标注、修改意见）。触发：「审核/验收/检查这张图纸」「合不合规/能不能下单」「跑一遍深化图纸输出标准」，或给出 .dwg/.dxf 深化图路径。不触发：其他图纸格式、纯绘图改图、仅要图纸转图片、与该标准无关的 CAD 问答。"
description_en: "Audits detailed (shop) drawing DWG files against the internal Shop Drawing Output Standard and produces a single-file HTML acceptance report with scores, red-line hits, paginated vector previews, re-embedded OLE objects, issue callout boxes and revision comments. Use when the user asks to audit, check or accept a drawing, asks whether a shop drawing is compliant or ready for production, or supplies a .dwg/.dxf shop drawing path. Covers frame pagination, standard title-block frame name, view completeness, layers, missing right title-block fields, order-number format, contact-field ownership and hardware-name consistency with the product library; DWG-to-DXF conversion ships two engines (cadcraft + ODA). Scope is limited to inside the drawing frame; crossed-out void areas are not re-checked. Do not trigger for non-DWG/DXF formats, pure drafting or editing, image-only conversion, or generic CAD questions."
---

# DWG 深化图纸验收

> 版本 **2.5.2** · 变更见 `CHANGELOG.md`

把一份深化图纸 DWG 变成一份可交付的验收报告：分数、红线命中、逐页矢量预览、OLE 嵌入对象、问题明细与修改意见，产出**单文件 HTML**。

**核心分工：脚本只产事实与出图，红线判定由你按判据条文完成。** 不要把判定交给正则——本 skill 的历史误判全出在这一步。

## 目录

| 目录 | 放什么 | 什么时候动 |
|---|---|---|
| `tools/` | 全部执行脚本（转换、抽取、渲染、报告） | 改实现 |
| `workflow/` | 流程编排 `run_all.py`、流程说明 | 改流程 |
| `standards/` | **审图标准**：红线、打分、五金库、局部口径覆盖 `overrides/` | 改判据 / 登记特批 |
| `output/` | **输出标准**：报告字段、主题、版式 | 改报告 |
| `docs/` | **一线文档**：设计部/审单部上手指南（`USER_GUIDE.md`）与误报/漏报反馈模板（`FEEDBACK_TEMPLATE.md`） | 改培训与反馈流程 |
| `vendor/` | 转换器二进制：`cadcraft/`（53MB）+ `odacvt/`（ODA 27.1.0，70MB，需整目录保留） | 升级引擎 |
| `samples/` | 回归样本 | 加用例 |

## 依赖（完整包，无需额外下载）

- Python 3.10+，核心包：`ezdxf`、`olefile`、`Pillow`；视觉复核额外需要 `matplotlib`
  - 运行流水线（`run_all.py`）与视觉复核（`visual_verify.py`）前会自动体检依赖，缺少时给出友好提示（绝不静默安装）
  - 环境体检：`python tools/check_env.py --check`；一键安装核心依赖：`python tools/check_env.py --install`（含视觉复核加 `--with-visual`，也可用 `pip install -r requirements.txt`）
- DWG 转换器**两套都已内置**，零配置：
  - `vendor/cadcraft/cadcraft-cli.exe`（默认引擎，快）
  - `vendor/odacvt/ODAFileConverter.exe`（ODA 27.1.0，天正/浩辰图兜底；**必须整目录保留**，`.dll`/`.tx`/`platforms/`/`imageformats/` 缺一不可）
  - `--engine cadcraft|oda|auto`，`auto` 检出天正/自定义对象痕迹时自动改走 ODA；也可用环境变量 `CADCRAFT_CLI` / `ODA_CONVERTER` 指向外部副本覆盖内置

## 命令速查

```bash
# 环境体检与一键安装依赖（纯标准库；--check 只读不安装，--install 显式安装）
python tools/check_env.py --check
python tools/check_env.py --install
python tools/check_env.py --install --with-visual

# 六步流水线：抽 OLE + 剥离 → 分页矢量 → 叉号检测 → facts.json / facts_summary.json → 归柜 → OLE 位置
python workflow/run_all.py "<图纸.dwg>" "<工作目录>"

# 视觉复核（自动筛选存疑页并导出高清整页 + 信息栏 PNG，供多模态模型二次核验）
python tools/visual_verify.py "<工作目录>" --auto

# 写完 report.json 后，一条命令出报告：校验 report.json → 自动标注 → 画框 → 出 HTML
python workflow/report.py "<工作目录>" --out "<输出>.html"
# 对外分享：明确选用脱敏版（默认输出 report_redacted.html，不覆盖完整版）
python workflow/report.py "<工作目录>" --redact --out "<输出>.html"
# 声明本次审核模型（写入 review_provenance.json，报告顶部显示「审核模型」；不声明且无记录则显示「未记录」）
python workflow/report.py "<工作目录>" --out "<输出>.html" --review-model "你的模型名" --review-version "已有版本"
# 外部审图结果（真实返回的 model / model_version）；多个模型可重复 --review-model；纯规则机检用 --review-rule-only
python workflow/report.py "<工作目录>" --review-model "审图模型" --review-result "external/visual_result.json"

# 单独校验 report.json（铁律、红线编号、分数一致性、overrides[] 与 policy_overrides[] 留痕）
python tools/validate_report.py "<工作目录>"

# 一键跑合成 DXF 回归测试集
python tests/test_regression.py

# 只要 HTML、不要自动标注时
python tools/build_html.py "<工作目录>" "<工作目录>/report.json" "<输出>.html" --single

# 检查/自动静默升级/手动安装新版本（云端清单默认指向 GitHub Releases）
python tools/update_skill.py --auto           # 开工前自动静默升级（含 .git 仓库保护与失败静默降级）
python tools/update_skill.py --check          # 只报版本差异，不改动任何文件
python tools/update_skill.py --update --yes   # 备份 → 换目录 → 失败自动回滚 → 自动清旧版本
python tools/update_skill.py --clean-only     # 只清理遗留的 .bak-/.old-/.failed-（不联网）
```

常用参数：`--engine cadcraft|oda`、`--keep-ole`（不剥离）、`--resume`（按 `run_manifest.json` 校验输入/参数/上游产物/版本后才复用；旧目录无清单会重跑）、`--force "客户姓名"`（分页锚点）、
`--frames "x0,y0,x1,y1;..."`（手工给页框，最后手段）、`--overrides-dir <目录>`、`--no-overrides`、`--as-of YYYY-MM-DD`、`--redact`（对外脱敏版，仅 `workflow/report.py` / `tools/build_html.py`）、
`--review-model "名称" [--review-version "版本"]`（可重复）、`--review-result <外部结果.json>`、`--review-provenance <来源.json>`、`--review-rule-only`。
`run_all.py` / `report.py` / `build_html.py` 都接受上述审核模型参数；报告顶部区分「调用方声明」与「外部返回」，多个模型逐个列出。来源记录绑定当前图纸（名称+内容哈希）：同一目录换图后旧模型记录不沿用，新图未声明显示「未记录」，有新声明或外部返回按本次显示，同图有效 `--resume` 仍复用并保留记录。换模型或换图而 `report.json` 未重新判定时默认拒绝出报告（确认只是补录/更正记录才加 `--allow-stale-report`），被拒绝的模型变更不写入来源、不污染旧报告，无参数重试仍按原模型成功。

**两类报告（默认内部完整版）**：默认 `report.html` 保留全部原图页、OLE 位图与原文，顶部带「敏感信息提示」，工作目录同时生成 `SENSITIVE_NOTICE.txt` 说明留存边界（不自动删除任何记录）。`--redact` 明确生成对外脱敏版：正文替换已知敏感字段、联系方式、订单/证件号码、文件标识、审批人与非通用图纸原文；原图矢量页（文字已转轮廓）、标注图、OLE 位图、复核截图无法可靠脱敏，全部省略并在顶部提示；保留审核模型标签、审核结论/明细和由坐标生成的空白问题位置示意，写出前做残留自检。脱敏不能保证识别所有自由文本，对外发送前仍需人工复核。

> **审图读取建议**：判定红线时优先读取精简版 `facts_summary.json` 与 `cabinets.json`，仅在需要核对某页原始文字坐标时再查阅完整 `facts.json`。遇到信息栏配对为空、视图缺失（含 `door_assumed: true` 需确认是否真带门）或联系方式归属存疑时，运行 `python tools/visual_verify.py "<工作目录>" --auto` 导出高清 PNG 并结合视觉复核，降低纯文本误判。

**尺寸一致性只核对三视图。** 同柜、同面、同基准下，只比较各视图直接标出的总宽、总高、总深。18 mm 板件厚度允许留空。不得把内空或分段尺寸相加与总尺寸比较，也不得补算板厚。评分、复核和报告均执行此规则，缺少可比总尺寸就跳过该方向。

## 启动检查（开工前自动静默升级，不打扰用户）

开工前先跑一次 `python tools/update_skill.py --auto`（默认带 `--quiet` 输出单段 JSON，含 5 条护栏、异常退出码 0 静默降级），按返回结果分流：

| `--auto` 返回 `status` | 该怎么做 |
|---|---|
| `up_to_date` | **什么都不说**，直接进入审图 |
| `updated` | **已完成自动静默升级**，重新读取新版 `SKILL.md` 与 `standards/` 后直接进入审图（无需停下询问，可顺带一句话告知「已自动升级至 X.Y.Z」）。**lite 包在版本号相同但云端为完整包时也会自动替换**：结果带 `bundle_from=lite` / `bundle_to=full`，按同样动作重新读取 SKILL.md |
| `skipped_git_repo` / `skipped_disabled` / `skipped_error` | 本地 `.git` 开发库、关闭开关、或断网/超时/校验失败（已自动回滚清理残骸）→ **静默跳过**，继续用当前版本审图，绝不打断正事 |
| 环境本身有问题（缺 python、脚本不存在） | 静默跳过，不要花时间排查 |

硬规矩：

- **一次会话只在开工前跑一次，绝不在审图跑了一半时升级**（避免同一次审图前后口径/脚本不一致）。
- **关闭方式**：用户明确说「不要检查更新」「不要更新」「离线跑」时整轮跳过；也可通过环境变量 `DWG_AUDIT_NO_AUTO_UPDATE=1` 或 `manifest.json` 中 `update.auto_update: false` 持久关闭（离线不联网、不改文件）。

## 去哪读什么

| 要做的事 | 读这个 |
|---|---|
| 跑流程、看产物结构、排查失败 | `workflow/WORKFLOW.md` |
| 判红线（12 条生效：R1–R7、R9–R10、R13、R15–R16；**R8、R14 已停用**；R9 看 `facts.json.template`） | `standards/redlines.md` |
| 核三视图总体尺寸候选（R17，`view_dim_checks[]` 只提示、不判红、不扣分） | `standards/redlines.md`「三视图总体尺寸核对」 |
| 查/配图框插入缩放上限（`A1.max_frame_scale` 特批，仅放宽等比放大） | `standards/README.md`「图框判定」+「局部口径覆盖」 |
| 查打叉作废区域（不复核） | `voids.json` + `standards/redlines.md`「不复核区域」 |
| 打六组架构分数（A–E 五组计分共 100 分，**34 个有效计分点**，E1 已停用；F 组仅检验不计分） | `standards/scoring.md` |
| 核五金名称与产品库 | `standards/README.md`「五金名称库」+ `standards/hardware-library.json` |
| 配置/查阅局部口径覆盖（特批放宽） | `standards/README.md`「局部口径覆盖」+ `standards/overrides/_template.json` |
| 写 report.json（含 `policy_overrides[]` / `overrides[]` 双轨留痕） | `output/report-schema.md` |
| 调报告配色与版式 | `output/README.md` |
| 看视图完整性结论（按图纸名称跨页合并） | `view-integrity.md` + `view-integrity.json` |
| 面向设计部/审单部的一线指南与反馈工单 | `docs/USER_GUIDE.md` + `docs/FEEDBACK_TEMPLATE.md` |
| 发版、换产品库、查更新 | `workflow/MAINTAIN.md` |
| 每个脚本吃什么吐什么 | `tools/README.md` |

## 三条铁律

1. **只判图框内**（`page >= 1`）。客户原图区（`page == 0`）不判红线、不扣分，没有任何例外。
2. **脚本不给结论**。`facts.json` 里只有事实与证据；判不判、判多重，按 `standards/` 的条文来。
3. **原图区不写进正文**。原图区（`page == 0`）的经销商名、设计师电话、旧标注不进 `redlines[]` / `issues[]`，也不扣分。

## 边界

- 只读本地文件；图纸不上传任何外部服务
- 不改原图；`raw/` 里的转换原件与本 skill 无关，不要删
- 精确工程量、报价口径仍需人工复核图块口径
