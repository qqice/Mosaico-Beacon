# Antigravity quota for Mosaico Beacon

The collector consumes the [official Antigravity CLI status line](https://antigravity.google/docs/cli/statusline/) JSON from ordinary sessions. It does not invoke `agy`, `/usage`, Google HTTP endpoints, or your credentials. The spool contains only the four recognized quota windows and their observation timestamp. Reset targets are absolute UTC times; `reset_in_seconds` alone is neither a quota value nor a valid confirmation.

## Opt in on the quota host

Install `tools/agy_quota.py` alongside `tools/quota_service.py`. In the existing private service configuration, add `"agy_snapshot_path": "private/agy-latest.json"` using a local directory under the configuration directory that already exists. The feature works with no snapshot; AGY then returns `not_seen`. Do not change the device token or add a listener.

For AGY running on the quota host, configure the CLI's `statusLine` to run `python3 /absolute/tools/agy_quota.py --source /absolute/private/agy-latest.json capture`. Keep its normal status line via the setting `stack_with_default: true`. If a custom status line already exists, integrate the capture call into it rather than replacing it. The helper produces no extra text.

For AGY running on a different host, make `--source` a local private file and add the existing authenticated SSH alias and absolute service paths before `capture`:

```text
python /absolute/tools/agy_quota.py --source /absolute/private/agy-local.json --host quota-mac --remote-tool /absolute/tools/agy_quota.py --remote-snapshot /absolute/private/agy-latest.json capture
```

Use the path to the installed Python on the CLI host. Existing OpenSSH host trust and credentials are used in non-interactive mode. No new credentials or privileges are provisioned. A detached publisher sends only the normalized v1 snapshot to the atomic `ingest` command; update the receiver helper as well so it applies unchanged confirmations. An acknowledged snapshot is not resent until its values change or its 60-second heartbeat advances. Failed sends of the same snapshot can retry on a later valid callback after a 30-second cooldown. Use `publish` instead of `capture` to retry manually without generating a new confirmation. Slow relays do not block the status line; the passive collector does not poll or retry on a timer while idle.

To disable the feature, remove the status line hook and the server `agy_snapshot_path` option. Reuse your existing service restart/rollback path; the `/v2` clients continue to behave identically.

## Freshness and local diagnostics

Passive capture and ingest write distinct, newer four-window values immediately. An unchanged passive sample advances the persisted `observed_epoch` only after at least 60 seconds and only if it contains at least one valid window (known or explicitly disabled). Missing or all-unknown quota, malformed input, out-of-order samples and failed writes do not advance confirmation or clear the prior snapshot.

An old process can emit cached quota with a new observation time. Passive writes reject a reset that moves back by more than 60 s while its previous window is still live, a live 5h slot replaced by an expired one, or a live 5h slot that becomes unknown without evidence of progress in another live slot (consumption, a forward reset, or newly live data). A rejected regression leaves the snapshot and its confirmation time intact and returns success to the hook or relay.

`<snapshot>.health.json` is a best-effort, private sidecar. It records the last retained hook time (`last_callback_epoch`), valid parse time (`last_valid_epoch`), value change time (`last_changed_epoch`), and `last_result`: `changed`, `unchanged`, `no_quota`, `invalid_payload`, `write_error`, `relay_error` or `stale_regression`. Times are Unix seconds or null if not yet recorded. Routine callbacks are sampled every 60 seconds; first valid samples, real value changes and new error states can be recorded sooner. A write failure may still record a valid parse but cannot confirm the spool; a detached relay failure or rejected regression updates only the result. No raw input, identity, credentials or paths are recorded. The sidecar is never relayed or read by the HTTP service.

## Optional active refresh on the macOS quota host

Passive collection remains independent. Deploy this only with separate approval, under the logged-in AGY user, using absolute paths; install `agy_refresh.py` and the matching `agy_quota.py` together. Use one scheduler state file and its sibling `.lock` for all local triggers that share an account/snapshot. The state and snapshot must be separate files with existing parent directories.

```sh
/absolute/python3 /absolute/tools/agy_refresh.py mark --state /absolute/private/agy-refresh.json
/absolute/python3 /absolute/tools/agy_refresh.py tick --state /absolute/private/agy-refresh.json --source /absolute/private/agy-latest.json --agy /absolute/agy
```

**A — Stop and 5h reset.** Merge only this named group into the existing [global hooks file](https://antigravity.google/docs/hooks) at `~/.gemini/config/hooks.json`; preserve other groups and the normal status line. The hook returns 0 without reading stdin, starting AGY, relaying markers, or asking the agent to continue. It skips self-triggered calls and lock contention. Orca ACP hook coverage is not assumed.

```json
{
  "mosaico-agy-refresh-stop": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/absolute/python3 /absolute/tools/agy_refresh.py mark --state /absolute/private/agy-refresh.json",
            "timeout": 1
          }
        ]
      }
    ]
  }
}
```

An observation at or after Stop with a live window consumes that marker. Each raw, known 5h window independently creates a pending reset at `reset_epoch + 60` or later, even if it was already expired when observed. Pending resets are deduplicated by slot and reset time. Only a later reset that is still in the future clears that slot's pending boundary. Disabled/unknown slots and 7d windows never generate reset triggers.

**B — idle fallback (off by default).** Add `--fallback-enabled` to the `tick` arguments to opt in. It persists a new 20–30 minute deadline (25 min ±20%) at initialization and after each due check; it skips a launch if the snapshot has a live window and was confirmed within 900 s. Sleep or a missed deadline never causes catch-up launches. This does not guarantee a continuously fresh display.

**User LaunchAgent template** (`~/Library/LaunchAgents/de.qqice.mosaico-agy-refresh.plist` after approval). The 60 s interval schedules a local check, not unconditional AGY startup. If logging to a file, use a local private path and rotate the sanitized summaries; do not enable PTY or hook-input logging.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>de.qqice.mosaico-agy-refresh</string>
  <key>ProgramArguments</key>
  <array>
    <string>/absolute/python3</string>
    <string>/absolute/tools/agy_refresh.py</string>
    <string>tick</string>
    <string>--state</string>
    <string>/absolute/private/agy-refresh.json</string>
    <string>--source</string>
    <string>/absolute/private/agy-latest.json</string>
    <string>--agy</string>
    <string>/absolute/agy</string>
  </array>
  <key>StartInterval</key>
  <integer>60</integer>
</dict>
</plist>
```

**Launch limits and failure handling.** All triggers share one nonblocking process lock, a 600 s start-to-start cooldown, and at most 48 starts in a rolling 24 h. Attempts are charged before launch, including crashes and timeouts. Consecutive failures wait 10/20/40/80 min; the fifth or an explicit login failure, throttling, or incompatibility signal pauses for 24 h. A startup signed-out banner can precede successful keyring authentication and is not evidence of an authentication failure. A run that reaches its deadline is `timeout`; an early exit without a recognized terminal error or a sample is normally `child_exit`. HTTP 401 and explicit authentication-required, throttling and incompatibility errors still pause immediately. After a pause one attempt is allowed; another failure pauses again. A corrupt scheduler state blocks active launches without affecting passive collection. Preserve the state and lock across restarts; investigate `state_error` before restoring state so the cooldown, attempts and pause are not accidentally reset.

On 2026-12-02 at 01:09:11 (UTC+08), the old 20 s runner recorded `login` after 21,294 ms. The CLI logged startup signed-out hints followed by successful local OAuth at 01:09:12, with no observed 401 or terminal authentication error before shutdown. The old deadline path treated the earlier hint as fatal; the reason no usable quota sample arrived is not established.

The scheduler state retains `last_result` (a fixed enum), `last_run_epoch` (the attempt's UTC start time), and `last_latency_ms` (elapsed milliseconds through cleanup and publication). For example, `ok` means a valid changed or initial snapshot was published, and `renewed` means its four values stayed the same. An attempt is recorded as `interrupted` with zero latency before launch, so a crash still leaves a charged attempt. Idle ticks do not erase the result. Older v1 state without these fields is accepted. Raw TUI output and credentials are never included in this state.

**Isolation and confirmation.** The executor starts official AGY in a new session with a PTY and a per-run working directory containing only its temporary settings initially. Its `--settings` overrides only the [status line](https://antigravity.google/docs/cli/statusline/), routing capture to a temporary local spool. It waits up to 30 s, never writes to the terminal, and does not run `/usage` or inspect credentials. Before publishing, it sends SIGTERM, then SIGKILL if the process group still exists, and reaps the direct child. It does not save TUI output; logs contain only result categories, latency and window counts.

Active candidates must be newer than the current local observation, have at least one live window, and preserve known slots and usable coverage. They reject expired known 5h slots and backward resets, but can restore expired slots with fresh windows. The scheduler and opt-in `ingest --active` recheck this under the same snapshot lock used by passive writers. Unchanged valid four-window values may advance `observed_epoch` even within the passive 60 s heartbeat; same-second/older samples cannot overwrite. Neither mode sets `upstream_epoch`: a local callback does not prove a new upstream fetch.

Before enabling publication to the actual quota path, point both the test LaunchAgent and its optional hook at a separate state/isolated snapshot pair; verify under the real LaunchAgent identity across a 5h reset and confirm no process residue or interference with passive capture. Do not send test model prompts. To roll back active refresh, unload only the new LaunchAgent and remove only its named hook group; keep existing passive settings.

## Wire contract

`GET /v3/status` requires the existing device read token. It adds `server_epoch` (UTC seconds) and `agy` to the quota dashboard with `version: 3`. The dashboard `available` flag still describes Codex only; HTTP 200 can indicate that another provider has valid data. If none do, HTTP 503 still carries the independent provider states as JSON. No `/v3` write route is provided.

- `agy.state` is `not_seen`, `observed`, or `stale` (last persisted confirmation is over 900 seconds old). The existing `observed_epoch` carries that confirmation time, bounded by `server_epoch` for firmware freshness checks. It does not imply a Google refresh; `upstream_epoch` remains null. Neither `/v2` nor `/v3` gains any fields.
- Groups are `gemini` and `third_party`, with `5h` and `7d` windows. Each window has `state`, `remaining_bp` (0–10000 or null) and `reset_epoch` (Unix seconds or null). Real zero is known. Placeholder timestamps, unusable fractions, or missing buckets do not imply full quota.
- An `expired` window retains its historical `reset_epoch` but has null `remaining_bp`. A device can use `server_epoch` to continue checking expiry while disconnected without affecting the other windows.
