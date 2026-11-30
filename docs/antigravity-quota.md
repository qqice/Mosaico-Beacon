# Passive Antigravity quota for Mosaico Beacon

The collector consumes the [official Antigravity CLI status line](https://antigravity.google/docs/cli/statusline/) JSON from ordinary sessions. It does not invoke `agy`, `/usage`, Google HTTP endpoints, or your credentials. Only the four recognized quota windows cross the local spool boundary. Reset targets are absolute UTC times; the moving `reset_in_seconds` field does not count as a new observation.

## Opt in on the quota host

Install `tools/agy_quota.py` alongside the updated `tools/quota_service.py`. In the existing private service configuration, add `"agy_snapshot_path": "private/agy-latest.json"` using a local directory under the configuration directory that already exists. The feature works with no snapshot; AGY then returns `not_seen`. Do not change the device token or add a listener.

For AGY running on the quota host, configure the CLI's `statusLine` to run `python3 /absolute/tools/agy_quota.py --source /absolute/private/agy-latest.json capture`. Keep its normal status line via the setting `stack_with_default: true`. If a custom status line already exists, integrate the capture call into it rather than replacing it. The helper produces no extra text.

For AGY running on a different host, make `--source` a local private file and add the existing authenticated SSH alias and absolute service paths before `capture`:

```text
python /absolute/tools/agy_quota.py --source /absolute/private/agy-local.json --host quota-mac --remote-tool /absolute/tools/agy_quota.py --remote-snapshot /absolute/private/agy-latest.json capture
```

Use the path to the installed Python on the CLI host. Existing OpenSSH host trust and credentials are used in non-interactive mode. No new credentials or privileges are provisioned. A detached publisher sends only the bounded normalized snapshot on stdin to the atomic `ingest` command; it never sends the status line source payload. If the relay fails, a subsequent ordinary quota callback can retry after a 30-second cooldown even if the values have not changed. For an otherwise idle CLI, invoke the same command with `publish` instead of `capture` to retry the local spool directly. Slow or failed relays do not block the status line. There is no scheduled upstream polling or retry when the CLI is idle and no relay process is running.

To disable the feature, remove the status line hook and the server `agy_snapshot_path` option. Reuse your existing service restart/rollback path; the `/v2` clients continue to behave identically.

## Wire contract

`GET /v3/status` requires the existing device read token. It adds `server_epoch` (UTC seconds) and `agy` to the quota dashboard with `version: 3`. The dashboard `available` flag still describes Codex only; HTTP 200 can indicate that another provider has valid data. If none do, HTTP 503 still carries the independent provider states as JSON. No `/v3` write route is provided.

- `agy.state` is `not_seen`, `observed`, or `stale` (no distinct observation in 15 minutes). It does not guarantee server-side recency. `observed_epoch` is the first local observation of the current snapshot, not an upstream timestamp; `upstream_epoch` is null.
- Groups are `gemini` and `third_party`, with `5h` and `7d` windows. Each window has `state`, `remaining_bp` (0–10000 or null) and `reset_epoch` (Unix seconds or null). Real zero is known. Placeholder timestamps, unusable fractions, or missing buckets do not imply full quota.
- An `expired` window retains its historical `reset_epoch` but has null `remaining_bp`. A device can use `server_epoch` to continue checking expiry while disconnected without affecting the other windows.
