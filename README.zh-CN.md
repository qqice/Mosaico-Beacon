# Mosaico Beacon

[English](README.md) | **简体中文**

[![S31 固件构建](https://github.com/qqice/Mosaico-Beacon/actions/workflows/firmware-build.yml/badge.svg?branch=main)](https://github.com/qqice/Mosaico-Beacon/actions/workflows/firmware-build.yml)

Mosaico Beacon 是 **ESP-Mosaico V1.0 / ESP32-S31** 的 Codex、Antigravity
额度、用量历史和会话监视器。设备通过 LAN 或 Tailscale 访问已认证的主机服务，
不作为 Codex Micro 控制器使用。

- [板级功能、原厂布局与受保护的仅应用部署](docs/mosaico.md)
- 主机服务：[macOS](docs/macos-service.md)、[LAN](docs/lan-service.md)、
  [Tailscale](docs/tailscale.md) 与 [Antigravity 额度](docs/antigravity-quota.md)
- [历史与缺测数据说明](docs/history.md)
- [签名 OTA](docs/mosaico-ota.md) 与 [可选差分 OTA](docs/mosaico-delta-ota.md)

## 构建

激活含 ESP32-S31 工具链的 ESP-IDF v6.1.1 后，在仓库根目录运行：

~~~sh
python3 fetch_repos.py
idf.py --preview -C boards/mosaico build
~~~

上述命令使用板级原厂布局默认值。若要为已部署的 `mosaico-dual-v2` 设备构建
回滚版本，需显式选择 `partitions.ota6m.proposal.csv` 并打开 bootloader 回滚：

~~~sh
out="$PWD/.artifacts/mosaico/dual-v2"
mkdir -p "$out"
printf '%s\n' 'CONFIG_PARTITION_TABLE_CUSTOM_FILENAME="partitions.ota6m.proposal.csv"' \
  'CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y' > "$out/sdkconfig.defaults"
idf.py --preview -C boards/mosaico -B "$out/build" \
  "-DSDKCONFIG=$out/sdkconfig" \
  "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;$out/sdkconfig.defaults" build
~~~

应用产物为 `Stopwatch-Mosaico.bin`，构建产物未签名。已部署双槽设备应按签名 OTA
流程更新非活动应用槽，常规更新不烧写 bootloader、分区表或 OTA 选择数据。

## 主机服务与兼容身份

`tools/quota_service.py` 复用 `tools/stopwatch_bridge.py` 中的 Codex App Server
客户端。OTA 工程名 `Stopwatch-Mosaico` 和 BLE 身份 `Codex Micro` 保留。
旧 StopWatch ESP32-S3 固件与发布工具可从 Git 历史查看，不进入当前构建。

## 署名与许可证

本项目独立维护，采用 [MIT 许可证](LICENSE)，基于
[xuruiray/Stopwatch-Micro](https://github.com/xuruiray/Stopwatch-Micro)，并参考非官方
兼容实现 [imliubo/codex-micro-4-core2](https://github.com/imliubo/codex-micro-4-core2)。
Dissipative-ATLAS 负责硬件集成，OpenAI Codex 参与 AI 辅助工程。
依赖版本与署名见 [第三方声明](THIRD_PARTY_NOTICES.md)。

本项目不是 OpenAI、Codex、Work Louder 或 M5Stack 的官方产品，兼容协议并非稳定公共 API。
