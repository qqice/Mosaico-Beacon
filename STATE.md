# Mosaico Beacon · Orca 交接状态卡

## 1. 项目目标与技术栈
ESP-Mosaico（ESP32-S31）硬件监看 Codex、Antigravity 额度、历史和会话；当前固件入口仅 `boards/mosaico/`。
此迁移分支使用 ESP-IDF 6.2、C/C++ 和 LVGL；生产 R96 仍为 6.1 系列。主机额度与 OTA 服务使用 Python，设备经 LAN/Tailscale 读取。

## 2. 核心模块地图
- `boards/mosaico/`：S31 入口、分区布局、默认 Kconfig 与组件锁文件。
- `main/apps/app_codex_micro/view/`：额度/历史/会话 UI、点阵渲染、锁屏及升级交互。
- `main/host/`：Wi-Fi/Tailscale 请求、额度缓存、显示设置、会话与待机协调。
- `main/hal/mosaico/`、`main/debug/`：板级驱动、电量计、USB CDC/UART 诊断。
- `main/ota/`、`components/esp_delta_ota/`：双槽签名 OTA、差分合并与回滚。
- `tools/quota_service.py`、`tools/agy_quota.py`、`tools/agy_refresh.py`、`tools/api_credit_poll.py`：额度读接口、AGY 采集与可选主动刷新、API 赠金。
- `tools/test_*.py`、`tools/preview_provider_quota.py`：离线验证与额度界面模拟器。
- `repos.json` 已固定 `qqice/microlink@c0d9ef69`，取代 `patches/microlink-idf61.patch`；整树 `a169a1e` 与旧补丁逐字节一致，`fetch_repos.py` 继续应用其余两份补丁。

## 3. 当前已完成进度
- R90 终版实机验收通过：固件源码基线 `origin/main` `9b98927`；App `0.13.96-r90-keepalive`，3,359,392 字节，SHA256 `05c587847130b28c353f56558e96506cbf391d8ef3b7088a5068c8f770cf66bb`。
- Windows `COM12` 上的设备经自建 DERP + HTTP Keep-Alive 完成 R89→R90 差分 OTA（1,238,171 字节 / 303 块）；开机后 `ota_0` 为 `VALID`，`ota_1` 保留 R89。
- 开机运行态 `heap_free=13.07MB`、`internal_free=84KB`、`internal_largest=64KB`；`bq27220` 25 字段与额度供数正常。Windows USB OTA 已移除冗余电源确认参数。
- 4 台自建 DERP 均已升级至 `derper v1.104.7`，并通过 `tailscale debug derp` 验收：`900 Tencent-GZ-Rich`（低延迟主力，约 9–13 ms）、`901 Ali-SZ`、`902 Ali-HK`（`aliyun.hk.qqice.de`，Let’s Encrypt 自动续签）、`903 Tencent-KR`（`tencent.kr.qqice.de`，systemd + Let’s Encrypt 自动续签）。
- 保留 Windows 迁移基线 `b4f9fd9`（`backup/pre-orca-migration`）；主机设置支持 `lock_view_follow`、`smart_keepalive`。
- AGY 被动采集：合法不变样本每 60 秒续活 `observed_epoch`，数值变更立即写；健康侧车不含原文。SSH v1 快照和固件 v2/v3 字段保持兼容。
- AGY 主动刷新：Stop + 5h 边界、默认关闭的 20–30 分钟兜底、隔离 PTY；有效且非退化的不变样本可续活，已过期 5h 槽（含落盘时已过期）按槽和 reset 去重待办。
- AGY 防倒灌：2026-12-01 macmini 旧进程样本回归测试；被动捕获/导入保留未过期窗口，主动刷新另拒绝已过期 5h 与倒退 reset，拒绝不续活快照。
- 主动刷新统一门控：600 s 冷却、滚动 24 h 最多 48 次、10/20/40/80 min 退避、连续第 5 次失败或明确登录/限流/不兼容暂停 24 h；不改上游时间字段。
- AGY 01:09:11 短暂登出提示后本地 OAuth 成功，旧 20 s 截止错记 `login`（21,294 ms）；R93 改为 30 s，截止走普通退避；明确 401/终态认证失败仍暂停 24 h。
- SOC：保留 FC+充电见证路径；FC=0 时也允许 ≥10 s 连续有效满容（SOC 100、RM=FCC、≥4160 mV、瞬时/均值 −3..25 mA）建立 Tier 2 `~100%` 锚点。RawCC 跟踪，两窗一致恢复 Tier 1；低压警告退 Tier 3。BLE、原始诊断及保护门槛不变。
- BQ 冷重配等 ≥10 秒外部供电证据（USB 枚举且非放电，或瞬时/均值均为正充电）；下一次既有无线电空闲检查再试。热态全 profile 匹配照常跳过；被拒的未入 CFG 事务须验证已重新 SEALED，否则终止。真实 63 点回放全程为电压，第 5 点锁存。
- R92 增加独立额度年龄；R93 `0.13.99-r93-claude-battery` 增加 CLAUDE/CC/GM、一位小数和稳态满充锚点。旧签发证据见 `.artifacts/mosaico/r9*-*/verification.txt`。
- R94 `0.13.100-r94-gauge-upgrade`：放电双窗紧匹配时 4-count 结窗；低端见证加持续净充可先显示估算。479 回放保持 T1；474 的 63 点均为 T3，插电确认后才 `~6%`。Mac 发布证据见 `.artifacts/mosaico/r94-gauge-upgrade-<shortsha>/verification.txt`。
- R95 `0.13.101-r95-lock-tier2-icon`：DUAL/FOLLOW 锁屏有效 Tier 2 改用双色暗轨点阵、低电红色，FOLLOW 仅实际充电显示闪电；Tier 1/3、点亮页与电量判定不变。构建和 Mac OTA 证据路径 `.artifacts/mosaico/r95-lock-tier2-icon-<shortsha>/verification.txt`；实机验收由用户自行执行。
- R96 `0.13.102-r96-t1-inherit`：开机全 profile 热态匹配且周期、容量、RawCC、EDV2 和电压通过门禁才继承 T1；NVS 只在跃迁/冷态/拒绝时更新，继承后继续监控 5-count 脱钩。R95→R96 Mac OTA 验收路径 `.artifacts/mosaico/r96-t1-inherit-<shortsha>/verification.txt`；不代替用户实机验证。

## 4. 最小验证命令
在仓库根目录使用有 `pyserial` 的 Python（可用 ESP-IDF venv）；macOS 用 `python3`，Windows 在已激活的 venv 中用 `python` 替代：
```sh
python3 -m unittest discover -s tools -p test_mosaico_gauge_trust.py
python3 -m unittest discover -s tools -p test_mosaico_quota_age.py
python3 -m unittest discover -s tools -p test_mosaico_provider_view.py
python3 -m unittest discover -s tools -p test_mosaico_locked_refresh.py
python3 -m unittest discover -s tools -p test_mosaico_settings_console.py
```
编译器按 `CXX`、`PATH`、`IDF_TOOLS_PATH`、`~/.espressif/tools`、`C:\Espressif\tools` 顺序查找；R94 另测 `test_mosaico_official_gauge.py` 和 `test_mosaico_capacity130.py`（旧 Windows 编译器路径夹具已映射）。

## 5. 已知坑点与当前阻塞项
- `.worktreeinclude` 无复制条目；上述最小验证只需本机 Python/pyserial 和可发现的 C++17 工具链。
- Phase A 仅离线：双 32 行 CO5300 RGB565 条带（单次 30,720 B），6.2 SPI 兼容 TU 按队列所有权与成功状态清理。Factory/dual-v2 构建与审计见 `.artifacts/mosaico/idf62-migration/verification.txt`；未上板、发布或合入 main。
- Mac 生产配置、AGY 快照、钥匙串与 OTA 签名材料不复制；独立联调按 `docs/macos-service.md`、`docs/antigravity-quota.md` 另行配置。
- macmini 已启用主动刷新及方案 B；生产恢复以本轮部署验收为准，真实 5h 跨界长期运行和 Chat/ACP 覆盖仍待验证。
- MicroLink 迁移验证：75 项中 72 通过，3 项旧基线夹具失败已对照复现（DERP event trace 两项、Tailnet startup budget 一项）；不修改它们。

## 6. S31 OTA 构建与恢复
- 构建入口 `boards/mosaico/`：`python3 fetch_repos.py`；ESP-IDF `528030656a8b10decb096b811a1bdd5ddc1eb4dd` / RISC-V GCC 16.1，`IDF_PY_BUILD_JOBS=2 CMAKE_BUILD_PARALLEL_LEVEL=1`。Factory 默认不回滚；dual-v2 叠加 `partitions.ota6m.proposal.csv`、`CONFIG_BOOTLOADER_APP_ROLLBACK=y`、`CONFIG_BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP=y`；两者均保留 PSRAM XIP。
- OTA 顺序复用 HTTP 连接，断连后按原三次尝试上限重拉同一分块；`6db083c` 的 148 项单测（含 5 项 localhost TCP 用例）及 S31 完整构建已通过。勿使用整套 `flash_args` 做应用 OTA。
- USB CDC：`python3 tools/mosaico_ota_update.py --port COM12`；maintenance 加 `--maintenance-sha <SHA256> --expected-version <版本>`；`--log <新文件>` 可选且独占写入。UART 不给板供电。
- 旧 GSJ2/GSJ3/GCT1/GCC1 只读识别；`debug gauge-legacy-recovery restore CONFIRM` 仅 CDC 单次恢复可信旧记录。GCC1 必须与 GCT1 配对，损坏或未知时保持阻断。
- Wave 1–3 构建和测试证据在 `.artifacts/mosaico/wave{1,2,3}/`；Wave 3 保留 App Server 桥接、S31 overlays 与台架。
- R91 `0.13.97-r91-gauge-trust`：有充电见证的满充（含 RawCC 清零）允许先显示估算；连续两窗同步后显示原生百分比；低压警示一律显示电压。Mac OTA 与 COM12 验收分别记录，未将软件发布当实机验收。
- `test_mosaico_boot_reload.py` 的 4 项旧签名断言已对齐；3 项已知基线夹具问题保留。其余绑定测试验证生产门控、复封与一次尝试。
