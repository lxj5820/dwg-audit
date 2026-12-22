# 版本记录

## 2.5.2 — 2026-12-22 尺寸判定只核三视图总尺寸、板厚留空出图修复

- **尺寸一致性只核对同柜同面三视图的对应总宽、总高和总深**（`tools/audit.py`、`tests/test_regression.py`）。取消内空分段与总尺寸的求和校验及相关扣分，18 mm 板厚允许留空，不补算板厚、不用最长分段冒充总尺寸；缺少可比总尺寸的方向跳过。真实跨视图总尺寸差异仍按原容差提示；手工改写尺寸按图面值比较，空白/占位符不参与；同页 A/B 面隔离，不串面比较。
- 修复部分板厚标注留空后，因缺少文字坐标导致分页矢量图和视觉复核出图中断的问题（`tools/paginate.py`、`tools/render_pages.py`、`tools/visual_verify.py`）。原尺寸线保留，文字仍为空。
- 报告口径同步（`standards/redlines.md`、`standards/scoring.md`、`output/report-schema.md`、`workflow/WORKFLOW.md`、`docs/USER_GUIDE.md`、`SKILL.md`、`tools/validate_report.py`）：统一为只核三视图总尺寸，校验器拦截仍写内空求和、尺寸链闭合或「18 mm 板厚留空扣分」的报告说明。主回归 492/492 通过。

## 2.5.1 — 2026-12-17 六项优化、分页矢量与原字体、报告显示 AI 模型、中文读回编码与回归解释器改进（全量回归 **13 个用例文件全过**，0 失败）：

- **新特性 · 报告显示 AI 模型**（`tools/review_meta.py`、`tools/build_html.py`）：页头「审核模型」标签与统计条「AI 模型」chip 同源展示，区分调用方声明、外部返回、纯规则与未记录；来源绑定图纸名称与内容 SHA-256，无记录显示「未记录」、绝不冒用开发助手模型。`tests/test_report_model.py`（59 项）、`tests/test_model_source_isolation.py`（51 项）。
- **新特性 · 分页矢量放大清晰**（`tools/build_html.py`、`tools/render_pages.py`）：报告缩放由整层 CSS `transform: scale()` 放大位图，改为按目标尺寸调整舞台宽高让浏览器重绘 SVG，`transform` 仅平移；移除缩放层 GPU 位图缓存。`tests/test_report_marker_scale.py`（16 项）验证 1.0/1.3/2.5/8.0 倍下标注框定位不变。
- **新特性 · 原始字体渲染**（`tools/text_fonts.py`、`tools/render_pages.py`、`tools/text_metrics.py`）：按图纸样式声明的 TTF/TTC 与真实 SHX 笔画（含 bigfont）渲染，支持 `DWG_AUDIT_FONT_DIRS` 字体目录，缺字体才回退并在 `pages.json.font_warnings` 留痕；修复无扩展名字体名误判为 SHX 导致宋体/微软雅黑/楷体/新宋体错误回退的问题；渲染与标注框度量共享字体解析。真实 R2007/R2004 图纸已验证。`tests/test_vector_fonts.py`（29 项）。
- **新特性 · 标注框真实字形定位**（`tools/text_metrics.py`、`tools/auto_marks.py`）：依据实际渲染字形轮廓与块变换计算文字及逐行外框，修复嵌套块、旋转文字、多行 MTEXT、重复文字、页边归页、去重、越界裁剪与编号遮挡；验收标准为字形面积与采样点覆盖均不低于 0.99、紧贴度 1.0–2.5。`tests/test_annotation_location.py`（16 项）、`tests/test_annotation_render_glyph.py`（13 目标/30 检查）。
- **改进 · R9 图框、超过 80 页与 R2**（`tools/audit.py`、`tools/overrides.py`、`standards/`、`output/report-schema.md`）：R9 按模型空间图框插入区分 new/old/mixed/none 并记录旧块和所在页，混用不再整图通过；超过 80 页时 `key_info_by_page` 完整保留每页关键信息；R2 联系方式正则增加数字边界，长编号不再误报为手机号/座机。`tests/test_regression.py`（463 项）。
- **新特性 · 报告隐私与脱敏**（`tools/report_privacy.py`、`tools/build_html.py`、`output/`）：新增 `--redact` 独立对外脱敏报告，默认保留内部完整版与原始记录，写出前检查敏感值、联系方式、图片、base64、路径与文件名残留，附 `SENSITIVE_NOTICE.txt`。`tests/test_report_privacy.py`（44 项）。
- **新特性 · 模型来源绑定与续跑**（`tools/run_manifest.py`、`tools/review_meta.py`、`workflow/run_all.py`）：六步运行清单按输入/参数/版本/输出指纹追踪，换图/换规则/换参数/换模型或产物被修改时按需使相关步骤与下游失效；来源文件绑定图纸名称与 SHA-256，防止换图继承旧模型，过期报告默认拒绝重建。`tests/test_resume_manifest.py`（65 项）。
- **新特性 · 更新与发布安全**（`tools/manifest_crypto.py`、`tools/update_skill.py`、`tools/publish_release.py`、`docs/UPDATE_SECURITY.md`）：Ed25519 清单签名与验签、防版本回退、下载与解压资源上限、失败保护、HTTPS 证书校验与自定义 CA、`--pubkey` 固定公钥；默认严格策略，未签名或不可信来源拒绝自动更新。正式生产签名密钥尚未落实。`tests/test_update_security.py`（100 项）。
- **改进 · 性能、转换器与自动回归**（`tools/dwg2dxf.py`、`tools/ole.py`、`tests/bench_memory.py`、`tests/run_regression.ps1`、`.github/workflows/windows-regression.yml`）：OLE/ACIS 清理与 Unicode 规范化流式处理，渲染内存感知并发限制，DXF 编码按 `$ACADVER` 与内容选择；新增 Windows 回归脚本、依赖约束与 GitHub Actions 工作流。多个处理步骤峰值内存明显下降。`tests/test_dwg2dxf_resource.py`（108 项）。
- **修复 · DXF 中文读回乱码**（`tools/dwg2dxf.py`，返修）：`_normalize_unicode` 编码分派由「无脑 GBK+ANSI_936」改为以真实文件头 `$ACADVER` 分派（实测 ezdxf 1.4.5 读回规则）：
  - AC1021+（R2007 起，含 R2010=AC1024 / R2013=AC1027）一律按 UTF-8 读回、无视 `$DWGCODEPAGE`：`\U+` 转义解为 UTF-8 字节、原始字节非 UTF-8 的按 GBK 转码、codepage 归 `ANSI_65001`；
  - 老版本（如 R2000=AC1015）按 `$DWGCODEPAGE` 读回：`\U+` 解为 GBK 字节、混排 UTF-8 中文转码 GBK、codepage 归 `ANSI_936`；原始字节本身非 UTF-8（已是合法 GBK 形态）原样保留；
  - `\u+` 小写转义一并解码（扫描与 sub 判定统一，`re.IGNORECASE`）；两遍流式（内存 O 单行）与「无改动不落盘」语义不变。
  - 新增 `tests/test_dwg2dxf_normalize_readback.py`（53 项）：四版本真实 `$ACADVER` 头核实 + 纯转义/混排/已有中文/GBK 自愈/合法老文件不动，全部重新 `ezdxf.readfile` 验证读回文本。
- **改进 · 回归解释器选择**（`tests/run_regression.ps1`，返修）：优先级 `-Python` > `DWG_AUDIT_PYTHON` > 自动探测（PATH `py/python/python3` → 注册表 PythonCore → 常见安装目录含 `.workbuddy`），逐候选 `python -c "import sys"` 实测；按路径跳过 `%LOCALAPPDATA%\Microsoft\WindowsApps` 占位符别名（不执行、防商店弹窗）；找不到解释器输出 `[no-python]` + 三选一操作提示并 `exit 1`；头部行输出 `[source=arg|env|auto]`；不安装、不改系统环境、不写死用户名。新增 `tests/test_regression_runner.py`（25 项）。
- **文档与版本同步**（`SKILL.md`、`docs/USER_GUIDE.md`、`manifest.json`、`workflow/MAINTAIN.md`）：版本号统一升至 `2.5.1`，`updated` 为 `2026-12-17`，补记统计条「AI 模型」chip 说明；修复打包排除规则，避免 `.pytest_cache` 与运行产物进入安装包。

## 2.5.0 — 2026-12-16三视图总体尺寸核对升级、图框插入缩放特批与 lite 自动换完整版（回归测试 **406 → 445 项**，+39 项）：

- **口径升级 · R17 三视图总体尺寸核对**（`tools/audit.py`、`standards/redlines.md`、`standards/scoring.md`、`output/report-schema.md`）：
  - 由旧「最近视图标题归组 + 出候选」重写为结构化三轴核对：按标注包围盒间隙聚类视图区域，绑定 `view_type`/`face_id` 并隔离附件小件；单页执行长对正（总宽 W）、高平齐（总高 H）、宽相等（总深 D，支持多深集合包含校验），统一容差 ±2.0mm。
  - `view_dim_checks[]` 新增页级 `verdict`（`ok`/`need_confirm`/`mismatch`）、结构化 `views[]`（`overall_w/h/d`、`overall_d_values`、`is_attachment`）、逐轴 `checks[]` 与候选 `axis`/`verdict`/`confidence`/`diff`/`possible_craft_offset`；识别常见工艺口径差（门板厚/背板/踢脚/收口等），1 对 1 无佐证或橱柜/上下柜模糊场景降为 `need_confirm`。
  - **只出提示、不判红线、不扣 B/D 组分数**：`mismatch` 写 `manual[]` 或 `issues[].sev:"提示"` 供人工复核，`need_confirm` 转人工/视觉复核；`facts_summary.json` 摘要保留 `verdict` 与核对计数。
- **新特性 · 图框插入缩放判定与 `A1.max_frame_scale` 特批**（`tools/audit.py`、`tools/overrides.py`、`standards/overrides/_template.json`、`standards/README.md`）：
  - `facts.json.template` 新增 `scale_limit`（默认 30.0 倍）/ `scale_tolerance`（0.05）、`frame_scales`（每页 `{page, scale, xscale, yscale, ok}`）、`scale_exceeded_pages` / `scale_ok` 与 `non_uniform_scale_pages`：**可以小，不能大**；非等比缩放单独记录，且绝不进入可放宽的超限页集合。
  - 局部覆盖白名单新增 `A1.max_frame_scale`（标量，仅允许 `[30.0, 60.0]`；`disable`/`allow_none`/`allow_non_uniform` 等越权子键 Fail-Closed 拒载），高优胜出并记 `shadowed_by`。
  - 运行时 `_apply_template_overrides` 仅在存在图框块且确有原先超限页被放行时才放宽上限，保留 `raw_scale_limit`/`raw_scale_exceeded_pages` 原值并写入 `applied_effects`（clause=`A1`）；`frame_state=="none"`（无图框块）与非等比缩放页**绝不放宽**，双轨留痕转入 `policy_overrides[]`。
- **文档与版本同步**（`SKILL.md`、`docs/USER_GUIDE.md`、`manifest.json`）：版本号升至 `2.5.0`；`SKILL.md` 增 R17/A1 查读入口，标准与报告 schema 明确 R17 只提示、A1 缩放非红线。
- **新特性 · lite 版开工自动替换为完整版**（`tools/package_skill.py`、`tools/publish_release.py`、`tools/update_skill.py`、`SKILL.md`）：lite 包打包时写入 `bundle.kind: "lite"`（不再谎报 full），发布清单按 zip 名写入 `bundle.kind`；`update_skill.py --auto` 在**版本号相同但本地 lite、云端 full** 时也执行静默替换，返回 `bundle_from`/`bundle_to`，沿用既有 `updated` 路由重新读取 SKILL.md。解压后校验包内 bundle 防环，历史清单无 `bundle` 字段时按 full 兼容；5 条护栏、强制 SHA256、`_user_meta.json` 保留与原子回滚不变。
- **回归测试扩充**（`tests/test_regression.py`）：新增 R17 三轴判定/工艺口径差/宽相等 depth 核对、A1 缩放判定/特批放宽/参数边界 Fail-Closed，以及 lite→full 端到端替换、防环、护栏与 bundle 元数据共 39 项断言。

## 2.4.2 — 2026-12-15

自动静默升级上线与更新器安全加固、口径最终收口（回归测试 **377 → 406 项**，+29 项）：

- **新特性 · `update_skill.py --auto` 自动静默升级与 `--quiet` 模式**（`tools/update_skill.py`、`manifest.json`）：
  - 开工前单次执行 `python tools/update_skill.py --auto`（默认开启 `--quiet` 仅输出单段 JSON），有新版时自动完成校验、备份、原子替换与旧备份清理，无须打断用户确认。
  - 内置 **5 条安全护栏**：`DWG_AUDIT_NO_AUTO_UPDATE=1` 环境变量关闭（`skipped_disabled`）、`manifest.json` 中 `update.auto_update: false` 关闭（`skipped_disabled`）、安装目录含 `.git` 本地开发仓库自保护（`skipped_git_repo`）、强制 SHA256 校验与失败自动回滚清残骸、独立超时控制（检查 10s / 下载 120s）且任何异常均捕获降级为 `skipped_error`（退出码 `0`，绝不阻断审图）。
- **安全加固 · 占位域名全来源拦截、回滚残骸清理与 POSIX symlink 校验**（`tools/update_skill.py`）：
  - 统一对所有清单 URL 来源（本地 `manifest.json`、`--manifest-url`、环境变量 `DWG_AUDIT_MANIFEST_URL`）拦截 `example.com` 等占位域名；
  - `--auto` 升级失败回滚后自动清理遗留的 `.bak-` / `.failed-` 残骸目录；
  - 补齐 zip 成员 POSIX 符号链接（symlink）校验拦截。
- **文档与版本同步**（`SKILL.md`、`workflow/MAINTAIN.md`、`tools/README.md`、`docs/USER_GUIDE.md`、`manifest.json`）：
  - `SKILL.md`「启动检查」全面切为 `--auto` 自动静默升级策略（升级后重新读取新版 `SKILL.md` 与 `standards/` 直接进入审图，明确一次会话仅开工前跑一次与关闭方式）；
  - 同步更新 `workflow/MAINTAIN.md`、`tools/README.md`、`docs/USER_GUIDE.md`（适用版本升至 v2.4.2）及三处版本号至 `2.4.2`。
- **口径变更 · 取消安装地址省/市检查并禁输出无效 R3 说明**（`standards/redlines.md`、`standards/scoring.md`、`output/report-schema.md`）：安装地址填清楼盘/具体地址即算齐全，不再检查省/市前缀、不扣 C1；R3 仅在展厅单判定，普通订单直接跳过，严禁在 `issues[]`、`scores[].note`、`manual[]` 或 `line` 中输出「未写省/市」「普通订单不判 R3」类说明。
- **口径变更 · 明确不检查视图说明文字相互重叠或压线**（`standards/scoring.md`、`standards/redlines.md`、`output/report-schema.md`）：立面图、结构图等视图内的说明文字/工艺标注相互重叠或压线不作为审图检查项，不得因此扣 E3/D3 分或写入 `issues[]`、`scores[].note`、`manual[]`。
- **清理对齐 · 彻底移除残余 `2026.11.24` 模板日期字段并收口 A1 与文档表述**（`tools/audit.py`、`standards/README.md`、`standards/scoring.md`、`output/report-schema.md`）：`facts.json.template` 移除已废弃的 `version_markers`/`version`/`required_version`，只保留 `frame_blocks`/`new_frame_block`/`using_new_frame`/`frame_state`/`verdict`/`rule` 并仅判断图框块名 `泛微图框-2026新`；A1 名称收口为「标准图框（`泛微图框-2026新`）」，`report-schema.md` 中 `policy_overrides[].clauses` 示例替换为 `["R9", "R16"]`。
- **回归测试扩充**（`tests/test_regression.py`）：新增 `update_skill --auto` 全分支与 `facts.json.template` 精简守门等 29 项断言，总计 **406/406 全部通过**。

## 2.4.1 — 2026-12-14

审图口径精简收口与一线实图痛点修复（有效红线 13 → 12 条，有效计分点 35 → 34 项，回归测试 **334 → 377 项**）：

- **口径变更 · E1 字高审核正式停用 & E 组权重重分配**（`tools/audit.py`、`tools/page_analysis.py`、`tools/validate_report.py`、`standards/scoring.md`、`standards/redlines.md`、`output/report-schema.md`）：取消标注/正文/表头字高 <60 审核，停用逐页小字告警；E 组 5 分重分配为 3 个整数权重有效项（**E2=1 / E3=2 / E4=2**），全表有效计分点调整为 **34 项**；`validate_report.py` 拦截误写入 `issues[]` 或 `scores[E].items` 的 `E1`。
- **口径变更 · R14 模板日期检查正式停用，图框收口为 R9 唯一口径**（`tools/audit.py`、`tools/validate_report.py`、`standards/redlines.md`、`standards/README.md`）：图框仅核对块名是否为 `泛微图框-2026新`（`frame_state`：`new`/`allowed` 通过、`old`/`none` 命中 R9）；动态 Filename FIELD 模板日期不再检查，R14 与 R8 同级禁止写入 `redlines[]` / `issues[]`（有效红线 12 条，可机检 7 条）。
- **口径变更 · `standards/overrides/` 白名单收口与平滑兼容**（`tools/overrides.py`、`standards/overrides/_template.json`、`standards/README.md`）：有效可覆盖白名单收口为 5 类 + 软指引（`R9`、`R13`、`R16`、`R6`、`R10` + `notes_for_reviewer`）；既有配置中保留已停用 `R14`/`E1` 时不报错阻断，平滑忽略并输出 `deprecated_rule` / `deprecated_only` warning，取消原 `r14_requires_r9` 强约束；`_template.json` 移除已停用项。
- **口径变更 · 图框右侧信息栏唯一审核区（几何 + 黑名单双重隔离）**（`tools/audit.py`、`tools/page_analysis.py`、`standards/redlines.md`）：明确图框只审核右侧信息栏（7 项右侧固定栏 + 右侧设计信息正文）；底部固定栏名行、底部工艺备注与左侧边框一律不审核、不采集、不污染 `door_evidence`。
- **口径变更 · 五金只核厂家/名称，取消缺规格提示**（`tools/audit.py`、`standards/redlines.md`、`standards/scoring.md`、`output/report-schema.md`）：`no_spec` 固定为空、`spec_tip` 置空，不再生成缺规格提示或人工复核五金规格项；客户自购（`external`）直接放行无提示。
- **口径变更 · 非柜体/花色表 A/B 两类完整词表与 R6+A2 双重豁免**（`tools/page_analysis.py`、`tools/visual_verify.py`、`standards/redlines.md`、`standards/scoring.md`）：扩展 `COVER_NAMES`（前缀/全名）与 `COVER_SUFFIXES`（花色表/材料表/五金表/汇总表/明细表/清单等结尾）两路词表，命中归为 `kind == "cover"`、豁免 R6 五项视图与 A2 留白过多，在 `view-integrity.md` 单列豁免节且 `visual_verify --auto` 自动跳过；同步修复纯文字 `title_block` 路径保留非柜体名称。
- **缺陷修复 · 视觉复核防串页裁切与白底近白实体反色**（`tools/visual_verify.py`）：导出整页与右侧信息栏 PNG 时严格按页框边界精确裁切防止跨页串图，并将白底纯白/近白 TrueColor 实体自动反色为深色，确保图纸文字清晰可读。
- **缺陷修复 · `check_env.py` `urls=None` 兼容修复**（`tools/check_env.py`）：修复 `vendor/vendor.json` 中 `urls` 为 `None` 或空值时误判 `autofetch_ready=True` 的边界问题。
- **回归与文档同步**（`tests/test_regression.py` 及全套 `standards/`/`output/`/`workflow/`/`docs/`/`SKILL.md`）：回归断言由 334 项扩充至 **377 项**（+43 项），同步全套规范与一线指南并统一升版至 `2.4.1`。

## 2.4.0 — 2026-12-14

Phase 2 里程碑升级：上线 `standards/overrides/` 局部口径覆盖全链路、一线文档与运行前环境体检，同步修复 lite 包打包遗漏：

- **新特性 · `standards/overrides/` 局部口径覆盖全链路**（`tools/overrides.py`、`tools/audit.py`、`tools/page_analysis.py`、`workflow/run_all.py`、`tools/validate_report.py`、`tools/build_html.py`、`standards/overrides/_template.json` 及全套 `standards/`/`output/`/`workflow/` 文档）：
  - 支持纯 JSON 覆盖规则（`schema: "dwg-audit/override/1"`），默认扫描 `standards/overrides/*.json` 并忽略 `_` 开头模板文件；目录不存在或 `--no-overrides` 时静默走主标准。
  - 实现 5 维 `scope`（`order_no`+100 / `customer`+40 / `project`+40 / `order_prefix`+20 / `cabinet_keywords`+10，跨维 AND / 同维 OR，严格仅读 `page >= 1` 非作废页与原始文件名）及特异性权重 > `priority` > `effective_from` > `id` 合并优先级。
  - 硬编码禁止覆盖三条铁律范围边界（原图区/作废页）、R1–R4、R15、评分权重与一票否决闸门；新增顶层键白名单防拼写 Fail-Open、`expires_at` 必填到期自动失效（Fail-Closed，>180 天发 `long_ttl_warning`）与重复 ID 全部拒载。
  - 保留 `raw_*` 双轨事实与 `active_overrides[]` / `override_diagnostics[]`；`report.json` 新增独立字段 `policy_overrides[]`（与视觉复核 `overrides[]` 严格隔离，遗漏时 `validate_report.py` 报 warning、`--strict` 阻断）；HTML 报告新增琥珀色「特批口径生效」徽标、独立「局部口径覆盖（特批放宽）说明」表格与文末过期命中提示条。
- **新增 · 面向设计部与审单部的一线文档**（`docs/USER_GUIDE.md`、`docs/FEEDBACK_TEMPLATE.md`）：提供 3 步出报告上手指南、高频退回自查与人工复核清单，以及标准化的误报/漏报反馈工单模板与 4 线运营分流机制。
- **修复与增强 · lite 包打包遗漏修复 + 启动前环境体检与一键安装提示**（`tools/package_skill.py`、`tools/check_env.py`、`workflow/run_all.py`、`tools/visual_verify.py`）：
  - `package_skill.py --no-vendor` 保留 `vendor/vendor.json`，使轻量包在首次运行时可真正按需自动下载 `cadcraft`（天正/浩辰图仍需本机 ODA 或完整包）。
  - 新增纯标准库脚本 `tools/check_env.py`（支持 `--check` / `--json` / `--install` / `--install --with-visual`），并接入 `run_all.py` 与 `visual_verify.py` 启动前自动体检：缺依赖时给出友好提示与一键安装命令，仅显式传 `--install` 时才执行安装。
- **回归测试基线大幅扩充**（`tests/test_regression.py`）：回归断言由 193 项扩充至 **334 项**（+141 项），全面覆盖 `overrides` 8 类全链路边界、顶层未知键拦截、lite 包打包守门与 `check_env` 依赖检查注入测试。

## 2.3.17 — 2026-12-14

Phase 1 · Wave 3 代码缺陷修复与口径收严（6 项）：

- **口径变更 · R13 订单编号格式从严**（`tools/audit.py`：`ORDER_RE`、`check_order_no`）：移除内部空格与全角/长短破折号（`－`/`—`/`–`）规整逻辑，并限定 ASCII 数字 `[0-9]{6}`；`ZD－123456`、`ZD - 123456`、`ZD 123456` 等非标准写法一律判错进入 `bad_pages` 且 `reason` 带出实填值；大小写仍不敏感，允许值本身的首尾空白。
- **缺陷修复 · 新图框「订单号」空页漏报**（`tools/audit.py`：`NEUTRAL_FIELDS`、`_is_order_field`、`check_order_no`、右侧信息栏补全）：将「订单号」与「订单编号」全面等价——纳入 `_is_label` 识别、直接调用 `check_order_no` 支持 `field="订单号"`（含冒号/空格等归一化形式）、右侧信息栏命中「订单号/订单编号」但留空时仍写入 `title_block` 参与逐页缺失判定。
- **缺陷修复 · 全零座机号占位符误报**（`tools/audit.py`：`PATTERNS["座机"]`、`PHONE_RE`、`_is_placeholder_contact`、`scan_contacts`）：去连字符后为 10–12 位全零的号码（如 `0000000000`、`00000000000`、`000000000000`、`000-00000000`、`0000-00000000`）视为占位符过滤，不进 `contact_hits`；真实座机（如 `021-58881234`、`0571-88886666`）照常命中。
- **口径变更 · 同页多面图名归一**（`tools/page_analysis.py`：`_strip_face_and_view_suffix`、`name_base`、`cab_key`）：支持 `橱柜A/B面`、`橱柜A、B面`、`橱柜A面+B面`、`衣帽间C面（含D面）`、`衣帽间A/B面立面图`、`橱柜A立面+B立面` 等同页多面组合写法与同柜的平面/立面图归一为同一检查单元，落实「同柜多面允许、跨柜同框不合并」；`鞋柜1` / `鞋柜2`（含带视图后缀或面号变体）等独立编号仍保持拆分不误并。
- **缺陷修复 · 跨类品牌五金被通用核心名放行**（`tools/audit.py`：`match_hw_item`）：将跨类品牌检测提前至产品核心名子串匹配（`product`）与字面覆盖率匹配（`partial`）之前，修复「铰链：希勒快装铰链」因命中「快装铰链」而被误判 `ok` 的漏报，现准确判 `state="mismatch"`、`match_by="cross_brand"`、`hit="希勒"`、`verdict="name_mismatch"`；已有合法品牌/核心名/部分匹配及 `hint`/`external`/`spec_only` 保持不变。
- **缺陷修复 · 页级 `side_ok` 对齐 `SECTION_SUBSTITUTES_SIDE` 开关**（`tools/page_analysis.py`）：页级与柜级 `side_ok` / `side_source` 均改为尊重 `SECTION_SUBSTITUTES_SIDE`（默认 `False` 时剖面图不计作 `side_ok`，设为 `True` 时才允许剖面代侧视），消除与 R6 判定口径的字段不一致。

## 2.3.16 — 2026-12-14

Phase 1 基线文档整顿：按《Phase 1 审图口径修订定稿单》一次性拉齐全部规则与流程文档，收口为单一真相源（`standards/`）：

- **口径变更 · R5 一框多柜边界明确**（`standards/redlines.md`、`standards/scoring.md`）：允许**同柜多面同页**（同一柜体/连续空间单元的不同墙面或朝向如 `A/B面`、`C面（含D面）`、`A立面+B立面` 展开在同一图框内，不判 R5、不扣 A2）；仅**跨柜同框未拆分**命中 R5；实体密度、`suspect_multi_cabinet: true` 等仅作人工/视觉复核线索，不得自动判 R5。
- **口径变更 · R6/R7 缺视图时 B 组不重复扣分**（`standards/scoring.md`、`standards/redlines.md`、`output/report-schema.md`）：必需视图缺失归 R6/R7 一票否决，B1–B5 只评已画出视图的表达质量；按有效样本集 `S_i` 算术平均（不适用与已因缺视图命中 R6/R7 的柜均不进分母，`|S_i| = 0` 按满分计并在 `scores[B].note` 说明原因；仅因缺视图命中 R6 时诊断分可能 ≥80，结论仍以红线为准判「不合格」）。三处文档表述逐字对齐，并同步更新 `output/report-schema.md` 示例分数与 `note`。
- **文档对齐 · R6 清理「剖面代侧视」与 `side_source` 旧口径残留**（`standards/redlines.md`、`workflow/WORKFLOW.md`）：删除残留的「剖面可代侧视」说明，明确判定一律看 `cabinets.json` 的 `required` / `missing` / `complete`，`side_ok` / `side_source` 仅为历史兼容字段、不参与 R6 判定。
- **文档对齐 · 无图纸名称页统一归入 `unassigned_pages`**（`standards/redlines.md`、`workflow/WORKFLOW.md`、`output/report-schema.md`）：清理已废弃的 `source: "fallback"` 与 `door_source`/`door_weak` 残留表述，无图纸名称页统一归入 `cabinets.json.unassigned_pages`（`judgeable: false`），缺图纸名称按 R13/C2 处置不重复判 R6，同步更新 `manual[]` 第 4 项。
- **文档对齐 · R16 示例替换**（`output/report-schema.md`）：原示例误用 `policy: "hint"` 的「拉手：古铜圆球拉手」作 R16 红线，替换为 strict 类真实不匹配示例（抽轨海福乐 / 铰链悍高跨类品牌），并注明 `hints` 与 `no_spec` 只能写 `issues[]`（`sev: "提示"`），不得写入 R16。
- **文档对齐 · 六组架构、35 个有效计分点、五金库溯源与 `overrides/` 状态**（`standards/README.md`、`standards/scoring.md`、`output/README.md`、`output/report-schema.md`、`SKILL.md`、`workflow/WORKFLOW.md`）：统一为六组架构（A–E 五组计分共 100 分，35 个有效计分点，原 37 条含 A3 停用与 F 组 1 项不计分）；A 组有效项数改为 3 并补合计行；说明五金库 `meta.source` 为本地简写副本名 `pm.xlsx` 及实际 `meta` 字段；`standards/overrides/` 如实标注「排期中 · 当前版本暂未生效」。
- **文档对齐 · 流程与维护文档滞后清理及 SSOT 收口**（`workflow/WORKFLOW.md`、`workflow/MAINTAIN.md`、`tools/README.md`、`samples/README.md`）：清理 `WORKFLOW.md` 中的 A3/R8/`weak` 作废级/`h ≤ 60` 等旧残留并把判定口径段收口为 `standards/` 单一真相源索引；`MAINTAIN.md` 与 `WORKFLOW.md` 去除 `example.com` 占位地址旧说法，补充 `publish_release.py` 发版流程及 `update_skill.py` 的 `--keep-backups` / `--no-clean` / `--clean-only`；修复 `tools/README.md` 被截断的脚本表格；`samples/README.md` 断言数改为以 `tests/test_regression.py` 实跑为准。

## 2.3.15 — 2026-12-13

修 2.3.14 的一个度量 bug：`cleanup` 的「释放空间」恒为 0 MB。

- 原因：`dir_size_mb()` 在 `shutil.rmtree()` **之后**才量，目录已空 → 恒 0。
- 修法：删之前先量，累积到 `cleanup.removed_mb`；打印改用该值（实测重装一次报「释放约 245.3 MB」，与两个 120MB 目录相符）。
- 回归同步：`test_update_cleanup` 增加 `removed_mb > 0` 断言。

## 2.3.14 — 2026-12-13

更新后**自动清理旧版本目录**，不再让 `skills/` 越堆越大。

- 新增 `cleanup_old_versions()`：扫描**同一父目录**下名字为 `<安装目录名>.bak-*` / `.old-*` / `.failed-*` 的目录，按 mtime 降序保留最近 N 份、其余删除。
  - 安全边界写成硬约束：不碰 `install_dir` 本身、不碰同级其他技能、不递归删父目录；只按固定前缀匹配，`dwg-audit-other` 这类同前缀目录不会被误删（有用例守着）。
  - 删除失败（Windows 上 exe 占用、只读）**不抛异常**——更新已经成功了，不能因为清理失败把结果改成失败；逐个记录到 `cleanup.failed` 并打印可手删的路径。
- `--update` 成功后默认自动清理（等价 `--keep-backups 0`）；`result` 里回 `cleanup` 明细与 `backup_removed: true`。
- 新增参数：`--keep-backups N`（保留最近 N 份）、`--no-clean`（排查时关闭）、`--clean-only`（不联网，只清理遗留目录，可随时手动跑）。
- **背景**：`replace_install_dir()` 每次升级先整目录备份成 `.bak-<版本>-<时间戳>`（回滚保险），成功后原本一直留着；`old-*` 靠 `rmtree(ignore_errors=True)` 删，Windows 上被占用时**静默失败**，残骸留在 `skills/` 下还会被 WorkBuddy 当成另一个技能扫描到。两次实际升级各留下一个 120MB 目录，故补此机制。
- **回归用例**：新增 `test_update_cleanup` 9 项（keep=1 保留最新、keep=0 全清、安装目录本身不删、同前缀目录不误删、删除无失败项、重复调用幂等），测试总数 **85 → 94**。

## 2.3.13 — 2026-12-13

修好 vendor 按需下载：**cadcraft 改由 GitHub Releases 托管，旧版临时托管链接弃用**。

- `vendor/vendor.json` 的 `urls` 改为 `https://github.com/lxj5820/dwg-audit/releases/download/vendor-cadcraft-0.8.0/cadcraft-cli.exe`。
  - 旧版临时托管链接（已失效，HTTP 502）已弃用并写进 note。
  - 新资产是**裸 exe**，因此删除 `archive` 解包配置块（原先是 zip 容器改名 .bin 绕 WAF，已不需要）。size/sha256 不变。
- **vendor 资产用独立 tag**（`vendor-cadcraft-<版本>`），不随技能版本漂移——每次发技能版本都要改 vendor.json 会形成循环依赖。
- `tools/publish_release.py` 新增 `--asset`（可重复）与 `--skip-manifest`：可单独发 vendor 资产 Release，不碰清单、不进版本比对。
- **实测**：在只有 `tools/fetch_vendor.py` + `vendor/vendor.json` 的最小夹具上（模拟 lite 包）跑 `fetch_vendor.py`，50.8MB 下载完成 → sha256 `e82db267…` 校验通过 → 落到 `~/.workbuddy/cache/dwg-audit/vendor/cadcraft/`。

## 2.3.12 — 2026-12-13

启用**云端更新**（GitHub Releases + 启动检查）：

- 新增 `tools/publish_release.py`：一条命令完成发版——读 `SKILL.md` 版本 → 建 Release（已存在则复用）→ 上传 zip 附件（同名已存在默认跳过，`--force` 先删后传）→ 算 sha256 → 回写仓库 `release/manifest.json`。凭据只从 `--token-file` / `$GITHUB_TOKEN` / `~/.workbuddy/github_token_dwg-audit.txt` 读取，不落盘、不打印。支持 `--dry-run` 与 `--manifest-only`。
- `manifest.json` 的 `update.manifest_url` 由占位地址改为真实清单地址（GitHub 仓库 `release/manifest.json`），并**打开 `check_on_start`**。
- `SKILL.md` 新增「启动检查」章节：开工前跑 `--check`；**有新版本只提示、不自动安装**；地址未配置/网络失败/脚本异常一律**静默跳过**，绝不打断审图；用户说「不要检查更新」时整轮跳过。
- `SKILL.md` 命令速查补 `update_skill.py --check` / `--update --yes` 两条。
- 先替身说明：`vendor/vendor.json` 里的 cadcraft 云端 URL 已失效（HTTP 502），二进制改为随包内置；待重新托管后再启用按需下载。

## 2.3.11 — 2026-12-12

合并两条分叉：把已装版本（`~/.workbuddy/skills/dwg-audit` 2.3.4）的 **vendor 按需下载机制** 并回本线，避免升级时丢特性：

- **并入 `tools/fetch_vendor.py`、`tools/publish_vendor.py`、`vendor/vendor.json`**：清单驱动的二进制补装，下载落 `<目标>.part` → sha256+size 双校验 → 原子替换，缓存命中直接复用（默认 `~/.workbuddy/cache/dwg-audit/vendor`）。
- **`dwg2dxf.find_cadcraft()` 恢复 autofetch 钩子**：本地找不到 cadcraft 时按 `vendor/vendor.json` 拉一次，失败不抛、交回上层回退 ODA；`DWG_AUDIT_NO_AUTOFETCH=1` 可关闭。
- **两种分发并存**：完整包仍内置二进制（不联网即可跑）；轻量包走按需下载。`tools/README.md` 新增「vendor 二进制：内置优先，缺失按需下载」一节说明。
- `vendor.json` **只登记 cadcraft**——ODA 无云端托管地址，需整目录内置或 `ODA_CONVERTER` 指向外部安装。这条限制写明在文档里，不臆造地址。

## 2.3.10 — 2026-12-12

修「问题标注框罩住整栏」：**标注定位从整块文字改为行级，并加尺寸护栏**（只影响标注框，判定结论不变）：

- **多行 MTEXT 行级外框**（`tools/audit.py` 新增 `_mtext_line_boxes`）：对多行 MTEXT 计算每行的 bbox，随文字记录为 `mt_lines`。
  - 行距按 AutoCAD 默认 `1.66 × 字高`；堆叠方向用「bbox 边 vs 行数×行距」比对判定，**兼容 90° 旋转**（竖排设计信息）。
  - 只在 `text is None` 的真实实体上生成，ATTDEF 的 tag 文本不参与，避免误拆。
- **标注端按行取框**：`auto_marks.match_line_box()`（锚点/引号两条落点路径都走）与 `markup_issues._line_box_of()`（手写 marks.json 路径）优先在该文字的行框里找锚点命中的那一行，命不中才退回整块。
  - 命中时 `via` 记为 `line`，便于排查。
- **尺寸护栏**（`markup_issues._too_big`）：出框前校验，单框面积 > 页面积 **6%** 或宽/高 > 页边 **35%** → 判定定位失败，**不画框**，并打印「第N页 xxx 的框过大（占页 X% / 宽 Y%），判定定位失败」。问题文字仍由 `build_html` 渲染到该页页脚，信息不丢。
- **实测事故链**（示例楼盘D ZD-100004）：设计信息为 11 行 MTEXT，块高 1075 = **17.9 倍字高**；锚点用整块 → 框 981×83 横跨信息栏，编号却指向「90°厚门铰链」。修复后该框退化为「铰链：DTC厚门铰链」那一行。
- **回归用例**：新增 `test_mtext_line_boxes` 11 项断言（11 行拆分、行高 ≤1.8 倍字高、锚点命中同一行、行框 <1/5 整块、标注框高 ≤2 倍字高且不横跨整栏、90° 旋转按 x 轴切行），测试总数 **73 → 85**。

## 2.3.9 — 2026-12-12

视图完整性检查重构：**从「按柜合并」升级为「按图纸名称立检查单元 + 跨页汇总 + 四类异常」**（判定结论可能变化）：

- **分组依据唯一化为「图纸名称」**：同一图纸名称的所有页（不论分散在几张图框）合并为一个检查单元；**取消按单页判**。
  - 无图纸名称的页不再单独成一个「柜」，改入 `cabinets.json.unassigned_pages` 并标 `judgeable: false` —— 此前它们会被 fallback 成「第N页」再报缺三项视图。
  - 图框外（原图区）的视图标题归入 `orphan_views`，属位置异常，不归任何单元。
- **跨页检索汇总**：新增 `view_hits()`，逐条记录视图标题的页码与坐标；单元级汇总为 `view_pages`（视图 → 页码列表），缺失判定基于汇总结果，不再假设视图同页。
- **新增四类异常识别**：
  | 类型 | 判据 | 分级 |
  |---|---|---|
  | 缺失 | 必需视图不在 `view_pages` | 命中 R6 |
  | 重复 | 同一视图出现在 ≥2 页 | 提示（多面出图正常，但须列页码） |
  | 命名不一致 | 单元内**基名**不同（剥视图后缀与 A面/B面 后仍不同） | 提示 |
  | 位置异常 | 标题落在页框外；或同页**同写法**标题重复 | 提示，附坐标 |
  - 反例已排除：同页「俯视图 + 上柜俯视图」是不同写法，不算重复；`橱柜A面图 / B面图 / 平面图` 基名相同，不算命名不一致，归为 `face_pages`（同一柜多面出图）。
  - 「图纸名称」栏值本身含「平面图/立面图」字样时（如「橱柜石材平面图」），收集视图标题时会排除该值，避免污染「多种写法」。
- **新增输出**：`view-integrity.json`（机读）+ `view-integrity.md`（人读，逐单元列「页 / 必需 / 已找到（带页码）/ 缺失 / 重复 / 多种写法 / 多面出图 / 异常」）；`run_all` 结束时直接打印同一份结论。
- `cabinets.json` 新增字段：`view_pages`、`duplicates`、`view_variants`、`naming_inconsistent`、`face_pages`、`anomalies`；顶层新增 `unassigned_pages`、`orphan_views`。
- **回归用例**：新增 `test_view_units_across_pages` 8 项断言（跨页命中记录、页框外标记、同页不同写法不算重复、基名归一、分组键合并、鞋柜1/2 不误并），测试总数 **65 → 73**。
- 实测（示例楼盘D ZD-100004）：单元1「橱柜石材平面图」缺侧视/剖面；单元2「橱柜平面图」合并第3–6页，缺剖面，立面图有 A/B/C/D 四种写法，属多面出图；第1页无图纸名称 → 归入未归属页。

## 2.3.8 — 2026-12-12

实图测试（示例楼盘D ZD-100004）暴露三处假阳性/假阴性，**判定结论会变**（该图 R2/R15/R16 从「命中」翻转为「通过」）：

- **作废页未排除出联系方式扫描**（`tools/audit.py`）：`contact_hits` 原先包含作废页，作废页上的客户电话会被判成 R2。现拆分为 `contact_hits`（仅未作废页，参与判定）与 `contact_hits_void`（作废页，只作记录）；`other_hits`（R1 门店信息）同样只扫未作废页。
- **作废页仍参与视图完整性判定**（`tools/page_analysis.py`）：作废页常没有图纸名称，会单独成为一个柜并报缺三项视图。现在 `page_analysis` 读取 `voids.json`，作废页不计视图；`cabinets[]` 新增 `judged_pages` / `void_pages`，整柜作废时 `judgeable: false`；页级新增 `cabinet_void`。
- **设计信息正文被误剔除**（`tools/audit.py` 的 `find_key_info`）：信息栏取字时曾用 `is_frame` 一刀切，把 layer 0 的「设计信息」MTEXT（含 `柜体：…` / `铰链：…`）当图内工艺标注丢掉，导致 **R15 假阴性（found=False）、R16 假阳性（no_items）**。现按「`栏名：值`」结构保留这类正文（`LABEL_LINE_RE`），无该结构的图内标注仍剔除。
- 实测对比（同一张图，修复前后）：R2 命中 → **通过**（作废页号码进 `contact_hits_void`）；柜体材料颜色 False → **True**；五金 `no_items` → **`ok`**（hints 1 / 缺规格 1）。
- **回归用例**：新增 `test_design_info_counts_as_title_block` 3 项断言（设计信息计入材料颜色与五金、无冒号的图内标注仍被剔除），测试总数 **62 → 65**。

## 2.3.7 — 2026-12-12

视图完整性（R6）判定口径重写，**行为有变更**（历史图纸的 R6 结论可能翻转）：

- **门图 ≡ 立面图**：`门图`/`门板图`/`门型图`/`立面门型图` 识别后直接归入 `立面图`，不再作为独立视图类型参与判定。
  - 旧逻辑里 `door` 与 `elevation` 是两个 key，`door` 仅用作「立面图代门图」的弱匹配提示；本次合并后 `door` 这一维度整体取消。
- **必需视图矩阵**（缺任一即判不完整）：
  | 柜体情形 | 必需 |
  |---|---|
  | 通用（无柜门） | 俯视图 + 立面图 + 侧视图（左或右） |
  | 带柜门 | 上述三项 **+ 结构图 + 剖面图** |
  | 橱柜（厨房/橱柜/厨柜） | 俯视图 + 立面图 + 侧视图 + 剖面图（**不要求结构图**） |
- **取消「剖面代侧视」**：剖面图单列为必需项，不再替代侧视。开关 `SECTION_SUBSTITUTES_SIDE = False`，改成 `True` 可退回旧口径。
- **「带柜门」的判定**：柜名或图内文字出现门类证据 → 有门；柜名命中无门构件（台面/护墙板/见光板/开放格…）→ 无门；两者都没有 → **按有门从严**并置 `door_assumed: true`，进 `manual[]` 要求人工确认。
- **`cabinets.json` 字段变更**：新增 `required`（该柜适用的必需视图）、`has_door`、`door_assumed`、`kitchen`；`has` 的键由 `top/structure/door/side` 改为 `top/elevation/structure/section/side`；**移除** `door_source` / `door_weak`。下游 `build_html.py`（页头徽标）、`visual_verify.py`（存疑页筛选）已同步。
- **视图词表扩充**：新增 `左侧视图`/`右侧视图`/`左视图`/`右视图`（都计入侧视图）、`顶视图`/`仰视图`（计入俯视）、`柜体图`/`内部结构图`（计入结构图）；`A立面图`/`A结构图` 这类带前缀图名照常识别。
- **B 组评分项改名**：B3「门图」→「立面图（含门图）」、B5「剖视/放大图」→「剖面图/放大图」；明确**该柜不要求的项按 100% 计**（如橱柜的结构图），不因「不适用」扣分。
- **回归用例**：新增 `test_view_integrity_rules` 19 项断言（门图归类、左右侧视、取消剖面代侧视的负向夹具、必需矩阵、逐项缺失、有门/无门/从严判定、橱柜识别），测试总数 43 → **62**。

## 2.3.6 — 2026-12-12

依据《泛微-制图模板》实测定标，R9/R14 由人工判升级为机检，**判定口径有变更**（详见各条）：

- **新增 `facts.json.template`**（`tools/audit.py`）：输出 `frame_blocks` / `frame_state`（new·old·none）/ `version_markers` / `version` / `required_version` / `verdict`。
  - 新图框块名常量 `NEW_FRAME_BLOCK = "泛微图框-2026新"`，要求版本常量 `REQUIRED_TPL_VERSION = "2026.11.24"`。
  - 版本标记取自图框块内 3 处 `泛微-制图模板 2026.11.24更新`（块内字高 1.5，随插入缩放进入 `texts[]`），用 `泛微-制图模板\s*(\d{4}.\d{1,2}.\d{1,2})` 提取。
  - 实测：模板文件 → `new` / `ok` / 2026.11.24；真实下单图纸（示例楼盘A ZD-100001）→ `old` / `旧图框`（块名 `图框-泛微-赵诚1`）。
- **R9 判据明确化**：只有 `frame_state == "new"` 通过；`old` 与 `none` 均命中。此前只写「未换泛微标准图框」，无块名依据，实际靠人工猜。
- **R14 模板版本 2026.8.17 → 2026.11.24**（口径变更）：模板已升版三个月，旧条文会让所有按新模板出的图被判「未用模板」。同时明确「旧图框无版本标记，先判 R9 再判 R14」。
- **R13 补栏名两版并存**：新图框写作 `订单号`、旧图框写作 `订单编号`，两者等价（`audit.py` 已有 `订单号 → 订单编号` 映射，本次只补文档）。
- **R15 补取值口径**：模板里**没有**「柜体材料颜色」这个栏名，底部实际是「柜体颜色 / 柜门颜色 / 收口·见光板颜色 / 柜体·柜门岔色」；R15 判的是语义项，别去图面找那五个字。
- **E1 字高边界修正**（口径变更）：文档原写 `h > 60` 合格、`h ≤ 60` 扣分，而 `audit.py` 实际是 `0 < h < 60` 才计入小字 —— 即 `h == 60` 合格。统一为 **`h ≥ 60` 合格**，`redlines.md` 与 `scoring.md` 同步。
- **新增「模板固定栏名」章节**（`redlines.md`）：列清 `图纸名称+地址`/`三视图尺寸`/`柜体颜色`/`柜门颜色`/`收口·见光板颜色`/`柜体·柜门岔色`/`五金` 不单独判分；新图框的 `备注：是/否三合一孔位朝外`（字高 5.0）留空不算缺项；确认两版图框都**没有「客户签字」栏**。
- **机检红线 6 条 → 8 条**（`standards/README.md`）：R9、R14 加入可直接给结论的名单。

## 2.3.5 — 2026-12-12

元数据与文档合规补齐，**不涉及任何判定逻辑或产物格式变更**（`facts.json` / `report.json` / HTML 与 2.3.4 完全一致）：

- **frontmatter 补全**：新增 `display_name`（深化图纸验收）、`display_name_en`、`author`、`category: office`、`description_zh`、`description_en`、`allowed-tools: Read, Write, Edit, Glob, Grep, Bash`；删除非规范字段 `agent_created`。
- **description 重写**：触发话术前置到第二句，补「不触发」边界（非 DWG/DXF 格式、纯绘图改图、仅转图片、与标准无关的 CAD 问答），避免误唤起；去掉绝对化表述。
- **新增 `requirements.txt`**：核心依赖 `ezdxf` / `olefile` / `Pillow`，`matplotlib` 注释为可选（仅视觉复核需要）；`SKILL.md` 安装命令改为 `pip install -r requirements.txt`。
- **报错文案补降级指引**（`tools/dwg2dxf.py`）：ODA 缺失时不再只报「ODA 未安装」，改为给出内置副本期望路径、整目录保留要求、`--engine cadcraft` 与 `ODA_CONVERTER` 两条替代路径。
- **样本空目录如实标注**（`samples/README.md`）：写明随包版不含脱敏图纸，日常回归靠 `tests/test_regression.py` 的 43 项合成断言。
- **`tools/lib/` 拍平到 `tools/`**：`paginate.py`、`themes.py` 上移一级，三处 `sys.path` 注入同步调整（`render_pages.py`、`build_html.py`、`tests/test_regression.py`），import 语句本身无需改动。目的：`--no-vendor` 轻量包不再因 `tools/lib/` 触发目录层级问题，将来若要单独分发轻量包可直接过闸门；`tools/README.md` 的共享模块说明同步更新。
- **删除孤儿目录** `workflow/variants/`（无代码与文档引用），以及 `output/templates/`、`standards/overrides/` 两个只有 `.gitkeep` 的预留空目录——两者均无代码引用，文档改为「需要时自行创建」。删除后 `--no-vendor` 轻量包不再有目录层级问题，可直接过上传闸门；完整包仅余 `vendor/` 内的层级（ODA 必须整目录保留，属既定取舍）。
- **更新机制安全边界写进文档**（`workflow/MAINTAIN.md`）：说明 `update_skill.py` 会覆盖自身目录，云端 manifest 地址即信任根，只可指向自有 HTTPS 托管；`manifest.json` 里 `update.manifest_url` 仍是 `example.com` 占位并已在 description 中明确标注（脚本会主动拒绝，不会误连）。

## 2.3.4 — 2026-12-12

分发形态与依赖完整性改造，**转换行为与判定口径不变**（`facts.json` / `report.json` / HTML 输出与 2.3.3 一致）：

- **ODA 转换器随包内置**（`vendor/odacvt/`）：补入 ODAFileConverter 27.1.0 完整目录（53 个文件 / 70MB，含 `platforms/`、`imageformats/`、`qt.conf` 与全部 `TD_*`/`Qt6*` 依赖）。
  - 此前 `SKILL.md` 与 `tools/dwg2dxf.py` 都宣告「`vendor/odacvt/` 回退」，但包内实际不存在该目录，天正/浩辰图只能靠外部安装兜底 —— 现 `find_oda()` 零配置即可命中内置副本。
  - 仍然保留 `ODA_CONVERTER` / `CADCRAFT_CLI` 环境变量覆盖，便于指向外部更新的版本。
- **打包改为裸根布局**（`tools/package_skill.py`）：`SKILL.md` 直接位于 zip 第一层，解压后任意目录名均可直接作为技能目录使用。
  - 新增 `--wrapped` 保留旧的 `dwg-audit/` 包装布局；输出文件名带 `-wrapped` 后缀以免与裸根包混淆。
  - `--no-vendor` 轻量包行为不变。
- **更新器兼容双布局**（`tools/update_skill.py`）：`validate_zip` 自动识别裸根/包装布局，两种都校验绝对路径、`..` 穿越、符号链接与 `SKILL.md` 存在性；`extract_zip` 对裸根包解压后归一为 `dwg-audit/` 目录，下游安装逻辑无需改动。
- **文档口径校正**：`SKILL.md` 依赖段如实写明两套引擎与「ODA 需整目录保留」；`workflow/MAINTAIN.md`、`workflow/WORKFLOW.md`、`tools/README.md` 的打包说明同步为裸根默认。
- **体积**：完整包解压后 120.7MB（cadcraft 53MB + ODA 70MB），zip 压缩后 51.6MB（2.3.3 为 24.5MB）。放弃平台提交形态，走内部/离线分发。

## 2.3.3 — 2026-12-03

全链路精度、体积与工程化升级（含行为变更说明）：

- **单文件 HTML 极速瘦身与交互升级**（`tools/build_html.py`）：
  - 每页仅内联 1 份基础矢量底图（`<svg class="dwg">`），主题切换走 CSS 规则，标注框作为 `<g class="dwg-mk">` 叠加层；叠加路径命令紧凑化与同属性 `<defs>`/`<use>` 去重，12 页真实样本由旧版估算 ~35.6MB 压至 **3.98MB**（降幅 ~89%）。
  - 新增「只看有问题页」筛选（快捷键 `F`）、`←`/`→` 键盘翻页，以及 `overrides[]` 视觉复核改判留痕小节；修复 4 处缺文件/缺目录崩溃并改为动态页脚引擎文案。
- **核心流水线提速与健壮性**（`workflow/run_all.py`、`tools/voids.py`、`tools/audit.py`、`tools/render_pages.py`、`tools/lib/paginate.py`）：
  - 保留完整 `facts.json` 不变，新增精简版 `facts_summary.json`（12 页样本 658KB → 31KB，压缩 95.3%）供 AI 审图优先读取。
  - `run_all.py` 进程内单次加载 DXF 供 `voids`/`audit` 复用（失败自动回退子进程），新增分步耗时汇总与 `--resume` 断点续跑；修复空模型空间 `min()` 报错。
  - `paginate.py` 锚点分页支持紧贴标准图框块裁切（1% 极窄边距），消除框外大片空白。
- **审图精度与防误判升级**（`tools/audit.py`、`tools/auto_marks.py`、`tools/markup_issues.py`、`tools/validate_report.py`、`tools/visual_verify.py`）：
  - 修复覆盖不足 50% 的弱重叠页被误当成作废页过滤的 Bug；新增右侧竖排信息栏专项配对（如 `泛微图框-2026新`）并跳过底部/边框固定模板文字。
  - 新增三视图柜体尺寸一致性检查（`view_dim_checks`，基于空间聚类与跨度覆盖率，以 `提示` 候选输出、不直接下红线结论）。
  - `auto_marks.py` / `markup_issues.py` 支持直接透传 `bbox`/`xy`/`marks[]`，禁止回退乱框固定模板文字，多处命中拆分为独立小框。
  - 新增 `tools/validate_report.py` 并在 `workflow/report.py` 自动接入；新增 `tools/visual_verify.py`（支持 `--auto` 与进程内 `run(doc, ...)` 复用）提供存疑页高清 PNG 视觉复核。
- **OLE `Ole10Native` 解包支持**（`tools/ole.py`）：
  - 新增 4 字节小端长度头剥离、裸 DIB 补 BMP 头与内嵌图片魔数扫描，12 页样本中 2 个 `Ole10Native` 嵌入图（`801×566`）由 0/2 提升至 2/2 全部成功导出。
- **自动化回归测试**（`tests/test_regression.py`）：
  - 新增基于 `ezdxf` 现场合成 DXF 的 43 项回归断言（空图、单页无标注、叉号作废页、右侧信息栏+三视图尺寸、校验器正反例）。

## 2.3.2 — 2026-11-25

纯提速，判定口径与产物不变。三份图纸全流水线（六步，单次实测）：

| 图纸 | 页数 | 改前 | 改后 | 提速 |
|---|---|---|---|---|
| 示例楼盘B 2-1-201（叉线密集） | 15 | 333.8s | 52.7s | 6.3× |
| 示例楼盘A 1-1-102 | 8 | 24.2s | 19.7s | 1.2× |
| 示例楼盘C 3-1-301 | 27 | 29.1s | 23.4s | 1.2× |

- **叉号配对改空间索引**（`tools/voids.py::_pair`）：原实现每条线段向后扫所有「长度相差 ≤18%」
  的线段，等长线一多就退化成 O(n²)——示例楼盘B 10.5 万条线段比较了 3.1 亿次，单步 225s。
  改为「长度分带 + 中点网格」：先全部登记，再按原顺序（从短到长）查更长的相邻线段，
  候选从 3.1 亿降到 29.5 万。另加 `_likely_x` 预筛（四个端点贴外接框的角、每条线两端一
  左一右一上一下），十字/丁字线对不再逐端点开方。配对语义与原实现逐条相同。225.5s → 10.5s。
- **块展开只复制线段**（`tools/voids.py::_explode`）：`virtual_entities()` 把块里每个实体
  deepcopy 一遍，而叉号检测拿到手就按类型丢掉。改用 `copy_strategy`：只复制 LINE /
  LWPOLYLINE，其余换成零长线；线段本身也不带 xdata / appdata（真实图纸的实体挂着动态块
  扩展数据，复制一个 ~60µs，精简后 ~4µs）。ezdxf 不带该参数时自动退回原生展开。
- **分页渲染多进程**（`tools/render_pages.py`）：包围盒按实体分块、逐页出图，都分给常驻
  子进程，默认 `min(4, CPU 数)`，主进程不再加载图纸。进程池起不来或子进程被杀时自动改串行。
  小于 2MB 的图直接串行（起进程比画图还慢）。`DWG_AUDIT_WORKERS=1|2` 可限进程数。
  峰值内存实测 1.2–1.4GB（每个子进程各持一份图纸；串行时只有一份），内存紧张的机器要限进程数。
- **分页不再重算块包围盒**（`tools/lib/paginate.py`）：`paginate()` 原来对每个 INSERT 用新缓存
  重算一遍包围盒，大图框块展开一次几十毫秒。新增 `inserts=` / `texts=` 入参，调用方把已算好
  的块包围盒和文字锚点传进来。示例楼盘A 8.6s → 7.0s，示例楼盘C 16.4s → 12.0s，示例楼盘B 97s → 31.6s。

回归：三份图纸的 `voids.json` / `facts.json` / `cabinets.json` / `pages_analysis.json` /
`ole_pages.json` / `pages.json` 全部逐字节一致；`DWG_AUDIT_WORKERS=1` 串行产物同样一致。
注意 **SVG 本身不能拿来做逐字节回归**：未改动的旧代码连跑两次，示例楼盘B 45 个 SVG 全都不同
（线型虚线起点的末位舍入在进程间抖动），属于 ezdxf 渲染的既有行为。新旧对比只看旧代码
运行间稳定的那些页——稳定页新旧逐字节一致，抖动页集合与「旧 vs 旧」完全重合。

没做、留作后续的：同一份 DXF 仍被渲染 / 叉号 / 要素抽取各解析一遍（单次解析可再省
readfile 的 3–6s）；`facts.json` 里 `texts` 占 58–68% 而判定直接取用的很少；单文件报告
每页内联 6 份 SVG 副本。


## 2.3.1 — 2026-11-22

示例楼盘B ZD-100002 暴露的嵌套块与分页问题，回归样本：示例楼盘B（33 页，5 页作废）。

- **collect_texts 改用块定义 + Matrix44**（`tools/audit.py`）：原用 `virtual_entities` 展开块，遇到
  嵌套块（U家柜体图框 → 图框-泛微-赵诚）带缩放时抛 `ACDB_BLOCKREPRESENTATION_DATA` 异常被
  `except: pass` 跳过，整段信息栏漏采（p8 只采到 23 条，实际 114 条）。改为遍历 `doc.blocks`
  + 矩阵累乘，坐标/字高正确换算到世界系，信息栏完整采到。
- **ADCIS 三维实体剥离 + UTF-8 识别**（`tools/dwg2dxf.py`）：新增 `_strip_acis()` 剥离
  REGION/BODY/3DSOLID（其 SAT 数据含非 ASCII 会让 ezdxf 的 crypt.decode 抛 UnicodeEncodeError）；
  normalize 增加「UTF-8 中文 + codepage ANSI_1252 → 改 ANSI_65001」分支（示例楼盘B型），与 `\U+`→GBK 并存。
- **页框重叠归页**（`tools/audit.py::page_of` + `tools/render_pages.py`）：图框紧挨导致页框重叠，
  原「取首个匹配」会把信息栏错归到相邻页（订单编号第7/32页误判）。改为「中心距离最近的页框」；
  render 同步改为每个实体只归一个页框，不再重复绘制。
- **归柜**（`tools/page_analysis.py`）：① 新增 `is_room_page()`，纯区域名（客餐厅/主卧…）或
  「区域名+平面图」判为户型平面布置页，不判四视图（原被当柜误报缺视图）；② `attr_title`/`tb_title`
  过滤「图纸名称」等栏名被当值的情况；③ `CAB_KWS` 补护墙板。

回归：order_no 全页通过（ZD-100002）、五金 ok、材料颜色 found、33 页信息栏采全、户型图页不误判、
作废 5 页（叉线与页框实测相交 0.13–0.16，bbox 覆盖 0.56–0.68）。


## 2.3.0 — 2026-11-21

一批「机检误判」的算法修复，回归样本：示例楼盘C ZD-100003（27 页，前 11 页作废）。

- **A1 中文转义统一解码**（`tools/dwg2dxf.py`）：新增 `_normalize_unicode()`，在转换出口把
  `\U+XXXX` 解码为 GBK 中文 + codepage 归一 `ANSI_936`。此前 cadcraft 转出的 DXF 中文是 `\U+` 字面，
  ezdxf 不解码 → 渲染满屏 `\U+`、信息栏配对 0 项、视图识别 0 项。注意不能用 `ezdxf.saveas()`
  （强制 codepage 回 ANSI_1252），必须文本级重写。副产品：SVG 体积明显缩小（真字形替代长转义串）。
- **A2 信息栏配对**（`tools/audit.py::_pair_one_page`）：① 新增 `_is_craft_note()` 剔除图内工艺说明
  （「阳角做海棠角工艺」含「工艺」被 `_is_label` 误当栏名，抢配订单编号）；② 配对阈值由固定像素
  改为按该页栏名中位字高归一化，避免不同缩放图框下漏配 / 跨栏抢配。修复「第18页订单编号漏配」。
- **A3 五金判定**（`tools/audit.py`）：① `parse_hw_items` 用 `_is_bare_label()` 剔除无冒号独立成行的
  栏名（「抽轨类型」「门板拉手」曾被当五金值）；② `find_key_info` 只取 `is_frame` 的图框信息栏文字，
  图内标注不再污染；③ main 读 `voids.json`，把作废页从 `title_block` / `key_info` 滤掉。
  五金 verdict 由误报 `name_mismatch` → `ok`。
- **A4 归柜**（`tools/page_analysis.py`）：① `VIEW_MAP` 补「柜体图→结构图」；② `cab_key` 归一化前剥视图
  类型后缀（门板图/柜体图/平面图…），同柜跨页正确合并；③ 新增**优先读图框块属性里的「图纸名称」**
  （按图框 bbox 落页码），替代不可靠的坐标配对；④ tb_title 精确匹配「图纸名称」栏并做值校验，
  `CAB_KWS` 补「护墙板」。归柜由「全部判缺 + 错并地址长串」→ 逐柜正确命名、跨页正确合并。
- **B1 OLE 幂等**（`tools/ole.py::extract`）：本次抽到 0 个且已有非空 manifest 时跳过覆盖，
  重跑不再清空已抽好的嵌入对象。

回归结果：order_no 全 16 页通过、五金 ok、材料颜色 found、作废页正确排除、渲染中文正常、归柜正确。


## 2.2.3 — 2026-11-21

修一类「臆造栏位」的误判：泛微标准图框的签字栏只有「制图」「审核」，**没有「客户签字」栏**。
此前按 C15「制图/审核/客户签字」字面，把「客户确认签字栏为空」当成缺陷扣分、写进 issues。

- `standards/scoring.md`：C15 改名「制图/审核签字」，只判制图、审核是否署名，齐全即满分
- `standards/scoring.md` / `standards/redlines.md` 判定要点新增通用规则——
  **栏位不存在 ≠ 栏位为空**：只对信息栏实际存在的栏位判定，判「为空/缺失」前先用 `texts` 确认栏名真实存在
- `output/report-schema.md`：示例 evidence 去掉「客户确认签字」，并注明「只写模板实际存在的栏位」

教训：判据栏位要对得上模板，图框里没有的区域，不能当成「没填」。


## 2.2.2 — 2026-11-21

预览字体不再一律替换成黑体。

2.2.1 及更早的 `render_pages.py` 把**所有**文字样式（`sub.styles` 全表）改成 `simhei.ttf` 并清空 bigfont。
原因是原图大量用 SHX（txt.shx / dim.shx / superos.shx + hzdx.shx），矢量后端没有 SHX 字形会画成方框。
副作用是报告里整张图都变成黑体，与 AutoCAD 里看到的宋体/仿宋不一致，容易被当成「图纸字体被改」。

- 新增 `_pick_font()`：**只替换 SHX 与空字体**；本来就是 TTF 的样式（SimSun / 仿宋 / 雅黑 / 黑体 / 楷体）
  保留原名，fonts 目录里找不到对应文件才退回黑体
- bigfont 仍然一律清空（SHX 大字体后端不支持）
- 判定不受影响：红线和打分读文字内容、字高、图层、坐标，不读字形


## 2.2.1 — 2026-11-21

修一个会导致整批判定作废的缺陷：**叉号画成块时完全检不到**。

`tools/voids.py` 原来只扫 modelspace 的 LINE / LWPOLYLINE。实测 示例楼盘C ZD-100003 把
「矩形 + 两对角线」做成符号块 `YQ0305092765`，插入时 x/y 非等比缩放 1566.4 / 290.1，
一个叉盖住 11 张图框；旧的 detect() 检出 0 个 strong，于是这 11 张被当成正常图纸判定，
多出 3 条误判红线（R1 经销版抬头 / R9 未换图框 / R13 无订单编号）。

- `detect()` 改为通过 `_iter_flat()` 先把 INSERT 展平成虚拟实体再配对，嵌套块递归展开（深度 6、条数上限 20 万，防爆炸块拖死）
- `_seg_of()` 坐标统一转 `float`，`pages[].void` 转 `bool`：块虚拟实体带 numpy 标量，否则 `json.dump` 直接抛 `TypeError: Object of type bool is not JSON serializable`
- 回归：示例楼盘A ZD-100001 仍检出 1 个 strong（第1–4页 100%），未引入新的整页作废

教训：**叉号是图形，不是实体类型**。只要漏一种画法，后面所有红线、打分、结论全部跑偏。

## 2.2.0 — 2026-11-20

报告呈现调整 + 判据收敛 + 分页与 OLE 的两个硬缺陷修复。

### 报告呈现

- **页码从复核页开始**：分页图纸只列复核页、序号从 1 连续编；页头保留灰色小字「原第 N 页」，
  便于和报告正文的证据页码对照（不重排会导致「第 3 页」全部错位）。
- **图纸下方只展示问题项**：放行、通过、四视图齐备、制图栏署名这类绿色标签不再渲染；
  没有问题的页不渲染这块容器。
- **移除「需人工复核」章节**：不再输出 `manual[]`。
- 顶部栏统计项改为**一律读当前 `facts.json`**（`report.json` 里的是判定时快照，重跑后全过期）；
  版本码补上对应名称（`AC1027 (AutoCAD 2013)`）；新增**生成时间**；页数标「复核 N」。

### 判据收敛

- **R8 停用**：无法可靠识别「哪一块是客户原图」——`page == 0` 只是按图框外推，
  遇到原图与出图同框就失效。叉号（`voids.json`）只用于划定不复核范围，不再判 R8。
- **A3 停用**：与 R8 同一件事的评分项，5 分按 10:8:7 还给 A1/A2/A4（A 组仍 25 分）。
  旧报告自动折算，实测 67 → 69.6。
- 红线计数 14 → **13 条生效**，相关文档同步。

### 分页漏页修复（8 页只识别出 7 页）

同一张图里 **7 页图框被炸成线条、1 页仍是图框块**（`图框-泛微-赵诚1`，11880×8400），
两条分页路径各看到一半：

- 块路径要求「同名块 ≥2 个」→ 单块被忽略。改为把尺寸合规的孤块也收作候选，
  与同名块结果合并去重。
- 图层聚类只按 x 间隙合并 → 上下两排 x 区间重叠会粘成一组，宽高超限后整组丢弃。
  改为**先按 y 分行、再在行内按 x 聚类**。

实测锚点 `block:*U56+loose`，7 → 8 页。

### 问题自动标到图上

原来标注要手写 `marks.json`（按页给 anchor 或 bbox），实际没人愿意写。

- 新增 `tools/auto_marks.py`：从 `report.json` 的 `issues[]` 反推图面位置，生成 `marks.json`。
  锚点优先级：issue 自带 `anchor` → `problem` 里引号包住的值（就是错的那个值）→ 手机号 →
  条款对应的栏名（R13→订单编号、C15→柜体…）→ 信息栏兜底栏名（制图/审核/日期）。
- **挑「匹配次数最少」的候选**：锚点会被做子串匹配并取并集，「厨房」这种通用词出现多次，
  框会横贯整页；宁可要一个只出现一次的栏名。
- 回传**图上原文**而非候选词：本模块按去空格宽松匹配，画框那边按原文精确匹配，
  回传「制图」会匹配不上「制 图」。
- 挑不到锚点就不标，不猜坐标；已停用判据（R8）与空图框误判也不标。
- 新增 `workflow/report.py`：`auto_marks → markup_issues → build_html` 一条命令。
  默认跳过打叉作废页（`--with-void` 可标）。
- 实测：9 条问题 → 18 处标注、4 页、0 警告；框贴合「客户甲 13800000001」「99999999」
  「示例楼盘A 1-1-102」等原文。

### 标注框改用 ezdxf 精确外框

宽度靠字高估算是权宜之计，永远有误差。现在采集时直接用 `ezdxf.bbox.extents()`
算每条文字的精确外框（含字形宽度、对齐、旋转），写进 `facts.texts[].bbox`，386/386 全有值。

**踩到的坑**：ezdxf 返回的 bbox **高度包含行距与字体度量**——实测 h=100 的文字，
bbox 高 294.8（3 倍）。直接拿来画框会撑高 3 倍，看起来像"框跑到文字上方"。
现在宽度用 bbox、高度回到字高（围绕 bbox 中心取 1.24 倍）。

**编号圆圈**：信息栏的框都很窄，圆圈放上/右/内都会压住值。改为**贴框左侧、垂直居中**，
落在灰色栏名（「客户姓名」「订单编号」）上，值本身完整可见。

### 标注框位置修正 + 页脚序号

用户反馈「框位置偏移」「两个问题点重复」「标签前加序号就好」。

- **框偏宽**：宽度按 `字符数 × 0.85×字高` 一刀切，中英混排高估近一半（「客户甲 13800000001」
  实际约 1746mm 被算成 2550mm），框右缘溢出信息栏。改为按字符类型算：CJK 1.0×字高、
  数字/字母 0.58、空格 0.35；`pad` 由 28 → 10。
- **框偏位**：`facts.json` 只存了插入点，**丢了对齐方式**。信息栏的值多为水平居中（`halign=1`）
  或 `middle`（`halign=4`），`x` 是中心而不是左端，按左端算会整体右偏半个字宽。
  现在 `audit.py:align_of()` 采集 `halign/valign`（MTEXT 折成同一套语义），
  `markup_issues.py:_anchor_to_corner()` 按对齐换算出左上角。
- **重复框**：R2（客户号码）与 C1（客户姓名）指向信息栏同一行，两个框叠在一起。
  去重条件由「重叠率 >55%」扩到「**同一行**」（垂直中心差 < 0.75 倍框高），每页去 1 个。
- **页脚序号**：标签改用 `pages_analysis[].marked_issues` 渲染，前缀 ①②③ 与图上圆圈一一对应，
  悬停显示修改建议（`title` 属性）。下方「本页问题点」卡片整块移除。
- 实测：18 处标注 → 去重后 15 处，4 页；报告页脚「① 客户姓名栏… ② 第1–7页填「99999999」…」。

### 图纸缩放拖拽手感

原来只有一条硬钳制（`Math.min/max`），拖到边界硬停、松手不回位，放大后能拖出大片空白，
手感像"图片被拖走了"。

- **越界阻尼**：拖过头只走 10%，几乎拖不出去，但手指有阻力反馈。
- **松手回弹**：190ms ease-out 回到边界内（`settle()`），不会停在越界位置。
- **复位有过渡**：`reset()` 用 0.2s ease-out，不再瞬移。
- **防原生拖拽**：`pointerdown` / `pointermove` 都 `preventDefault()`，避免浏览器把图拖成幽灵。
- **边界兜底**：`ResizeObserver` 监听 stage 尺寸（SVG 常已加载完、`load` 不触发），
  尺寸确定后重新校正，不会出现"初始没钳住"的空档。
- **合成层优化**：`translate3d` + `will-change:transform` + `backface-visibility:hidden`，拖拽更跟手。
- 放大后 `touch-action:none`，触屏拖拽不再被页面滚动抢走。

### 全局问题分发到页脚

分页图纸每页下方只显示 `pages_analysis` 里的告警（含手机号、字高），而订单编号、图纸名称
这类问题记在全局 `issues[]` 里，页面上看不到。

- `build_html.py` 按 `issues[].where` / `problem` 里的页码（支持「第1–7页」「第1、3页」）
  把问题分发到对应页，插在页脚最前面（`report.json` 的 issues 已按严重度排序）。
- 标签文案取 `redlines[].name`（如「R13 信息栏订单编号格式不符」），取不到才截 `problem` 前 42 字。
- 实测：第 1–3 页页脚显示「R13 订单编号格式不符 / C2 图纸名称统一 / 含手机号」，
  第 4 页（原第 8 页）只有字高 —— 因为该页订单号是对的。

### 订单编号：红线，逐页判，格式零宽容

订单编号本来就是 R13 的一部分，但之前只给一个汇总值（`values: ["99999999","ZD-100001"]`），
说不清哪几页错、错成什么。现在改为逐页：

- `audit.py:check_order_no()` 输出 `per_page`（页号 → 值 + 是否合规）、`bad_pages`、`good_pages`，
  `reason` 直接写成「第1–7页填「99999999」；只认 ZD-XXXXXX 或 BJ-XXXXXX（前缀 + 6 位数字）」。
- 格式只认 `ZD-` / `BJ-` + 6 位数字，其余一律不合格。正则 `^(?:ZD|BJ)-\d{6}$` 严格锚定，
  15 个用例验证：`ZD-1000`（4 位）、`ZD100001`（缺连字符）、`BJ-1234567`（7 位）、
  `ZD-100001-1`（多后缀）、`ZD 100001`（空格）、全角字符、`99999999` 全部拒绝。
- `redlines.md` 补错误写法对照表，写明「逐页判定，不是整单判一次」「有一页错就是命中」。
- `report-schema.md`：evidence 直接抄 `order_no.reason`，`pages` 用 `bad_pages` 范围。

实测本样本：第 1–7 页填 `99999999`、第 8 页 `ZD-100001` 正确 → 命中 R13。

### 作废只有整页，没有局部

业务上不存在「局部作废」——客户的作废动作就是整页叉掉，页内小叉（柜门对角线、板材标记）
不是作废语义。原来分三级 `strong / weak / noise`，`weak` 会输出「#4 局部作废 · 第 8 页 580×780mm」
这种不存在的结论。

- `voids.py` 改为两级：`strong`（覆盖某页 ≥50%，整页作废）/ `noise`（其余，忽略）。
  实测从「1 整页 + 2 局部」变成「1 整页 + 19 忽略」，第 8 页那个 580×780 的小叉回到 noise。
- `redlines.md`：删掉 `weak` 行，补「一个叉覆盖多页时每页都整页作废」；
  明确写「不要自行发明局部作废」。
- `build_html.py`：不复核卡片只渲染 `strong`，文案固定「整页作废」。
- **顺带修**：`issues[]` 里带 `clause: "二 / R8"` 的整改项之前没被过滤（只过滤了 `redlines[]`），
  报告里还留着「客户原图保留但未叉」那一行。现在按 `clause` 一并剔除，问题 10 → 9 条。

### OLE 判定进入数据层

- `page_analysis.py` 读 `ole/manifest.json`，按 bbox 中心点把每个嵌入对象归属到页，
  写进 `pages_analysis[].ole_count`（实测第 3 页 1 个、第 5/6 页各 3 个）。
- `scoring.md`：`ole_count > 0` 的页不判空图框、不据此扣 A2；`ole_count == 0` 且只有
  图框＋信息栏才是真空页。`WORKFLOW.md`、`report-schema.md` 同步。
- 渲染层的兜底过滤保留，双保险。

### 其它修正

- **R8 仍显示**：过滤读 `code` 字段，而 `report.json` 用 `id`，现在两个都认。
- 红线数与摘要句按过滤后条数重算，「原图未叉」「空图框」等过时措辞一并清理。

## 2.1.0 — 2026-11-20

新增「打叉作废区域」检测：被叉覆盖的内容不复核，并在报告末尾单独列出。

### 新增

- `tools/voids.py`：判定图上的叉号 `☒`。判的是**形状**——两条线段长度相近、中点重合、
  四个端点构成矩形且各连一组对角；不设长度门槛、不设角度门槛（扁长矩形的叉夹角只有 20°，
  正方形是 90°，拿角度卡必然漏判）。
- 按**叉盖住了什么**分三级，而不是按尺寸筛：
  - `strong`（与某页框重叠 ≥50%）→ 整页作废，该页所有内容不判
  - `weak`（落在页内但 <50%）→ 局部作废，只跳过该块内容
  - `noise`（不在任何页框内）→ 图形里的斜线（家具符号），忽略不报
- **不复核的页从「分页图纸」里移出**，统一在文末「不复核区域」显示——已经声明作废的图
  不该和真正要审的页混在一起。页号沿用原编号，不重排（否则会和报告正文的「第 N 页」对不上）。
  分页图纸标题旁给红字提示「第 1–4 页打叉作废，已移至文末」。
- 「不复核区域」章节：每个作废页一张缩略图 + 斜纹遮罩 + 「第 N 页 · 不复核」标签；
  同一个叉覆盖多页时，尺寸/图层/占比只在第一张写一次。
- 已被整页作废覆盖的页，局部作废不再重复出卡。
- 作废页里的 OLE 嵌入图**照常显示**（叠在缩略图上）：页不判，但图不能凭空消失，
  否则审图人不知道被叉掉的那块原本是什么。
- R8（客户原图是否画叉）从「需人工」升级为「可」：`voids.json` 给证据。

### 验证

示例楼盘A ZD-100001（42.7MB）：

- 检出 1 处整页作废（50410×19385mm，占全图 61%，覆盖第 1–4 页，覆盖率 100%）
- 检出 2 处局部作废（580×780mm，分别在第 3、4 页）
- 17 处「家具内」图层的 X 形符号被判 `noise` 忽略——它们不在任何页框内
- 报告底部目检：3 张卡片缩略图正常，遮罩与文字正确

### 分页漏页修正（8 页只识别出 7 页）

同一张图里 **7 页的图框被炸成了线条、1 页仍是图框块**（`图框-泛微-赵诚1`），
两条分页路径各自只能看到一半，于是漏掉块版式的那页：

- 块路径要求「同名块 ≥2 个」才成立，单块被忽略 → 改为把尺寸合规的孤块
  （宽 8000–20000、高 6000–15000）也收作候选，与同名块结果合并去重。
- 图层聚类原本**只按 x 间隙合并**，上下两排的 x 区间常常重叠，会被粘成一组、
  宽高超限后整组丢弃 → 改为**先按 y 分行、再在行内按 x 聚类**。

实测：`block:*U56+loose`，7 → 8 页；第 8 页 541 个实体、4 个视图、20 处小字。

### 踩坑修正

- 最初用「线长 > 8000 + 夹角 > 55°」筛，扁长矩形的叉夹角只有 42°，直接漏判。
  改成纯形态判定后不再依赖尺寸与角度。
- 单文件模式下新增的缩略图 src 也是 IMG 表 key，JS 改为统一处理所有 `img`
  （原先只处理 `.stage img.ole`，导致不复核卡片图不显示）。

## 2.0.0 — 2026-11-20

**判据与 1.3.1 完全一致**，只换采集与出图：OLE 嵌入对象不再被丢弃。

独立成 `dwg-audit`，与 `dwg-acceptance` 1.3.x 并存，可对同一份图跑两条链做字段级对照。

### 新增

- `ole.py`：流式扫 `OLE2FRAME`/`OLEFRAME` → 拼接 `310` 分块 → 剥离 128 字节 ACAD 头 → CFB → 取预览流 → PNG。
  按 `CONTENTS`（位图）/ `\x03OlePres000`（元文件）/ `\x01Ole10Native`（打包原件）三级降级，
  同内容 OLE 按 SHA1 去重，单条失败不阻断流水线。
- `ole_overlay.py`：按 `10/20`、`11/21` 角点算出每个嵌入对象在页面内的**百分比矩形**，写 `ole_pages.json`；
  重叠 ≥50% 判归属，页外对象另列。位图**不塞进 SVG**，由报告层用绝对定位 `<img>` 叠上去。
- `build_html.py --single`：产出**自包含单文件 HTML**——矢量图与位图全部 data URI 内联，
  发给别人不用带 `img/`、`ole/` 目录。同一张图只编码一次（IMG 表 + img 只存 key），
  否则 src 与 data-* 属性会把同一份 base64 存两三遍。
- `run_all.py` 增加第 5 步 OLE 位置计算；DXF 直投也走「先抽后剥」（此前 `copyfile` 跳过剥离，
  42.7MB 原样进 ezdxf）。
- `dwg2dxf.py` 新增 `--keep-ole`（不剥离）、`--lighten-only`（仅剥离，供 DXF 输入）。

### 修正

- **报告里 OLE 区域永远是空白**：1.3.x 剥掉 `OLE2FRAME` 后既不留图也不标记，
  审图人不知道那里本来有内容。实测样本 11 个 OLE 全是产品实拍/厨房效果图。

### 验证

示例楼盘A 1-1-102 橱柜图（42.7MB，11 个 OLE）全流水线：

- 抽取 11/11 成功；`42.7MB → 2.9MB`（剥离后），原件与 11 个 `.bin` 均保留
- 位置计算 7 处：第 3 页 1 个、第 5 页 3 个、第 6 页 3 个；页外 4 个（原图区/图外）
- 位图与 bbox 宽高比误差 0.05%–0.23%（`preserveAspectRatio="none"` 拉伸无畸变）
- 单文件 HTML **11.0MB / 28 张图内联**；多文件模式 HTML 仅 30KB + 外链资源
- Edge 无头截图目检：第 5 页厨房效果图（52.7%×64.8% 区域）+ 两张产品实拍，位置正确

### 踩坑修正

- SVG 作为 `<img>` 载入时处于静态图像模式，内部 `<image href="data:...">` 会被 Chromium 静默丢弃
  （PNG/JPEG 均如此）。最初把位图 base64 塞进 SVG，报告里那几页整块变黑且无报错。
  改为 HTML 层绝对定位叠加。
- 单文件脚本块内再套 `<script>` 会让解析器提前收尾，整段 JS 变语法错误：首屏正常、图片全不显示。

### 结构重组（完整技能包）

从「脚本目录 + 一堆 references」改成四层职责分区，判据与实现彻底分开：

```
tools/     执行脚本（含 lib/ 共享模块）
workflow/  流程编排 + WORKFLOW.md + MAINTAIN.md
standards/ 审图标准（红线/打分/五金库）+ overrides/ 预留
output/    输出标准（report-schema + 主题）+ templates/ 预留
vendor/    cadcraft-cli 0.8.0（51MB）+ ODA（80MB），内置
samples/   回归样本（预留）
```

- 转换器内置并**优先于**外部检出：`find_cadcraft()` 搜索顺序改为内置 vendor → `CADVIEWER_HOME` → cad-drawing 指针 → PATH。此前会被 `~/.workbuddy/cache/cad-drawing/project.txt` 抢在前面，装到别的机器上就跑不起来。
- 删掉 portable 包里的 `cadcraft.exe`（GUI 主程序，75MB，本 skill 从不调用），cadcraft 目录从 123MB 降到 51MB。
- `paginate.py` / `themes.py` 移入 `tools/lib/`，`render_pages.py` 的 `sys.path` 同步调整。
- 全包 **132MB**，装完即跑，不需要下载任何东西、不设环境变量。

## 1.3.1 — 2026-11-20

两处正则误判修正，均来自实图回归（示例楼盘A 1-1-102 橱柜图）。

### 修正

- **R15 材料颜色误判为缺失**：泛微模板把配色分组写成「柜体（橙）：新悦胡桃 多层」，`MATERIAL_RE` 只认「柜体：」，导致明明写了材料色却判 `found: false`。现在允许「柜体（…）：」这类括注写法。
- **R16 把客户自备判成名称不一致**：图内写「碗篮自备」，`EXT_SUPPLY` 只认「客户自备/甲供」全称，`碗篮自备` 被判 `mismatch` 命中红线。现在「自备」亦按 external 处理，不参与名称核对。

### 验证

同一份图纸修正前后对比：`柜体材料颜色` 由 `found:false` 变为 `found:true`（证据「柜体（橙）：新悦胡桃 多层」）；五金 `verdict` 由 `name_mismatch` 变为 `ok`，`碗篮自备` 归入 `external`。

## 1.3.0 — 2026-11-20

DWG 转换层接入 cadcraft（开源），并自动剥离 OLE 负载。**判据与报告口径不变**，1.2.0 的结论可直接对比。

### 新增

- `dwg2dxf.py` 支持双引擎与 `--engine auto|cadcraft|oda`：
  - `auto`（默认）优先 cadcraft，检出天正/浩辰痕迹（`_TCH_`、`$TCH`、`$TwtSys$`、`IAEC_`、`AEC_WALL`）时自动改用 ODA 重转，避免自定义对象被静默丢弃。
  - cadcraft 可用 `CADCRAFT_CLI`、`CADVIEWER_HOME`、`cad-drawing` 技能的 `project.txt` 指针或 PATH 定位。
- 转换后自动剥离 `OLE2FRAME` / `OLEFRAME`：实测 42.7MB → 3.0MB，原件留 `raw/<图名>.dxf`。
- `run_all.py` 新增 `--engine` 透传，并按源文件名精确选 DXF（不再靠排序取第一个）。

### 验证

同一份 11MB 橱柜深化图，两引擎各跑一遍全流水线：

| 项 | cadcraft | ODA |
|---|---|---|
| 实体 / 文字 | 1671 / 127 | 1671 / 127 |
| ATTDEF / ATTRIB | 8 / 16 | 8 / 16 |
| `contact_hits` 集合 | 完全一致（两向差集为空） | 完全一致 |
| `order_no` / `key_info` / `cabinets.json` / `pages_analysis.json` | 完全一致 | 完全一致 |
| 耗时 | 15.9s | 19s |

差异仅限 `contact_hits`、`block_inserts` 的列表顺序，以及 `scope.original_samples` 的抽样顺序。

### 已知限制

- cadcraft 的 SVG 导出不具备按窗口裁剪能力（`--window` 只改 viewBox，仍输出全量 129MB，且文字全部转 path），因此**出图层仍用 ezdxf**，未替换。

## 1.2.0 — 2026-11-18

新增云端更新能力，判据与报告口径保持 1.1.0 不变。

### 新增

- 根目录 `manifest.json`：记录本地版本、更新时间、云端清单地址模板和保留文件配置。
- `tools/update_skill.py`：
  - `--check` 检查云端版本，`--update --yes` 执行更新，支持 `--manifest-url` 与 `DWG_ACCEPTANCE_MANIFEST_URL`。
  - 下载 zip 后强制校验 SHA256；缺哈希时拒绝更新（`--allow-no-sha256` 可显式跳过）。
  - 校验 zip 根目录必须为 `dwg-acceptance/`、包含 `SKILL.md`，拒绝绝对路径、`..` 穿越和符号链接。
  - 更新前整份备份到同级 `dwg-acceptance.bak-<版本>-<时间戳>`；替换后复核版本，失败自动回滚。
  - 保留 `_user_meta.json` 等本地配置，不改变 skill 安装路径。
- `SKILL.md` 新增「更新与版本检查」章节：云端 manifest 格式、部署步骤、本地配置、安全机制与发版顺序。

### 使用方式

```bash
python tools/update_skill.py --check
python tools/update_skill.py --update --yes
```

云端 manifest 示例见 `SKILL.md`。示例中的 `example.com` 为占位地址，部署前必须替换。

### 兼容性

- 默认不联网、不自动更新；只有显式运行更新脚本才会访问云端。
- 本地 `version` 与 `SKILL.md` frontmatter 不一致时以 `SKILL.md` 为准。
- 现有判定、脚本输入输出与报告结构无变化。

## 1.1.0 — 2026-11-18

判据口径、五金数据、报告呈现三块一起升级。

### 判据

- **R2 联系方式**：制图/绘图栏允许署我方设计师姓名 + 电话，不判红、不扣分；
  同一号码写在「电话」栏也放行（`drawing_phones`）；「设计师」栏署名与同页制图栏为同一人时放行。
- **R6 四视图**：改为**按柜判**，以信息栏「图纸名称」归柜，同一柜跨多个图框时视图合并计算；
  新增 `cabinets.json`。封面/目录/说明页（`kind: "cover"`）不判四视图。
  门图允许用立面图代替（`door_source` / `door_weak`，B3 按 75%）；「左视剖图」计入剖视。
- **R13 订单编号**：新增格式规则 —— 必须 `ZD-XXXXXX` 或 `BJ-XXXXXX`（前缀 + 6 位数字，大小写不敏感，
  兼容全角横线/空格）。缺失、占位（`99999999`、`**-**`）、位数不符均命中。新增 `facts.json.order_no`。
- **R16 五金**：只核对**名称**是否与产品库一致，规格不强制（`no_spec` 仅提示）。
  拉手 / 衣通 / 挂衣钩三类标 `policy: "hint"`，名称对不上只提示不判红；
  客户自备/甲供（`external`）不参与核对；同类叫法按字面覆盖率 ≥70% 判 `partial` 通过。

### 数据

- 内置五金产品库 `standards/hardware-library.json`：由《产品明细_20261112102753.xlsx》编译，
  11 类 352 项（铰链 94 / 抽轨 99 / 拉手 41 / 拉篮 26 / 衣通 24 / 五金套件 23 / 裤架 18 /
  挂衣钩 9 / 反弹器 9 / 气撑 8 / 米箱 1），每类带 `brands`、`products`、`policy`。
- 新增 `tools/build_hw_library.py`：产品明细 xlsx → 库 JSON，重导出后重跑即可更新。

### 报告

- **问题点精准标注由「可选」改为默认必做**：新增第 5 步，先写 `marks.json` 再出报告。
- `tools/markup_issues.py` 改为读 `marks.json`，按文字锚点自动定位：
  `anchor` / `exact` / `max_h` / `pad` / `bbox`，多匹配取并集并夹在本页内，不再手写 ISSUES。
- 分页图新增柜级徽标（「同柜 2/3」「本柜四视图缺门图」「门图以立面图代」）
  与放行电话徽标（「制图栏署名 xxx（放行）」）。

### 脚本

- `audit.py`：`check_order_no()`、`drawing_phones()`、五金 `external` / `partial` 匹配、
  栏名无值行与 `**-**` 占位跳过、`facts.hw_library` 记录库来源。
- `page_analysis.py`：`cabinets.json`、封面识别、`剖图` 识别、放行电话过滤。
- `build_html.py`：标注开关、柜级四视图徽标、放行电话徽标。
- `run_all.py`：透传 `--hw` 产品库参数。

### 兼容性

- `pages_analysis.json` 仅新增字段（`cabinet*`、`phones_allowed`、`marked*`），旧字段不变。
- `cabinets.json` 为新增文件；`hardware-library.json` 结构新增 `meta` / `brands` / `policy`。
- 影响面：存量报告若重跑，四视图、五金、订单编号三类结论可能与 1.0 不同，属口径升级。

## 1.0.0 — 2026-11-07

- 首版：14 条红线（R1–R10、R13–R16）、A/B/C/D/E 五组 100 分制、
  DWG→DXF→分页 SVG→HTML 报告、原图区不判定。
