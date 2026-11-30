# Mosaico Beacon

**English** | [简体中文](README.zh-CN.md)

[![S31 firmware build](https://github.com/qqice/Mosaico-Beacon/actions/workflows/firmware-build.yml/badge.svg?branch=main)](https://github.com/qqice/Mosaico-Beacon/actions/workflows/firmware-build.yml)

Mosaico Beacon is a standalone Codex and Antigravity quota, usage-history, and
session monitor for **ESP-Mosaico V1.0 / ESP32-S31**. The device obtains quota
and history from an authenticated host service over LAN or Tailscale. It is
a monitor, not a Codex Micro controller.

- [Board capabilities, factory profile, and guarded app-only deployment](docs/mosaico.md)
- Host setup: [macOS](docs/macos-service.md), [LAN](docs/lan-service.md),
  [Tailscale](docs/tailscale.md), and [Antigravity quotas](docs/antigravity-quota.md)
- [History and missing-data semantics](docs/history.md)
- [Signed OTA](docs/mosaico-ota.md) and [optional Delta OTA](docs/mosaico-delta-ota.md)

## Build

Activate ESP-IDF v6.1.1 with the ESP32-S31 toolchain, then run from the
repository root:

~~~sh
python3 fetch_repos.py
idf.py --preview -C boards/mosaico build
~~~

The command uses the board's factory-profile defaults. For a rollback-enabled
build matching an installed `mosaico-dual-v2` device, explicitly select
`partitions.ota6m.proposal.csv` and enable bootloader rollback:

~~~sh
out="$PWD/.artifacts/mosaico/dual-v2"
mkdir -p "$out"
printf '%s\n' 'CONFIG_PARTITION_TABLE_CUSTOM_FILENAME="partitions.ota6m.proposal.csv"' \
  'CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y' > "$out/sdkconfig.defaults"
idf.py --preview -C boards/mosaico -B "$out/build" \
  "-DSDKCONFIG=$out/sdkconfig" \
  "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;$out/sdkconfig.defaults" build
~~~

The app is `Stopwatch-Mosaico.bin`. This is an unsigned build artifact. On
an existing dual-slot deployment, use the signed OTA procedure for the
inactive app slot; do not flash the generated bootloader, table, or OTA
selection data as part of a routine app update.

## Host service and compatibility

`tools/quota_service.py` uses the Codex App Server client provided by
`tools/stopwatch_bridge.py`. The OTA project name `Stopwatch-Mosaico` and BLE
identity `Codex Micro` are retained for compatibility. The legacy StopWatch
ESP32-S3 firmware and release tooling are available in Git history, not the
current build.

## Attribution and license

This independent MIT-licensed project builds on
[xuruiray/Stopwatch-Micro](https://github.com/xuruiray/Stopwatch-Micro) and
references the unofficial BLE implementation
[imliubo/codex-micro-4-core2](https://github.com/imliubo/codex-micro-4-core2).
Dissipative-ATLAS handled hardware integration, with AI-assisted engineering
from OpenAI Codex. See [third-party notices](THIRD_PARTY_NOTICES.md) for
dependency revisions and attribution.

This is not an official OpenAI, Codex, Work Louder, or M5Stack product.
The compatibility protocol is not a stable public API.
