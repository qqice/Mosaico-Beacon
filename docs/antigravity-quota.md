# Passive Antigravity quota for Mosaico Beacon

The collector consumes the [official Antigravity CLI status line](https://antigravity.google/docs/cli/statusline/) JSON from ordinary sessions. It does not invoke `agy`, `/usage`, Google HTTP endpoints, or your credentials. The spool contains only the four recognized quota windows and their observation timestamp. Reset targets are absolute UTC times; `reset_in_seconds` alone is neither a quota value nor a valid confirmation.

## Opt in on the quota host

Install `tools/agy_quota.py` alongside `tools/quota_service.py`. In the existing private service configuration, add `"agy_snapshot_path": "private/agy-latest.json"` using a local directory under the configuration directory that already exists. The feature works with no snapshot; AGY then returns `not_seen`. Do not change the device token or add a listener.

For AGY running on the quota host, configure the CLI's `statusLine` to run `python3 /absolute/tools/agy_quota.py --source /absolute/private/agy-latest.json capture`. Keep its normal status line via the setting `stack_with_default: true`. If a custom status line already exists, integrate the capture call into it rather than replacing it. The helper produces no extra text.

For AGY running on a different host, make `--source` a local private file and add the existing authenticated SSH alias and absolute service paths before `capture`:

```text
python /absolute/tools/agy_quota.py --source /absolute/private/agy-local.json --host quota-mac --remote-tool /absolute/tools/agy_quota.py --remote-snapshot /absolute/private/agy-latest.json capture
```

Use the path to the installed Python on the CLI host. Existing OpenSSH host trust and credentials are used in non-interactive mode. No new credentials or privileges are provisioned. A detached publisher sends only the normalized v1 snapshot to the atomic `ingest` command; update the receiver helper as well so it applies unchanged confirmations. An acknowledged snapshot is not resent until its values change or its 60-second heartbeat advances. Failed sends of the same snapshot can retry on a later valid callback after a 30-second cooldown. Use `publish` instead of `capture` to retry manually without generating a new confirmation. Slow relays do not block the status line; nothing polls or retries on a timer while idle.

To disable the feature, remove the status line hook and the server `agy_snapshot_path` option. Reuse your existing service restart/rollback path; the `/v2` clients continue to behave identically.

## Freshness and local diagnostics

Capture and ingest write distinct, newer four-window values immediately. An unchanged sample advances the persisted `observed_epoch` only after at least 60 seconds and only if it contains at least one valid window (known or explicitly disabled). Missing or all-unknown quota, malformed input, out-of-order samples and failed writes do not advance confirmation or clear the prior snapshot.

On the capture host, `<snapshot>.health.json` is a best-effort, private sidecar. It records the last retained hook time (`last_callback_epoch`), valid parse time (`last_valid_epoch`), value change time (`last_changed_epoch`), and `last_result`: `changed`, `unchanged`, `no_quota`, `invalid_payload`, `write_error` or `relay_error`. Times are Unix seconds or null if not yet recorded. Routine callbacks are sampled every 60 seconds; first valid samples, real value changes and new error states can be recorded sooner. A write failure may still record a valid parse but cannot confirm the spool; a detached relay failure updates only the result. No raw input, identity, credentials or paths are recorded. The sidecar is never relayed or read by the HTTP service.

## Wire contract

`GET /v3/status` requires the existing device read token. It adds `server_epoch` (UTC seconds) and `agy` to the quota dashboard with `version: 3`. The dashboard `available` flag still describes Codex only; HTTP 200 can indicate that another provider has valid data. If none do, HTTP 503 still carries the independent provider states as JSON. No `/v3` write route is provided.

- `agy.state` is `not_seen`, `observed`, or `stale` (last persisted confirmation is over 900 seconds old). The existing `observed_epoch` carries that confirmation time, bounded by `server_epoch` for firmware freshness checks. It does not imply a Google refresh; `upstream_epoch` remains null. Neither `/v2` nor `/v3` gains any fields.
- Groups are `gemini` and `third_party`, with `5h` and `7d` windows. Each window has `state`, `remaining_bp` (0–10000 or null) and `reset_epoch` (Unix seconds or null). Real zero is known. Placeholder timestamps, unusable fractions, or missing buckets do not imply full quota.
- An `expired` window retains its historical `reset_epoch` but has null `remaining_bp`. A device can use `server_epoch` to continue checking expiry while disconnected without affecting the other windows.
