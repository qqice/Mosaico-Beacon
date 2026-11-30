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
- `tools/quota_service.py`、`tools/agy_quota.py`、`tools/api_credit_poll.py`：额度读接口、AGY 被动采集与 API 赠金。
- `tools/test_*.py`、`tools/preview_provider_quota.py`：离线验证与额度界面模拟器。
- `repos.json` 已固定 `qqice/microlink@c0d9ef69`，取代 `patches/microlink-idf61.patch`；整树 `a169a1e` 与旧补丁逐字节一致，`fetch_repos.py` 继续应用其余两份补丁。

## 3. 当前已完成进度
- Windows 迁移基线 `b4f9fd9` 留在 `backup/pre-orca-migration`；`aeffb76`、`b4f9fd9` 忽略私有与临时文件，不自动复制到其他 Worktree。
- `a0ad990`、`74c4f05`、`531cd40`：首份新额度唤醒转轮、引用文本边界和 OTA 数字进度。
- `17eac3a`、`d8a5280`、`55735bf`：Mac 钥匙串赠金采集、Credits 旁余额显示、app-server 管道回收。
- `28f7a17`、`aaba4e6`：兼容 v2 的 v3 多来源服务、Codex/AGY 额度页、DUAL/FOLLOW 可保存锁屏。
- 最近部署记录：R89 在 ota_1 验收为 VALID、R88 留在 ota_0；Mac Orca CLI 双窗口供数已验证（本轮未重查设备或服务）。
- 主机设置支持 `lock_view_follow`、`smart_keepalive`；锁屏 BLE 断言对齐 `gaugeHold`，两套离线测试动态发现 GCC。

## 4. 最小验证命令
在仓库根目录使用有 `pyserial` 的 Python（可用 ESP-IDF venv）；macOS 用 `python3`，Windows 在已激活的 venv 中用 `python` 替代：
```sh
python3 -m unittest discover -s tools -p test_mosaico_provider_view.py
python3 -m unittest discover -s tools -p test_mosaico_locked_refresh.py
python3 -m unittest discover -s tools -p test_mosaico_settings_console.py
```
编译器按 `CXX`（可执行文件名或路径）、`PATH` 中的 `riscv32-esp-elf-g++`、`IDF_TOOLS_PATH` 下的工具目录、`~/.espressif/tools`、Windows 的 `C:\Espressif\tools` 顺序查找。
macmini：ESP-IDF Python 3.13.5、自动发现的 RISC-V GCC 15.2.0，三组 2/6/8 项全通过；Windows 历史记录为改动前额度界面 2 项通过，本轮未在 Windows 重跑。
这些检查不等同于完整固件构建或上板验收。

## 5. 已知坑点与当前阻塞项
- `.worktreeinclude` 无复制条目；上述最小验证只需本机 Python/pyserial 和可发现的 C++17 工具链。
- 完整构建用 ESP-IDF 6.1.1；每个 Worktree 用 `fetch_repos.py` 按 `repos.json` 重建忽略的 `components/` 依赖，IDF 生成 `managed_components/`、`sdkconfig` 和构建输出。
- Mac 生产配置、AGY 快照、钥匙串与 OTA 签名材料不复制；独立联调按 `docs/macos-service.md`、`docs/antigravity-quota.md` 另行配置。
- AGY 现用 Mac Orca CLI 的状态栏；Chat/ACP 未验证可上报额度，无新快照时会老化，不能把它当主动轮询。
- MicroLink 迁移验证：75 项中 72 通过，3 项旧基线夹具失败已对照复现（DERP event trace 两项、Tailnet startup budget 一项）；不修改它们。

## 6. macmini 首次完整 S31 OTA 候选构建
- 固件源码基线 `89fff13`，ESP-IDF `v6.1.1`（`051e4c4`），RISC-V GCC 15.2.0。SPI 同时固定 v6.1/v6.1.1 的 SHA 和独立锚点；依赖校验在临时 Git index 中验证已声明的新增文件并拒绝额外漂移。
- 从仓库根目录运行；本次将 `89fff13` 用 `git archive` 解到 `$src`，按 `repos.json` 链接仓库内已校验的依赖，避免构建改写主工作树的组件锁文件。
```sh
base="$PWD/.artifacts/mosaico/macmini-v6.1.1"; src="$base/src"
source "$HOME/.espressif/tools/activate_idf_051e4c4.sh"
unset IDF_SKIP_DEPS
python3 fetch_repos.py
printf '%s\n' 'CONFIG_PARTITION_TABLE_CUSTOM_FILENAME="partitions.ota6m.proposal.csv"' 'CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y' > "$base/sdkconfig.ota-dual-v2.defaults"
IDF_PY_BUILD_JOBS=2 CMAKE_BUILD_PARALLEL_LEVEL=1 /usr/bin/time -p python3 "$IDF_PATH/tools/idf.py" --preview -C "$src/boards/mosaico" -B "$base/build" -DIDF_TARGET=esp32s31 "-DSDKCONFIG=$base/sdkconfig" "-DSDKCONFIG_DEFAULTS=$src/boards/mosaico/sdkconfig.defaults;$base/sdkconfig.ota-dual-v2.defaults" "-DPROJECT_VER=0.13.96-macmini-89fff13" build
```
- 拉取校验、构建均退出 0；构建耗时 124.47 秒。应用 `$base/build/Stopwatch-Mosaico.bin`（3,511,152 字节），SHA256 `1cc3d2842c79e9be2127d456dfcdbaa0f732c2ce28495a333173c81e4ff8e4c3`；S31、PSRAM-XIP、回滚配置、6 MiB 双槽及烧录产物已离线核验，见 `$base/build.log` 和 `$base/artifact-verification.txt`。
- Mac 曾发布较早的签名候选 `0.13.96-macmini-89fff13`（R90）；HTTP 401/200、完整镜像及 R89→R90 差分重放均通过，R89 已备份。旧固件经 DERP 逐块新建 TCP，实机差分在 74% 因 TCP 重试超时中止；当时未观察到服务重启，OTA 仅监听 Tailnet，Mac 与设备不在同一 LAN。终版合并包含 Wave 1–3、连接复用与等价 MicroLink pin；终版候选上线与 `ota_0 VALID` 实机结果以独立验收记录为准，不要使用整套 `flash_args`。
- USB CDC：`python3 tools/mosaico_ota_update.py --port COM12`；maintenance 加 `--maintenance-sha <SHA256> --expected-version <版本>`，`--log <新文件>` 可选且独占写入。旧供电参数仅兼容保留；UART 不给板供电。
- Wave 1 P0（`2f59e2e`、`80d2329`）：清理假 TTL、手动 OTA 死 API、文本夹具与死抓包装载器；保留验签、USB 会话及 Flash 检查、旧 `autoinstall` 读取。macmini IDF v6.1.1 S31 完整构建退出 0（121.88 秒，日志 `.artifacts/mosaico/wave1/build.log`）；102 项通过、1 项缺私有 CST92xx 参考而跳过。未签名、未发布或上板。
- Wave 2 P1：移除历史实验前向写入/签名和两个 quota 薄层；保留正常遥测与 `normal_mah` 两字段。旧 GSJ2/GSJ3/GCT1/GCC1 只读识别，`debug gauge-legacy-recovery restore CONFIRM` 仅 CDC 单次恢复可信旧记录；GCC1 必须与 GCT1 配对，损坏/未知保持阻断。IDF v6.1.1 S31 dual-v2 完整构建退出 0（121.82 秒），App 3,510,784→3,358,576 字节；179 项测试全过，证据 `.artifacts/mosaico/wave2/final-build/verification.txt`。未发布或上板。
- Wave 3 P2（构建基线 `f19ea0e`）：已退役 S3、网页 demo、一次性 ROM 迁移和 detools 非构建资料；保留 App Server 桥接、S31 overlays 与台架。5 项固定依赖校验、224 项单测、ASan/UBSan 差分 harness 全过；IDF v6.1.1 S31 dual-v2 完整构建 120.38 秒，`0.13.96-wave3` 为 3,358,544 字节，SHA256 `df74b5d6204990fefc73be2b79e897c9c0d29439c91e5278c3895157b709802c`，产物与证据在 `.artifacts/mosaico/wave3/verified/`。未签名、发布或上板。
- `ota-keepalive`（`6db083c`）已快进合入 `main`：Tailnet/LAN 的 OTA 顺序复用一条 HTTP 连接，断连后按原三次尝试上限重拉同一分块；Mac 服务已支持 HTTP/1.1，无需修改。148 项单测全过（含 5 项真实 localhost TCP 用例），macmini ESP-IDF v6.1.1 的 S31 dual-v2 完整构建退出 0（121.17 秒）；未发布或上板，DERP 实机提速待测。
