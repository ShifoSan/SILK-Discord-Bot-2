# AoT Revolution Value List Auto-Updater

`auto-update.py` keeps the MongoDB `silk_bot.value_list` collection in sync with the live AoT Revolution values API without overwriting manual fields or deleting historical entries.

## How It Works

- **API source**: Fetches item data from `https://aotrevolution.com/api/items/bootstrap` (with automatic fallback to `https://aotrevolution.com/api/items` if bootstrap fails or lacks items).
- **Change detection (`silk_bot.value_list_meta`)**: Computes a fingerprint from the latest `value_history` timestamp, `meta.updated`, item count, and a canonical payload hash. `silk_bot.value_list` is updated only when:
  - no prior sync state exists,
  - the fingerprint changed (i.e., `/changes` / payload updated),
  - at least 24 hours have passed since `last_full_sync_at`, or
  - `--force` is passed.
  Otherwise, it logs that no update is needed and exits `0` without modifying `silk_bot.value_list`.
- **Matching & field mapping**:
  - Matches existing documents case-insensitively by trimmed `Item` name, disambiguating duplicate names (such as `Perk +10` vs `Perk +0` vs `Black Flash Aura`, and `Shop` vs `Raid & Mission Drops` shards) using category/subcategory metadata and `source_id` when present.
  - Calculates `Value_Viz` and `Value_Scroll` dynamically from `meta.vizard_keys` and `meta.scroll_keys` (falling back to defaults if `meta` is unavailable).
  - Title-cases API `trend` into `Rate Of Change`, deriving `Rising` or `Dropping` when `trend` is `"stable"` and numeric `value != prev`.
  - Parses `Tax_Gold` and `Tax_Gem` from tax strings (supports commas, decimals, and `k`/`m`/`b` suffixes; uses the lower bound on ranges such as `384k-768k Gold`; defaults unitless values such as `58k` to Gold). Preserves existing DB tax values when API tax is missing or unparseable.
  - Preserves existing DB `Category` and `Rarity` on matched items. For new items, maps API categories into the existing DB categories and preserves API `Rarity` (including `"Divine"`).
- **Safety guarantees**:
  - Preserves extra DB-only fields (such as `image_link`).
  - Never auto-deletes DB items that are missing from the API.
  - Validates a non-empty API response before touching MongoDB.
  - Never echoes `MONGO_URI` or credentials.

## Setup

Requires **Python 3.12**.

1. Install dependencies (optionally inside a virtual environment):

   ```bash
   python3.12 -m venv .venv
   source .venv/bin/activate
   python -m pip install -r requirements-updater.txt
   ```

2. Create a local `.env` file (restricted to your user) with a MongoDB connection URI placeholder replaced by your real credentials:

   ```bash
   cat > .env <<'EOF'
   MONGO_URI="mongodb+srv://<username>:<password>@<cluster>.mongodb.net/?retryWrites=true&w=majority"
   EOF
   chmod 600 .env
   ```

   `auto-update.py` checks the `MONGO_URI` environment variable first and falls back to `.env` (or the path given to `--env-file`).

## CLI Usage

```bash
# Normal run (skips writing if unchanged and < 24h since last full sync)
python3 auto-update.py

# Preview changes without writing to MongoDB
python3 auto-update.py --dry-run

# Force a full sync even if change detection shows no updates
python3 auto-update.py --force

# Enable verbose logging
python3 auto-update.py --verbose

# Full preview against live data with detailed logs
python3 auto-update.py --dry-run --force --verbose

# Use a custom env file and request timeout (seconds)
python3 auto-update.py --env-file /path/to/.env --timeout 30
```

| Flag | Description |
| --- | --- |
| `--dry-run` | Run fetch, change detection, and diffing without writing to `value_list` or `value_list_meta`. |
| `--force` | Bypass change-detection short-circuiting and perform a full sync evaluation. |
| `--verbose` | Enable more detailed logging output. |
| `--env-file` | Path to a `.env` file containing `MONGO_URI` (optional override). |
| `--timeout` | HTTP request timeout in seconds (optional override). |

## Scheduling Options

### 1. GitHub Actions (Recommended for Zero Maintenance)

This repository includes [`.github/workflows/auto-update.yml`](../.github/workflows/auto-update.yml), which:

- Runs every 30 minutes (`*/30 * * * *`) — safe and lightweight because `auto-update.py` skips DB writes unless `/changes` updated or 24 hours elapsed.
- Supports manual runs via **Actions → Auto-Update Value List → Run workflow** with optional `force` and `dry_run` boolean inputs.
- Uses least-privilege `permissions: contents: read`, a `concurrency` group to avoid overlapping writes, Python 3.12 with pip caching, and a 5-minute job timeout.

To enable it:

1. Open your GitHub repository → **Settings → Secrets and variables → Actions**.
2. Click **New repository secret**.
3. Set **Name** to `MONGO_URI` and **Value** to your MongoDB connection string.
4. Trigger a manual test run with `dry_run` checked to verify connectivity without modifying MongoDB.

> Note: GitHub may delay scheduled workflows slightly during peak load and pauses schedules on public repositories after 60 days of no repository activity.

### 2. Crontab (Linux / VPS)

Open your crontab with `crontab -e` and add a job running every 30 minutes (or `*/15 * * * *` if you want faster pickup):

```cron
# Every 30 minutes (prevents overlapping runs with flock)
*/30 * * * * /usr/bin/flock -n /tmp/aotr-auto-update.lock /path/to/repo/.venv/bin/python /path/to/repo/auto-update.py >> /var/log/aotr-auto-update.log 2>&1
```

Replace `/path/to/repo` with your actual checkout directory (ensure `/path/to/repo/.env` has mode `600`, or pass `--env-file /path/to/.env` explicitly).

To prevent the log file from growing unbounded, add `/etc/logrotate.d/aotr-auto-update`:

```conf
/var/log/aotr-auto-update.log {
    weekly
    rotate 4
    compress
    missingok
    notifempty
    copytruncate
}
```

### 3. Optional `systemd` Timer

For servers managed with `systemd`, create a service and timer pair (example user or system units):

`/etc/systemd/system/aotr-auto-update.service`:

```ini
[Unit]
Description=AoT Revolution Value List Auto-Updater
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=youruser
WorkingDirectory=/path/to/repo
ExecStart=/path/to/repo/.venv/bin/python /path/to/repo/auto-update.py
TimeoutStartSec=300
```

`/etc/systemd/system/aotr-auto-update.timer`:

```ini
[Unit]
Description=Run AoT Revolution Value List Auto-Updater every 30 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=30min
Persistent=true

[Install]
WantedBy=timers.target
```

Enable and start the timer:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now aotr-auto-update.timer
```

Check logs with `journalctl -u aotr-auto-update.service -n 50`.

## Security Notes

- **Rotate exposed credentials**: If a real MongoDB Atlas URI or password was ever pasted into chat, logs, or a commit, rotate that database user's password in Atlas immediately and update `.env` and the `MONGO_URI` GitHub secret.
- **Least-privilege DB user**: Grant the updater's MongoDB user access only to the `silk_bot` database (`value_list` and `value_list_meta`).
- **Keep secrets and backups out of Git**: Never commit `.env` or `value_list_backup.json`. Recommended `.gitignore` entries:

  ```gitignore
  .env
  .env.*
  value_list_backup.json
  __pycache__/
  *.pyc
  .venv/
  ```
