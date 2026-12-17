# 维护与发布

> 日常审图不需要看这一页。只在发版、换产品库、查更新时用。

## 更新与版本检查

默认启用**开工前自动静默升级**（`--auto`，仅在每次会话开工前执行一次，绝不在审图过程中途换脚本；也可随时手动 `--check` / `--update`）：

```bash
python tools/update_skill.py --auto                        # 自动静默升级（默认 --quiet，含 5 条安全护栏与失败降级）
python tools/update_skill.py --check                       # 只查云端有没有新版本（不改文件）
python tools/update_skill.py --update --yes                # 手动下载、校验、备份、替换并默认自动清理旧版本
python tools/update_skill.py --update --yes --quiet        # 静默输出单段 JSON（不打印进度/清理日志）
python tools/update_skill.py --update --yes --keep-backups 1  # 更新后保留最近 1 份旧版本备份
python tools/update_skill.py --update --yes --no-clean     # 更新后不清理旧版本目录（排查问题时用）
python tools/update_skill.py --clean-only                  # 不联网，只清理遗留的 .bak-/.old-/.failed-
```

临时换云端清单地址：

```bash
python tools/update_skill.py --check --manifest-url "https://raw.githubusercontent.com/lxj5820/dwg-audit/main/release/manifest.json"
# 或设置环境变量 DWG_AUDIT_MANIFEST_URL
```

### 云端托管什么

云端只需两个文件，放在可 HTTPS 访问的静态目录 / COS / OSS / S3 / Git Releases 均可：

1. 版本 zip：`SKILL.md` 必须在 zip 第一层（裸根布局，默认）；旧的多一层 `dwg-audit/` 包装布局用 `--wrapped` 生成，更新器两种都认。
2. `manifest.json`：

```json
{
  "name": "dwg-audit",
  "version": "1.2.1",
  "updated": "2026-11-19",
  "package_url": "https://你的域名/dwg-audit/dwg-audit-1.2.1.zip",
  "sha256": "zip 文件的 SHA256",
  "changelog_url": "https://你的域名/dwg-audit/CHANGELOG.md"
}
```

`sha256` 是 zip 文件本身的 SHA256，不是某个内部文件的哈希；更新器会强制校验，缺 `sha256` 时拒绝更新
（确需跳过才显式加 `--allow-no-sha256`）。`package_url` 可写相对路径，会按 manifest 地址解析。

### 本地怎么指到云端

查看或修改 skill 根目录 `manifest.json`：

```json
{
  "version": "2.5.1",
  "update": {
    "manifest_url": "https://raw.githubusercontent.com/lxj5820/dwg-audit/main/release/manifest.json",
    "channel": "stable",
    "check_on_start": true,
    "auto_update": true,
    "preserve": ["_user_meta.json"]
  }
}
```

`version` 必须与 `SKILL.md` frontmatter 一致；两者不一致时以 `SKILL.md` 为准。
当前云端清单默认已指向 GitHub 仓库 `lxj5820/dwg-audit` 的 `release/manifest.json`（由 `tools/publish_release.py` 发版时自动回写）；如需私有部署，再替换为自有 HTTPS 地址（勿使用占位地址）。

### 更新器做了什么（含 `--auto` 五条安全护栏）

- 只比较 `manifest.version` 与本地版本，版本相同或更低时不更新（`--force` 可强制重装）。
- 下载前对所有清单 URL 来源统一拦截占位域名（`example.com` 等）；下载后校验 SHA256、检查 zip 根目录与成员路径，拒绝绝对路径、`..` 穿越和 POSIX 符号链接（symlink）。
- 更新前把当前目录整份备份到安装目录同级：`dwg-audit.bak-<版本>-<时间戳>`。
- 解压后保留 `update.preserve` 列出的本地文件（默认 `_user_meta.json`），再做目录原子替换。
- 替换后复核新目录版本；不一致立即回滚到原目录（`--auto` 回滚后自动清理失败残骸目录）。
- 更新成功后默认自动清理同级遗留的 `.bak-` / `.old-` / `.failed-` 目录（等价 `--keep-backups 0`）；可用 `--keep-backups N` 保留最近 N 份、`--no-clean` 排查时暂不清理，或随时跑 `--clean-only` 离线清理。
- **`--auto` 自动静默升级五条护栏**（默认开启 `--quiet` 仅输出单段 JSON）：
  1. 环境变量 `DWG_AUDIT_NO_AUTO_UPDATE=1` → 返回 `skipped_disabled`（不联网、不改文件）；
  2. 本地 `manifest.json` 中 `update.auto_update: false` → 返回 `skipped_disabled`（不联网、不改文件）；
  3. 安装目录含 `.git` → 返回 `skipped_git_repo`（本地开发仓库自保护，不联网、不改文件）；
  4. 强制校验 SHA256（`--auto` 下绝不允许跳过），失败自动回滚并清理残骸目录；
  5. 独立超时控制（检查 10s / 下载 120s），任何网络或校验异常均捕获降级为 `skipped_error` 且退出码保持 `0`，绝不阻断审图。
- 安装路径不变，仍是 `<skills目录>\dwg-audit`。

### 打包与发版（`package_skill.py` + `publish_release.py`）

> **安全边界（务必知悉）**：`update_skill.py` 会下载 zip、校验 SHA256 后**覆盖本技能自身目录**——删除/替换范围仅限安装目录内的 stage、目标目录与备份目录，不碰安装根之外。因此托管云端 `manifest.json` 的地址就是信任根：只放自有 HTTPS 静态目录 / COS / OSS / S3 / Git Releases，不要指向第三方。不需要自动升级时可设 `update.auto_update: false` 或环境变量 `DWG_AUDIT_NO_AUTO_UPDATE=1`。

1. **打包 zip**（自动排除 `__pycache__`、`*.bak`、`_user_meta.json`，默认裸根布局并打印 SHA256）：

```bash
python tools/package_skill.py "<输出目录>"              # 完整包（裸根，含 cadcraft + odacvt，约 200MB）
python tools/package_skill.py "<输出目录>" --wrapped    # 旧格式：zip 根多一层 dwg-audit/
python tools/package_skill.py "<输出目录>" --no-vendor  # 轻量包（400KB 级）：保留 vendor/vendor.json，支持 cadcraft 按需自动下载；天正/浩辰图仍需本机 ODA 或完整包。包内 manifest.json 会写入 bundle.kind=lite，供开工自动换成完整版
```
> 发布到 `release/manifest.json` 的必须是**完整包**（不带 `-lite` 后缀）：`publish_release.py` 会从 zip 名写入 `bundle.kind`，lite 安装据此在版本号相同时自动静默替换为完整包。lite zip 单独分发，不要发布到该清单。

2. **发布到 GitHub Releases 并自动回写清单**（默认仓库 `lxj5820/dwg-audit`）：

```bash
python tools/publish_release.py --zip "<输出目录>/dwg-audit-<版本>.zip" --dry-run  # 演练
python tools/publish_release.py --zip "<输出目录>/dwg-audit-<版本>.zip"            # 建/复用 Release → 传 zip → 算 sha256 → 回写 release/manifest.json
python tools/publish_release.py --zip "<输出目录>/dwg-audit-<版本>.zip" --force    # 同名附件存在时先删后传
python tools/publish_release.py --zip "<输出目录>/dwg-audit-<版本>.zip" --manifest-only  # 只刷新 release/manifest.json
# 单独发 vendor 二进制资产（不碰清单、不进版本比对）：
python tools/publish_release.py --tag "vendor-cadcraft-0.8.0" --asset "<路径/cadcraft-cli.exe>" --skip-manifest
```

- 凭据查找顺序（仅进程内存使用，不落盘、不打印）：`--token-file <路径>` → 环境变量 `GITHUB_TOKEN` / `GH_TOKEN` → `~/.workbuddy/github_token_dwg-audit.txt`。
- 发版后本地运行 `python tools/update_skill.py --check` 验证新版本可被识别。

