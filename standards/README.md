# 审图标准

> 这一层回答「合不合格」。改判据只动这里，不用碰 `tools/`。

## 文件

| 文件 | 内容 | 改它的后果 |
|---|---|---|
| `redlines.md` | 红线（12 条生效：R1–R7、R9–R10、R13、R15–R16；**R8、R14 已停用**）及机检映射 | 改一条 = 改一票否决口径，报告结论可能整体翻转 |
| `scoring.md` | 六组架构（A25/B35/C15/D20/E5 五组计分 + F 组仅检验不计分）、**34 个有效计分点**（原 37 条含 A3/E1 停用与 F1 不计分）、达成度五档 | 改权重 = 历史分数不可比，需同步 `CHANGELOG.md` |
| `hardware-library.json` | 11 类 352 项五金（品牌 / 产品名 / 别名 / policy） | 由脚本编译，**不要手工编辑** |
| `overrides/` | **已上线**：按客户/项目/订单的局部口径覆盖（`*.json`，示例模板见 `_template.json`） | 仅放宽经审批的白名单条目，必须带到期日且报告强制留痕 |

## 判定与机检的分工

红线 **12 条生效**（R8、R14 已停用），机检能直接给结论的 **7 条**（R2、R4、R6、R9、R13、R15、R16），
其余靠 `facts.json` 的证据 + 你的判断。`redlines.md` 每条都标了「机检：可 / 部分 / 需人工」，
别把「部分」当「可」用。

判定前先定范围：**只判图框内（`page >= 1`）**，且图框信息**只审右侧信息栏**（底部固定栏、底部工艺备注与左侧边框不审）。客户原图区（`page == 0`）不判、不扣分，没有例外。
打叉作废的区域见 `voids.json`，那是另一套口径（按叉号划定不复核范围），不是原图区。

## 图框判定（R9 唯一图框口径，R14 已停用）

`facts.json.template` 是 R9 的机检依据（**只判断图框块名为 `泛微图框-2026新`**，已彻底移除原 `2026.11.24` 模板日期相关字段，**R14 已正式停用**）：

| 字段 | 含义 |
|---|---|
| `frame_blocks` | 图内所有含「图框」字样的块名（标准新图框 `泛微图框-2026新`、旧图框如 `图框-泛微-赵诚1`） |
| `new_frame_block` | 现行标准图框块名常量（固定为 `泛微图框-2026新`） |
| `using_new_frame` | 布尔值，是否全部实际插入的图框均为标准新图框（仅 `frame_state == "new"` 为 `true`） |
| `frame_state` | `new` / `allowed` / `mixed` / `old` / `none` → **R9：`new`（标准）或 `allowed`（局部覆盖特批放行全部旧块）通过；`old` / `mixed` / `none` 命中**（新旧混用不得因有新框而整图通过，`none` 永不可放行） |
| `old_frame_blocks` / `old_frame_pages` | 实际插入的非标准图框块名与所在页（按 `page` 升序；未落入页框的插入不列页） |
| `old_frames` | 每个非标准图框插入：`{page, block, allowed}`；经 R9 白名单放行时 `allowed=true` 并带 `override_ids` |
| `verdict` | 图框判定结果（`ok` / `旧图框` / `混用新旧图框` / `无图框块`；仅对应 R9，**严禁据此判 R14 或写入 `redlines[]`/`issues[]`**） |
| `rule` | 机检口径说明（固定为 `R9：只判断图框块名为「泛微图框-2026新」`） |
| `scale_limit` / `scale_tolerance` | 图框块插入缩放上限（默认 `30.0` 倍）与容差（默认 `0.05`）：**可以小，不能大**，`scale <= scale_limit + scale_tolerance` 合格；仅 A1 特批可放宽上限 |
| `frame_scales` | 每页图框块 INSERT 的缩放：`[{page, scale, xscale, yscale, ok}]`，`scale = max(xscale, yscale)` |
| `scale_exceeded_pages` / `scale_ok` | 等比放大超限的页 / 是否无超限页。超限页只在 A1 特批放宽上限后由 `_apply_template_overrides` 放行，并保留 `raw_*` 原值与 `applied_effects` 双轨留痕 |
| `non_uniform_scale_pages` | 非等比插入（`xscale ≠ yscale`）的页；单独记录，**A1 特批绝不放宽非等比缩放**；`frame_state == "none"`（无图框块）也绝不放行 |

## 五金名称库

判定「五金名称是否与产品库一致」用的是内置库，不是通用词表。

- **来源**：公司导出表『产品明细_20261112102753.xlsx』（销售名称列 2708 行，编译出 11 类 352 项、剔除非产品行 28 条；编译时用的是本地简写副本名，所以当前 JSON 的 `meta.source` 记为 `pm.xlsx`，实际数据等价）
- **结构**：每类含 `aliases`（同义写法）、`brands`（该类实际供应的品牌）、`products`（完整销售名称）、`policy`
- **更新**：拿到新产品明细后重跑，不要手工改 JSON

```bash
python tools/build_hw_library.py "<产品明细.xlsx>"
```

脚本会自动剔除非产品行（安装费、工艺费、抵扣、改色、开孔、小样/展板等 28 条），
并按类别归集品牌。`meta` 里记着编译输入文件名（`source`）、表头列名与行数统计（`rows_total` / `rows_hardware` / `dropped_non_product`）。

**判定分三级**（`key_info["五金"].items[].state`）：

| state | 含义 | 对 R16 的影响 |
|---|---|---|
| `match` | 品牌/产品名命中（`match_by` = `brand` / `product` / `partial` / **`override`**） | 通过；`match_by: "override"` 属特批白名单放行，须将对应 `override_id` 写入 `policy_overrides[]` |
| `spec_only` | 只写了规格（155°、全拉450），没有可核对的名称 | 不判不一致，转人工 |
| `external` | 客户自备/甲供（「碗篮1个：客户自备」） | 直接放行，不参与核对、无任何提示 |
| `hint` | 名称在库中无对应，但类别标了 `policy: "hint"` | **只提示，不判红**（拉手 / 衣通 / 挂衣钩） |
| `mismatch` | 名称在库中无对应；`cross_brand` 表示写了别类才供的品牌 | 命中 R16 |

`match_by: partial` = 值的字面 ≥70% 落在某产品核心名里，视为同类叫法（「托底轨道」≈「托底反弹轨全拉…」），
不算不一致。只有栏名没有值的行（「上柜拉手：」）与模板占位（「**-**」）直接跳过。

`mismatch` 与 `hint` 都带 `suggest`（最接近的产品名），整改意见直接抄它。

**拉手 / 衣通 / 挂衣钩三类只提示不判红**：这三类在产品明细里没有品牌维度，图纸上多是
「古铜圆球拉手」这类描述性写法，判红会全是误伤。库 JSON 里这三类 `policy: "hint"`，其余 `strict`。

**`library.loaded: false` 时不要判 `name_mismatch`** —— 没加载到产品库就没有「不一致」可言，
只能给 `need_confirm`，并在 `manual[]` 注明「五金名称未与产品库终核」。

## 局部口径覆盖（`standards/overrides/`，已上线）

> 引擎实现见 `tools/overrides.py`，示例模板见 `standards/overrides/_template.json`。本节是局部覆盖的**单一真相源**。

### 1. 文件格式与安全加载（Fail-Closed / 单文件隔离）

- **扫描路径**：默认读取 `standards/overrides/*.json`（忽略 `_` 开头文件，如 `_template.json`）；目录不存在、为空或传入 `--no-overrides` 时静默走主标准，不报错。
- **格式契约**：纯 JSON 对象，`schema` 固定为 `"dwg-audit/override/1"`。
- **顶层键白名单（防拼写 Fail-Open）**：顶层仅允许 `schema`、`id`、`title`、`enabled`、`priority`、`scope`、`rules`、`reason`、`approver`、`ticket`、`effective_from`、`expires_at`、`$comment`、`$schema`；出现任意未知键（如误拼 `enable`）直接拒载该文件。
- **治理与有效期（强制到期失效）**：`id`、`title`、`approver`、`reason`（长度 ≥6）、`effective_from`、`expires_at` 均必填；日期必须严格为 `YYYY-MM-DD`（禁止缺失、`null`、空串、`"never"` 且 `expires_at ≥ effective_from`）。
  - `as_of > expires_at` 自动失效恢复主标准（Fail-Closed），不静默生效，并在 `override_diagnostics[]` 记录 `status: "expired"` 与 `scope_matched_if_active` 提醒。
  - 有效期超过 **180 天** 允许生效，但发 `long_ttl_warning` 告警，提醒缩短并复审。
- **单文件隔离与重复 ID 拒载**：单个 JSON 语法错误、缺字段、命中黑名单或参数越界仅拒载该文件，不阻断主审图；目录内若出现重复 `id`，冲突文件**全部拒载**（`duplicate_id`）。

### 2. 5 维 `scope` 匹配与铁律隔离

`scope` 必须为非空对象（严禁全局通配），单规则内**跨维度 AND、同维度数组内 OR**：

| 维度 | 权重 | 匹配方式与数据源 |
|---|---|---|
| `order_no` | `+100` | 精确匹配（大小写不敏感）非作废图框页订单号 |
| `customer` | `+40` | 子串匹配非作废图框页客户姓名与原始文件名 |
| `project` | `+40` | 子串匹配非作废图框页地址/项目/楼盘与原始文件名 |
| `order_prefix` | `+20` | 前缀匹配非作废图框页订单号 |
| `cabinet_keywords` | `+10` | 子串匹配非作废图框页图纸名称；对 R6 在 `page_analysis.py` 内按柜级精准生效 |

- **铁律隔离**：匹配上下文严格只读 `page >= 1` 且非作废页的 `title_block` / `order_no` / 图纸名称与原始文件名，**严禁读取 `page == 0` 原图区或作废页**。
- **优先级与合并**：命中规则按 `特异性权重降序 > priority 降序 > effective_from 降序 > id 字典序升序` 排序。集合类规则取并集并各自保留来源 `override_id`；标量类（`R6.section_substitutes_side`、`A1.max_frame_scale`）高优胜出、低优记 `shadowed_by`。

### 3. 不可突破黑名单 vs 允许白名单

- **不可突破黑名单（任何配置直接拒载）**：
  1. 三条铁律范围边界（原图区 `page == 0`、打叉作废页）；
  2. 红线 `R1`、`R2`、`R3`、`R4`、`R15`；
  3. 评分权重、及格线与一票否决闸门（及各白名单规则内的 `disable`/`skip`/`allow_none`/`allow_empty` 等越权子键）。
- **允许白名单（收口为 6 类 + 软指引）**：
  - `R9`：`allow_frame_blocks`（允许的旧图框块名列表；`frame_state == "none"` 永不可放行）；
  - `A1`：`max_frame_scale`（标量，仅允许 `[30.0, 60.0]`；只放宽等比放大超限页的上限，**绝不放宽 `frame_state == "none"` 或无图框块、非等比缩放页**；实际放行页写入 `applied_effects` 双轨留痕）；
  - `R13`：`extra_order_patterns`（`[{regex, label}]`，正则长度 ≤120，禁止匹配空串/纯空白及 ReDoS 风险模式）；
  - `R16`：`extra_brands`、`extra_products`（按五金类别映射）、`hint_categories`（临时降级为提示的类别）；
  - `R6`：`exempt_views`（仅限 `结构图`/`剖面图`/`侧视图` 子集，**严禁免除俯视图/立面图**，且 `scope` 须至少含 `cabinet_keywords`/`order_no`/`project` 之一）、`force_no_door_keywords`、`section_substitutes_side`（`bool`）；
  - `R10`：`extra_allowed_dim_layers`（额外放行的图框内标注图层列表）；
  - `notes_for_reviewer`（字符串列表，供审图复核参考）。
- **已停用规则平滑兼容（`R14` / `E1`，v2.4.1）**：既有 JSON 配置中若仍残留已停用的 `R14` 或 `E1`，引擎**不会判整文件 `invalid`**，而是自动忽略并输出 warning 级诊断——若同文件仍有其他有效白名单规则，则输出 `status: "deprecated_rule"` 且其余有效规则照常生效；若文件仅包含已停用规则，则输出 `status: "deprecated_only"`（不生效、不报错、不阻断）。原 `r14_requires_r9` 强约束已一并取消。

### 4. 双轨留痕要求

凡 `facts.json.active_overrides[]` 中有 `applied_effects` 非空条目（或 `cabinets[].override_ids` 非空），写 `report.json` 时**必须披露到 `policy_overrides[]`**（与视觉复核 `overrides[]` 严格分轨，详见 `output/report-schema.md`），并在 `line` 摘要中显性注明特批放宽项数。

## 改判据的规矩

1. 先改 `standards/`，再跑一遍同一份图，比对 `report.json` 的差异
2. 判据变更必须写进 `CHANGELOG.md`，注明「口径变更」还是「笔误修正」
3. 不要让 `tools/` 里的正则替你做判断。脚本可以给 `state`，但 `命中/不命中` 由你按条文定
4. 局部客户/项目放宽一律走 `standards/overrides/`（按上节治理规范登记 `scope`、审批人与到期日），不得直接放宽主文件标准。
