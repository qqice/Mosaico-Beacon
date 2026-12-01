# Mosaico Beacon · Orca 交接状态卡

## 1. 项目目标与技术栈
ESP-Mosaico（ESP32-S31）硬件监看 Codex、Antigravity 额度、历史和会话；当前固件入口仅 `boards/mosaico/`。
固件使用 ESP-IDF 6.1、C/C++ 和 LVGL；主机额度与 OTA 服务使用 Python，设备经 LAN/Tailscale 读取。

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
- 先前临时子 worktree 已清理；正在准备首批独立 MicroLink 上游 PR（A01/A02/A03），本轮仅推送 fork 分支与编写草案。
- 保留 Windows 迁移基线 `b4f9fd9`（`backup/pre-orca-migration`）；主机设置支持 `lock_view_follow`、`smart_keepalive`。
- AGY 被动采集：合法不变样本每 60 秒续活 `observed_epoch`，数值变更立即写；健康侧车不含原文。SSH v1 快照和固件 v2/v3 字段保持兼容。
- AGY 主动刷新：Stop + 5h 边界、默认关闭的 20–30 分钟兜底、隔离 PTY；有效且非退化的不变样本可续活，已过期 5h 槽（含落盘时已过期）按槽和 reset 去重待办。
- AGY 防倒灌：2026-12-01 macmini 旧进程样本回归测试；被动捕获/导入保留未过期窗口，主动刷新另拒绝已过期 5h 与倒退 reset，拒绝不续活快照。
- 主动刷新统一门控：600 s 冷却、滚动 24 h 最多 48 次、10/20/40/80 min 退避、连续第 5 次失败或明确登录/限流/不兼容暂停 24 h；不改上游时间字段。
- AGY 01:09:11 短暂登出提示后本地 OAuth 成功，旧 20 s 截止错记 `login`（21,294 ms）；R93 改为 30 s，截止走普通退避；明确 401/终态认证失败仍暂停 24 h。
- SOC：保留 FC+充电见证路径；FC=0 时也允许 ≥10 s 连续有效满容（SOC 100、RM=FCC、≥4160 mV、瞬时/均值 −3..25 mA）建立 Tier 2 `~100%` 锚点。RawCC 跟踪，两窗一致恢复 Tier 1；低压警告退 Tier 3。BLE、原始诊断及保护门槛不变。
- BQ 冷重配等 ≥10 秒外部供电证据（USB 枚举且非放电，或瞬时/均值均为正充电）；下一次既有无线电空闲检查再试。热态全 profile 匹配照常跳过；被拒的未入 CFG 事务须验证已重新 SEALED，否则终止。真实 63 点回放全程为电压，第 5 点锁存。
- R92 `0.13.98-r92-quota-age`：三类额度页独立显示 Codex/AGY 年龄（<60 s 蓝青沙漏，之后暗橙分钟数，封顶 `30m+`，未知隐藏）；不增网络/唤醒。Mac 签发证据见 `.artifacts/mosaico/r92-quota-age-<shortsha>/verification.txt`；COM12 与 `ota_0 VALID` 由主控另验。
- R93 `0.13.99-r93-claude-battery`：CLAUDE/CC/GM、Awake/锁屏额度一位小数与满充锚点；协议、诊断和电池格式不变。Mac 签发/AGY 恢复证据见 `.artifacts/mosaico/r93-claude-battery-<shortsha>/verification.txt`；主控另验 COM12 差分 OTA 和 `ota_1 VALID`。

## 4. 最小验证命令
在仓库根目录使用有 `pyserial` 的 Python（可用 ESP-IDF venv）；macOS 用 `python3`，Windows 在已激活的 venv 中用 `python` 替代：
```sh
python3 -m unittest discover -s tools -p test_mosaico_gauge_trust.py
python3 -m unittest discover -s tools -p test_mosaico_quota_age.py
python3 -m unittest discover -s tools -p test_mosaico_provider_view.py
python3 -m unittest discover -s tools -p test_mosaico_locked_refresh.py
python3 -m unittest discover -s tools -p test_mosaico_settings_console.py
```
编译器按 `CXX`（可执行文件名或路径）、`PATH` 中的 `riscv32-esp-elf-g++`、`IDF_TOOLS_PATH` 下的工具目录、`~/.espressif/tools`、Windows 的 `C:\Espressif\tools` 顺序查找。
R93 功能提交在 macmini：Python 3.15.2 / CLT 3.9.6 各通过 85 项（gauge/provider/age/locked/settings/refresh/agy/service：12/2/4/6/8/20/20/13）；ESP-IDF v6.1.1 S31 dual-v2 干净构建通过。均不等同于上板或生产验收。

## 5. 已知坑点与当前阻塞项
- `.worktreeinclude` 无复制条目；上述最小验证只需本机 Python/pyserial 和可发现的 C++17 工具链。
- 完整构建用 ESP-IDF 6.1.1；每个 Worktree 用 `fetch_repos.py` 按 `repos.json` 重建忽略的 `components/` 依赖，IDF 生成 `managed_components/`、`sdkconfig` 和构建输出。
- Mac 生产配置、AGY 快照、钥匙串与 OTA 签名材料不复制；独立联调按 `docs/macos-service.md`、`docs/antigravity-quota.md` 另行配置。
- macmini 已启用主动刷新及方案 B；生产恢复以本轮部署验收为准，真实 5h 跨界长期运行和 Chat/ACP 覆盖仍待验证。
- MicroLink 迁移验证：75 项中 72 通过，3 项旧基线夹具失败已对照复现（DERP event trace 两项、Tailnet startup budget 一项）；不修改它们。

## 6. S31 OTA 构建与恢复
- macmini 使用 ESP-IDF `v6.1.1`（`source "$HOME/.espressif/tools/activate_idf_051e4c4.sh"`）、RISC-V GCC 15.2.0；`python3 fetch_repos.py` 校验固定依赖。S31 双槽使用 `partitions.ota6m.proposal.csv` 并启用 `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`。
- OTA 顺序复用 HTTP 连接，断连后按原三次尝试上限重拉同一分块；`6db083c` 的 148 项单测（含 5 项 localhost TCP 用例）及 S31 完整构建已通过。勿使用整套 `flash_args` 做应用 OTA。
- USB CDC：`python3 tools/mosaico_ota_update.py --port COM12`；maintenance 加 `--maintenance-sha <SHA256> --expected-version <版本>`；`--log <新文件>` 可选且独占写入。UART 不给板供电。
- 旧 GSJ2/GSJ3/GCT1/GCC1 只读识别；`debug gauge-legacy-recovery restore CONFIRM` 仅 CDC 单次恢复可信旧记录。GCC1 必须与 GCT1 配对，损坏或未知时保持阻断。
- Wave 1–3 构建和测试证据在 `.artifacts/mosaico/wave{1,2,3}/`；Wave 3 保留 App Server 桥接、S31 overlays 与台架。
- R91 `0.13.97-r91-gauge-trust`：有充电见证的满充（含 RawCC 清零）允许先显示估算；连续两窗同步后显示原生百分比；低压警示一律显示电压。Mac OTA 与 COM12 验收分别记录，未将软件发布当实机验收。
- `test_mosaico_boot_reload.py` 的 4 项旧签名断言已对齐；3 项已知基线夹具问题保留。其余绑定测试验证生产门控、复封与一次尝试。
