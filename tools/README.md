# 工具脚本

> 这一层只管「怎么算」，不管「判得对不对」。判定口径在 `../standards/`，报告格式在 `../output/`。
> 日常审图不需要单独调这些脚本，`../workflow/run_all.py` 已经按顺序串好。

## 可执行脚本

| 脚本 | 输入 | 输出 | 谁调 |
|---|---|---|---|
| `dwg2dxf.py` | DWG / DXF + 输出目录 | `drawing.dxf`（已剥 OLE）、`raw/`（原件）、`ole/` | run_all 第 1 步 |
| `ole.py` | DXF（含 OLE） + 输出目录 | `ole/NN_<handle>.png` / `.bin` / `manifest.json` | dwg2dxf 内部调 |
| `render_pages.py` | DXF + `img/` 目录 | `pageN.svg` × 四套配色、`pages.json` | run_all 第 2 步 |
| `voids.py` | DXF + `pages.json` | `voids.json`（叉号 bbox / 覆盖页 / 分级） | run_all 第 3 步 |
| `audit.py` | DXF + `pages.json` + `[--hw]` + `[--overrides-dir/--no-overrides/--as-of]` | `facts.json`、`facts_summary.json`（含 `active_overrides[]` / `override_diagnostics[]`） | run_all 第 4 步 |
| `page_analysis.py` | `facts.json` + 输出目录 | `pages_analysis.json`（每页带 `ole_count`）、`cabinets.json` | run_all 第 5 步 |
| `ole_overlay.py` | 输出目录 | `ole_pages.json`（每页每个 OLE 的百分比矩形） | run_all 第 6 步 |
| `auto_marks.py` | `report.json` + `facts.json` + `voids.json` | `marks.json`（从 issues 反推图面锚点） | report.py 第 1 步 |
| `markup_issues.py` | 输出目录 + `marks.json` | `img/marked/*`，回写 `pages_analysis.json` | report.py 第 2 步 |
| `build_html.py` | 输出目录 + `report.json` + 目标 HTML + 可选 `[--single/--redact/--review-model/--review-result/--review-provenance/--review-rule-only]` | 报告（`--single` 单文件；`--redact` 对外脱敏版；顶部「审核模型」标签；写出 `report_stamp.json`；可 import `main()` 不执行） | report.py 第 3 步 |
| `validate_report.py` | 工作目录 + `[report.json]` + `[--strict]` | 校验 `report.json` 铁律、红线编号、分数一致性、`overrides[]` 与 `policy_overrides[]` 漏报检查 | report.py 自动调 / 单独跑 |
| `visual_verify.py` | 工作目录 + `--auto`（或页码） | `visual/*.png` + `visual/visual_checks.json`（供多模态复核） | 按需单独跑 |
| `build_hw_library.py` | 产品明细 xlsx | `standards/hardware-library.json` | 换产品库时 |
| `check_env.py` | `--check` / `--json` / `--install [--with-visual]` | 纯标准库环境体检（Python 版本、核心/可选依赖、转换器状态）与显式一键安装 | run_all / visual_verify 预检或单独跑 |
| `fetch_vendor.py` | `--check` / `--force` / `--offline-copy` | 按 `vendor/vendor.json` 补装转换器二进制到 cache | 缺转换器时 |
| `publish_vendor.py` | 本地二进制 | 生成/更新 `vendor/vendor.json` 清单 | 发版时 |
| `package_skill.py` | 输出目录 + `[--wrapped]` + `[--no-vendor]` | 可分发 zip + SHA256（默认裸根；`--no-vendor` 仍保留 `vendor/vendor.json`） | 发版时 |
| `publish_release.py` | `--zip` / `--asset` / `--manifest-only` | 发布 GitHub Release 并回写 `release/manifest.json` | 发版时 |
| `update_skill.py` | `--auto` / `--check` / `--update` / `--clean-only` / `[--quiet]` | 开工前自动静默升级（含 5 条安全护栏与失败降级）、手动版本检查、原子替换与旧版本目录清理 | 启动检查 / 发版后 |

## vendor 二进制：内置优先，缺失按需下载

- 完整包里 `vendor/cadcraft/cadcraft-cli.exe` 与 `vendor/odacvt/` 都已内置，`dwg2dxf.find_cadcraft()` / `find_oda()` 直接命中，**不需要联网**。
- 轻量包（`--no-vendor`）不含二进制，但打包时会**保留 `vendor/vendor.json`**：`find_cadcraft()` 会调 `_autofetch_cadcraft()` 按清单自动下载 `cadcraft` 到 `~/.workbuddy/cache/dwg-audit/vendor`（sha256 校验后原子替换）；天正/浩辰图仍需本机 ODA 或完整包。lite 包内 `manifest.json.bundle.kind=lite`，开工前 `update_skill.py --auto` 在版本号相同但云端清单声明 `full` 时会静默替换为完整包（返回 `bundle_from/bundle_to`，保留 `_user_meta.json`）。
- 关闭自动下载：`DWG_AUDIT_NO_AUTOFETCH=1`。手动补装：`python tools/fetch_vendor.py --offline-copy <文件或目录>`。
- **`vendor.json` 目前只登记 cadcraft**：ODA 没有云端托管地址，需整目录放在 `vendor/odacvt/` 或用 `ODA_CONVERTER` 指向外部安装。

## 标注框的硬规矩

1. **文字框按最终渲染字形范围**：`audit.py` 通过 `text_metrics.py` 使用与 `render_pages.py` 相同的原始字体解析（`text_fonts.py`）、ezdxf 文本排版与字形轮廓路径，取实际渲染字形外框；不再使用 ezdxf 估算 bbox（中文字形宽度会被低估）。`mt_lines` 也由实际逐行字形路径得出。`tests/test_annotation_render_glyph.py` 直接解析渲染 SVG 的字形路径，覆盖实际覆盖率与紧贴度。
2. **多行 MTEXT 必须按行定位**：`audit.py` 给每个多行 MTEXT 附 `mt_lines`（逐行实际字形 bbox），
   `auto_marks.match_line_box()` 与 `markup_issues._line_box_of()` 在其中找锚点命中的那一行，只框这一行。
   实测事故：11 行设计信息块高 1075（17.9 倍字高），旧逻辑拿整块当锚点，框 981×83 罩住整列信息栏。
3. **尺寸护栏**：出框前 `markup_issues._too_big()` 校验，单框面积 > 页面积 6%、或宽/高 > 页边 35%，
   判定定位失败 → **不画框**（问题文字仍由 `build_html` 渲染到页脚）。宁可不画，也不画一个误导人的大框。
4. **编号不压字**：`markup_issues.overlay_svg()` 把编号圆标放在框外，并避让本页所有文字字形框、其它问题框与画布边界。

## 共享模块（与其它脚本同级，直接 import）

| 模块 | 作用 |
|---|---|
| `paginate.py` | 图框识别：重复大块 → 「图框」图层聚类 → 重复锚点文字 → 单页兜底 |
| `themes.py` | SVG 换色与线宽锁定，四套配色都走它 |
| `text_fonts.py` | 原始字体解析与渲染：TTF/TTC 按声明文件、SHX 用真实笔画字形并支持 bigfont 中文大字体（自动找本机 CAD Fonts / 环境变量 `DWG_AUDIT_FONT_DIRS` / 图纸目录）；声明字体缺失才回退并记录 `font_warnings` |
| `text_metrics.py` | 文字实际渲染字形范围：与 `render_pages.py` 共用 `text_fonts.py` 的字体与渲染引擎、排版与字形轮廓路径，供 `audit.py` 生成 `texts[].bbox` / `mt_lines[].bbox` |
| `review_meta.py` | 审核模型来源记录：解析/校验 `--review-model`、`--review-result`、`--review-provenance`、`report.json.meta.review_models`，生成报告顶部「审核模型」安全 HTML，并维护带当前图纸名称/哈希绑定的 `review_provenance.json` 与 `report_stamp.json`（换图/换模型复用旧判定拦截；未声明写 unrecorded 显示未记录） |
| `run_manifest.py` | 运行清单与指纹：`sha256` 输入/参数/版本/输出，`run_manifest.json` 原子读写与 `--resume` 复用判定（仅指纹与旧产物哈希一致才复用；旧目录无清单则全部重跑） |
| `report_privacy.py` | 报告隐私与对外脱敏：敏感值/模式替换、原文/附件省略提示、`SENSITIVE_NOTICE.txt` 留存边界提示、问题位置示意 SVG、最终 HTML 残留自检（纯格式化/检查，不改写原图、不删除原始记录） |
| `overrides.py` | 局部口径覆盖引擎：扫描 `standards/overrides/*.json`（忽略 `_` 开头文件），执行顶层键白名单/黑名单/有效期（Fail-Closed）/重复 ID 校验、5 维 `scope`（仅 `page>=1` 非作废页）匹配、优先级合并与柜级 R6 过滤，供 `audit.py` 与 `page_analysis.py` 调用 |

## 矢量分页与原始字体（硬规矩）

- **分页图始终是矢量 SVG**：几何和文字均为 `<path>`，不使用位图兜底；OLE 嵌入对象本身是位图，仍按原位叠放。
- **报告缩放不用 CSS `transform: scale()`**：`build_html.py` 放大时调整 `.stage` 的 width/height 布局尺寸，让浏览器按矢量重新栅格化；`.stage` 不再设 `will-change: transform` 位图缓存，放大 8 倍不糊。
- **不再统一替换成黑体**：文字样式声明的 TTF 用原字体文件；SHX 用真实笔画字体；`font + bigfont`（如 `gbenor.shx + gbcbig.shx`、`tssdeng.shx + hztxt.shx`）按 CAD 双字节规则混合渲染，中文来自 bigfont。只有声明字体确实找不到时才回退，并把原因写入 `pages.json.font_warnings`。
- 字体目录自动发现顺序：`DWG_AUDIT_FONT_DIRS` → 图纸所在目录及 `fonts/` → ezdxf `support_dirs` → 本机 CAD（AutoCAD 等）注册表 Fonts 目录 → 常见安装目录；声明的 SHX 仍找不到时会在本地固定盘浅层查找含 `.shx` 的目录（不写盘）。

## 数据流

```
DWG ──dwg2dxf──> drawing.dxf ──render_pages──> pageN.svg + pages.json
                    │                              │
                    ├──ole──> ole/*.png            │
                    │                              ↓
                    └──audit──> facts.json ──page_analysis──> cabinets.json
                                        │
                                        ↓  （你按 standards 判定，写 report.json）
                              build_html + ole_pages.json ──> report.html
```

`facts.json` 是唯一事实源。判定只看它和 `cabinets.json`，不要再去解析 DXF。

## 速度与内存

- `render_pages.py` 默认用 `min(4, CPU 数)` 个子进程算包围盒和逐页出图；小于 2MB 的图直接串行。
  环境变量 `DWG_AUDIT_WORKERS=1|2|4` 可限进程数。进程池起不来或子进程被杀会自动改串行，产物不变。
- 多进程时每个子进程各持一份图纸，十几 MB 的 DXF 峰值内存 1.2–1.4GB；内存紧张就把进程数调小。
- `voids.py` 的块展开走「只复制线段」的捷径（依赖 ezdxf 的 `copy_strategy` 参数），旧版 ezdxf 自动退回原生展开，只是慢。
- 改了这几个脚本要回归：拿 `pages.json` 和各个 JSON 跟旧产物逐字节比。**不要拿 SVG 做逐字节回归**——
  ezdxf 渲染的虚线起点在进程间有末位抖动，同一份代码连跑两次都会有页面不同。

## 加新脚本时的约定

1. 单文件、`sys.argv` 传参、不引第三方网络或 GUI 依赖
2. 输出 JSON 或写文件，**不要在 stdout 里讲故事**（run_all 会捕获并原样转出）
3. 路径一律 `os.path.join`，中文路径不加引号也能跑（Windows 下由调用方处理引号）
4. 共享函数放 `tools/` 下独立文件（如 `paginate.py` / `themes.py`），用 `from X import Y` 引用；不要再往子目录塞——子目录会被打包与拷贝流程漏掉
5. 新增脚本要同步更新本文件与 `../workflow/WORKFLOW.md` 的步骤说明


## 2.3.3 新增脚本

- **`tools/validate_report.py`**：校验 `report.json` 是否符合铁律（禁止第 0 页写入、禁用 R8/R11/R12、跳过作废页、五组分数与总分一致、校验 `overrides[]` 与 `policy_overrides[]` 结构并交叉检查生效局部覆盖是否漏报），`workflow/report.py` 默认自动调用。
- **`tools/visual_verify.py`**：自动筛选存疑页（`--auto`）或按指定页/区域导出高清白底 PNG，输出 `visual/visual_checks.json` 供多模态模型二次视觉复核；支持上层通过 `run(doc, outdir, ...)` 传入已加载 `ezdxf` `doc` 对象免重复解析（依赖 `matplotlib`，缺失时经 `check_env.py` 给出友好安装提示）。
- **`tools/check_env.py`**：纯标准库实现，检查 Python ≥ 3.10、核心依赖（`ezdxf`/`olefile`/`Pillow`）、可选视觉复核依赖（`matplotlib`）及 `cadcraft`/`ODA` 转换器就绪状态；`run_all.py` 与 `visual_verify.py` 启动前自动预检，绝不静默安装，需用户显式执行 `--install`（或 `--install --with-visual`）才安装。
- **`tools/update_skill.py`（v2.4.2 增强）**：新增 `--auto` 自动静默升级与 `--quiet` 单段 JSON 静默输出，内置 5 条护栏（`DWG_AUDIT_NO_AUTO_UPDATE=1`、`auto_update: false`、`.git` 仓库自保护、强制 SHA256 + 失败回滚清残骸、检查 10s / 下载 120s 超时且异常退出码 0 静默降级）。
- **`tools/manifest_crypto.py` + 更新/发布安全增强（见 `../docs/UPDATE_SECURITY.md`）**：清单 Ed25519 签名/验签（纯标准库，RFC 8032 参考实现与官方向量自检）；`update_skill.py` 增加下载/解压资源上限（总时长、字节、条目数、单文件、磁盘余量，本地 `update.limits` 可覆盖）、清单验签（默认 `required`，缺可信材料不静默覆盖，`--allow-unverified` 显式放行且如实标注）、防版本回退（`<安装名>.update-state.json` 记录最高版本，`--allow-downgrade` 显式放行）；`publish_vendor.py`/`publish_release.py` 默认按系统证书校验 HTTPS 并支持 `--cacert`/`--insecure`，`publish_release.py --sign-key` 给发布清单签名，`package_skill.py --pubkey` 把公钥打进安装包（旧安装迁移路径）。离线回归：`python tests/test_update_security.py`。
