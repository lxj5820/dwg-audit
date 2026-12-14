# dwg-audit
全屋定制深化图纸审图技能 dwg-audit 的发行与云端更新源：Release 存安装包，release/manifest.json 供技能端 --check/--update 读取。

## 源码说明

- 本仓库同时托管 `dwg-audit` 技能源码（`SKILL.md`、`standards/`、`tools/`、`workflow/`、`output/`、`tests/` 等）。
- `vendor/` 目录仅跟踪下载清单 `vendor/vendor.json`；`vendor/cadcraft/` 与 `vendor/odacvt/` 下的转换器大体积二进制不纳入 Git，托管于 GitHub Releases（按需通过 `tools/fetch_vendor.py` 获取或使用完整发行包）。
- 回归测试：`python tests/test_regression.py`（基于合成 DXF，不依赖真实图纸）。
