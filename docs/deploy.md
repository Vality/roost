# Deploying Roost as a service

## Quick start

```bash
cd ~/code/roost
uv venv .venv && uv pip install -e ".[dev]"     # or: uv sync
.venv/bin/roost init                            # writes ./roost.yaml
$EDITOR roost.yaml                              # set mission, birds, models, token
.venv/bin/roost doctor                          # show the effective config + tools
.venv/bin/roost serve                           # http://127.0.0.1:8787
```

`roost serve` starts the scheduler loop and the HTTP API. `roost acp` is the
stdio endpoint for editors. Both read the same config and store.

## systemd (user unit)

A template unit is provided at `deploy/roost.service`. Install it as a user
service:

```bash
mkdir -p ~/.config/systemd/user
cp deploy/roost.service ~/.config/systemd/user/roost.service
# edit WorkingDirectory / ExecStart / Environment if your paths differ
systemctl --user daemon-reload
systemctl --user enable --now roost
journalctl --user -u roost -f
```

The unit sets `Restart=on-failure`, runs `roost serve --config roost.yaml`, and
reads an optional `EnvironmentFile` at `%h/.config/roost/env` (put
`ROOST_API_KEY` and `ROOST_TOKEN` there — keep it `chmod 600`).

A system-wide unit works the same way with `User=roost` and a dedicated
unprivileged account (`useradd --system --home /var/lib/roost roost`).

## Configuration checklist

- `server.host`: `127.0.0.1` unless clients on other hosts need it; if you bind
  wider, set `server.token` (or `ROOST_TOKEN`).
- `providers.<name>.base_url`: the LLM endpoint (on this box
  `http://127.0.0.1:4000`, LiteLLM).
- `providers.<name>.api_key_env` / `api_key`: the key for that endpoint.
- `store_path`: where the SQLite feed lives (relative paths resolve next to the
  config).
- `sandbox.profile`: `bwrap` (default), `nspawn`, `host` or `none`.
- `classifier.enabled`: keep `true` in production; `fail_closed: true`.
- `run.mode` and per-bird `nudge.interval`: how often birds wake.
- `budget.prompt_budget_pct` / `context_size`: the per-call prompt cap.

## Sandbox notes

- **bwrap** needs no root. The branch `cwd` is bound at `/work`; system dirs are
  read-only; `/tmp` is private; network is off unless `sandbox.network: true`.
- **nspawn** needs root and an image (`sandbox.nspawn_image`); without root the
  runner falls back to bwrap.
- **host** runs `sudo -n -u <host_user>` — grant that user passwordless sudo for
  the roost command if you use it.
- **none** runs as the service user in the working directory — use only for
  development.

## Retention

`retention.max_log_bytes` (default 4 GiB) and `retention_days` bound the store;
`roost doctor` shows the store path. Back up the SQLite file (WAL) like any other
service database.

## Health

`GET /api/health` (no auth) and `GET /` (status page) are the quick checks.
`journalctl --user -u roost` shows structured logs (stderr).
