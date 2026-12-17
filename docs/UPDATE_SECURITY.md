# 更新与发布安全（清单验签、资源上限、防回退、HTTPS）

本文档描述 `tools/update_skill.py`（更新端）与 `tools/publish_vendor.py` /
`tools/publish_release.py` / `tools/package_skill.py`（发布端）的安全机制：
资源上限、清单签名校验、防版本回退、HTTPS 证书策略，以及**旧安装的迁移路径**。
配套离线回归：`python tests/test_update_security.py`（100 项断言）+
`python tests/test_regression.py`（既有 445 项）。

---

## 1. 资源上限（下载 / 解压 / 磁盘）

一次更新全程共用一个**总截止时间**（下载 + 校验 + 解压），到点即失败；
下载改为流式写临时文件，解压改为逐条目受控写入——**任何一项超限都在
临时文件/临时目录里失败，现有安装一个字节都不会被改动**。

| 配置键（`update.limits.*`） | 默认值 | 含义 |
| --- | --- | --- |
| `max_manifest_bytes` | 1 MiB | 云端清单下载字节上限 |
| `max_package_bytes` | 768 MiB | 安装包下载字节上限（流式落盘，不整包进内存） |
| `max_total_seconds` | 900 s | 手动更新总时长（下载+校验+解压共用） |
| `auto_max_total_seconds` | 300 s | `--auto` 总时长上限（防止开工前卡住） |
| `max_zip_entries` | 100 000 | 压缩包条目数上限 |
| `max_member_bytes` | 512 MiB | 单个文件解压上限 |
| `max_uncompressed_bytes` | 4 GiB | 解压后总大小上限 |
| `min_free_bytes` | 512 MiB | 目标盘额外余量下限（解压量 + 既有安装体积 + 该余量） |

- 覆盖方式：本地 `manifest.json` → `update.limits` 只写要改的键，其余取默认；
  非正整数/非整数直接报错，未知键忽略（向后兼容）。
- 下载同时检查 `Content-Length` 声明值与实际收到的字节；读超时钳制在剩余
  总预算内，不会卡死在最后一次读上。
- 解压前用 `shutil.disk_usage` 确认目标盘余量；不足则中止，不改动安装。

**失败时的行为**：手动 `--update` 打印中文错误并退出码 1；`--auto` 捕获异常
返回 `status=skipped_error`（退出码 0，stdout 单行 JSON，`error` 字段说明原因），
原安装目录逐字节不变，临时文件（`.dwg-audit-download-*` / `.dwg-audit-stage-*`）
全部清理。

## 2. 清单签名校验（Ed25519）

### 2.1 算法与口径

- 纯标准库 Ed25519（RFC 8032 第 6 节参考实现），实现正确性用 RFC 第 7.1 节
  官方向量自检（`tests/test_update_security.py`）。无 `cryptography`/`nacl` 依赖。
- 签名对象：清单**去掉 `signature` 字段后**的规范化 JSON 字节
  （`json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)`）。
- `signature = {"alg":"ed25519", "key_id": <公钥 sha256 前 16 位 hex>, "value": <base64>}`。
- 验签必须在字段规范化（如补写 `sha256`）**之前**按原始字节进行——
  `verify_then_parse()` 固化了这个顺序。

### 2.2 可信公钥来源（优先级）

1. `--pubkey <文件>`（hex / base64 / 密钥 JSON 均可）
2. 环境变量 `DWG_AUDIT_UPDATE_PUBKEY`
3. 本地 `manifest.json` 的 `update.public_key`

### 2.3 策略（fail-closed）

| 场景 | `update.verify=required`（默认） | `allow-unverified`（显式） |
| --- | --- | --- |
| 有公钥、签名有效 | 放行，`signature=verified` | 放行，`signature=verified` |
| 有公钥、清单未签名 | **拒绝** | 放行，`signature=unverified` |
| 有公钥、签名无效 / key_id 不符 / 被篡改 | **拒绝** | **仍拒绝**（内容被改 ≠ 没材料） |
| 无可信材料 | **拒绝**（手动给出迁移指引；`--auto` 返回 `skipped_error`，不静默覆盖） | 放行，`signature=unverified` |

- `allow-unverified` 只能通过显式 `--allow-unverified`（手动 CLI，也可显式传给
  auto）或配置 `update.verify: "allow-unverified"` 打开。
- 未验签放行时：stderr 打印警告，结果字段如实标 `signature=unverified`，
  **绝不标 verified**。
- `--check` 不抛错，只报告：`signature` / `signature_policy` / `signature_key_id` /
  `signature_source` / `update_allowed` / `blocked_reason`。

## 3. 防版本回退

- 状态文件：安装目录**同级**的 `<安装目录名>.update-state.json`（原子写），
  记录 `highest_version`、`last_installed`、`last_signature`、`last_key_id`。
  放在安装目录外，更新替换目录时不会被覆盖，也不影响快照/清理断言。
- 每次安装前：云端版本 < max(本地版本, 记录最高版本) → 拒绝。
- 手动可 `--allow-downgrade` 显式放行（最高版本记录**不会**被降级改写）；
  `--auto` 永不降级；`--force` 也必须过该检查。
- `--check` 报告 `rollback_blocked` 与 `highest_version`。

## 4. 发布端 HTTPS 与签名

### 4.1 HTTPS 证书策略

- `publish_vendor.py` / `publish_release.py`：**默认 `ssl.create_default_context()`**
  （系统 CA + 主机名校验）。此前 vendor 推送用 `CERT_NONE` 且关主机名校验，
  已移除。
- `--cacert <pem>`（或环境变量 `DWG_AUDIT_WEBDAV_CACERT` / `DWG_AUDIT_PUBLISH_CACERT`）：
  在系统证书之外追加指定可信证书（自签内网源）；文件缺失/无法加载 → `PublishError`。
- `--insecure`：显式关闭校验，打印警告，仅限受控调试。
- 明文 `http` + 凭据：打印警告（不拒绝，兼容既有内网用法）。

### 4.2 发布清单签名

```bash
# 发布方一次性生成密钥（私钥自己保管，禁止提交仓库）
python tools/manifest_crypto.py --genkey ~/dwg-audit-signing.key
# 打印公钥，写进客户端 manifest.json 的 update.public_key（或打包时 --pubkey 传入）
python tools/manifest_crypto.py --pubkey ~/dwg-audit-signing.key

# 发布时给 release/manifest.json 签名
python tools/publish_release.py --zip dist/dwg-audit-1.2.1.zip --sign-key ~/dwg-audit-signing.key
# 或环境变量 DWG_AUDIT_SIGN_KEY=<私钥文件或裸 hex>
```

- 不提供私钥时清单不带 `signature`，脚本打印警告：严格策略的客户端会拒绝
  这次更新（不假装已验签）。
- 打包嵌入公钥：`python tools/package_skill.py <outdir> --pubkey <公钥或密钥文件>`
  会把公钥写进包内 `manifest.json` 的 `update.public_key` 并置
  `update.verify=required`——这是旧安装恢复自动验签的前提。

## 5. 旧安装的迁移路径（当前真实安装无公钥）

当前仓库 `manifest.json` 尚未固定公钥，因此升级到本版本后，**默认策略下
自动更新会拒绝**（`skipped_error`，报错含迁移指引），手动 `--update` 也会报错。
三选一完成迁移：

1. **推荐**：把发布方公布的公钥写进本地 `manifest.json` 的
   `update.public_key`（或 `--pubkey` 指定公钥文件 / 环境变量
   `DWG_AUDIT_UPDATE_PUBKEY`）——之后所有更新自动验签。
2. 手动加 `--allow-unverified` 升级一次；若发布的包已用
   `package_skill.py --pubkey` 打包，升级后的包内 `manifest.json` 自带公钥，
   下一次起自动恢复验签。
3. 过渡期在 `manifest.json` 里设 `update.verify: "allow-unverified"`
   （结果始终标 `unverified`，有警告，可随时改回 `required`）。

## 6. 已本地测试 vs 需发布方配合

### 已本地离线测试（`python tests/test_update_security.py`，100/100 通过）

- Ed25519：RFC 8032 官方向量（公钥推导/签名/验签/篡改必拒）、
  canonical 字节与字段顺序无关、hex/base64/JSON 密钥解析。
- 下载上限：file:// 与本地 HTTP（Content-Length 预检 + 实收字节）、
  总时长截止、流式落盘字节数、`update.limits` 合并与非法值拒绝。
- 解压/磁盘上限：条目数、单文件、总解压、目标盘余量、超时清场。
- 正常更新：手动与 `--auto` 验签通过 → 替换成功、状态文件记录最高版本、
  无临时残留、`_user_meta.json` 保留。
- 失败路径：四类上限 + SHA256 不匹配 + 包内版本不符回滚 →
  安装目录**逐字节不变**、无残骸、`--auto` 一律 `skipped_error`。
- 验签策略：缺公钥默认拒绝（手动+auto）、`--allow-unverified` 只标
  `unverified`、未签名/错钥/篡改一律拒绝、`--check` 如实报告、
  `--pubkey` 与环境变量入口。
- 防回退：拒绝降级、`--force` 不绕过、`--allow-downgrade` 放行且最高记录不降、
  正常升级抬高记录。
- 发布端：默认 context 校验断言、`--cacert` 缺文件报错、`--insecure` 警告、
  明文 http 警告、`write_manifest` 签名可验 / 无私钥如实警告、
  `package_skill --pubkey` 写入公钥。

### 需发布方/联网环境配合（本地无法模拟）

- **正式密钥与签名**：本仓库不含发布方私钥；真实清单签名、
  公钥写入线上 `manifest.json`、用 `--sign-key` 发布——需发布方执行。
- **真实 TLS 握手**：本地无 openssl、不能生成证书、不能装依赖，
  `--cacert` 走私有 CA 的真实 HTTPS 连接、`--insecure` 在真实自签 NAS 上的
  收发——需联网环境验证（本地方案只断言 context 配置与参数失败路径）。
- **大文件/慢网下的总时长上限**：默认值（900s/300s）的合理性需在真实
  网络与真实包体积下评估；本地只验证超时机制本身生效。

## 7. 发布前还需满足的条件

1. 发布方生成正式 Ed25519 密钥并妥善保管私钥（`manifest_crypto.py --genkey`）。
2. 公钥通过 `package_skill.py --pubkey` 打进安装包，或公布后由用户写入
   `update.public_key`（迁移见第 5 节）。
3. 每次发布用 `publish_release.py --sign-key` 给清单签名；无签名清单会被
   默认策略客户端拒绝。
4. WebDAV/发布源启用有效 HTTPS 证书；自签证书用 `--cacert` 分发到发布机，
   不要用 `--insecure` 发布凭据。
5. 按真实包体积与网络复核 `update.limits` 默认值。
