---
name: system-health-check
description: Runs the daily health check on the owner's machines and writes a short report. Use for the scheduled daily check, or when asked whether a system is healthy, what changed, why a machine is slow, hot or full, or about failed services, pending updates, backups or failed logins.
---

# System health check

## Daily check

1. Call `run_health_check` once. It collects the data, applies the thresholds and compares with the last snapshot.
2. If a finding is ongoing or a value looks odd, call `get_health_history` to see when it started.
3. Write the report in the format below.
4. Call `save_health_report` with it, then give the same report as your reply.

If `run_health_check` fails, report the error and stop. Never write a report from memory or from an old snapshot.

For a specific question, call `run_health_check`, answer the question directly, and skip the report.

## Reading the results

- Use the severity the tool returns. Don't raise or lower it. If a threshold seems wrong, suggest a change to `config/health.json`.
- `unknown` means the check did not run. Never describe it as healthy.
- `could_not_recheck` means an earlier problem may still be there. Never describe it as resolved.
- `not_configured` is a gap in setup. Mention it in one line.
- `changes: null` means this is the first snapshot. Say there is nothing to compare with yet.
- `estimated_days_to_full` is a straight-line estimate. Call it an estimate.
- A host with `always_on: false` that can't be reached is probably asleep. Give its `last_seen` time and don't treat it as a fault.
- Connect findings only when the data supports it, such as a full disk alongside a failed service. Say "may be related" unless it is certain.

## Report format

```
# Health check: <date>

**<Healthy | Warning | Critical | Incomplete>**: <one sentence with the most important fact>

## Needs action
- **<host>: <problem>.** <Why it matters.> New today | since <date>
  Fix: `<command>`

## Changed since <date>
- <resolved, worsened or improved items>

## Not checked
- <unknown, could_not_recheck and not_configured items, with the reason>
```

- Use "Incomplete" when the overall status is `unknown`.
- List critical items first. Leave out any empty section.
- On a healthy day, the heading and the status line are the whole report.
- Don't list normal readings.

## Suggested fixes

- Start with a command that only looks, such as `systemctl status <unit>` or `sudo du -xh / --max-depth=2`, unless the cause is already clear.
- Label any command that deletes data, reboots or stops a service, and say what it affects.
- Never suggest turning off a firewall, a login check or updates to clear a warning.
