# Healthopotamus 🦛

> Puts your health and fitness data into **one local SQLite database** you own, so you can ask questions across all of it, from the command line or from Claude.

| Source | Status | How |
|---|---|---|
| **Oura Ring** | ✅ working | Official API v2 (OAuth2), scheduled sync |
| **Jefit** | ✅ working | Open Training API (personal access token, needs Elite), scheduled sync |
| **Cronometer** | ✅ working | Daily nutrition CSV export, `healthopotamus import` |
| **MyFitnessPal** | 🚧 planned | Premium CSV export (website → emailed zip) |
| Smart scale (weight, body composition) | ✅ working | Fitdays-style `BodyFatScale…csv` export (e.g. 1byone), `healthopotamus import` |
| MCP server for Claude | 🚧 next | Read-only queries over the database |

## Privacy

- Your data stays on your machine. The only network calls go to the official APIs of the sources you turn on (currently `api.ouraring.com`).
- The database, tokens, config and raw exports live in a **data directory outside this repo**, so nothing personal can be committed by mistake:
  - Windows: `%LOCALAPPDATA%\healthopotamus\`
  - Linux / Raspberry Pi / macOS: `~/.local/share/healthopotamus/` (or `$XDG_DATA_HOME`)
  - Override with `HEALTHOPOTAMUS_DATA_DIR`.
- Contributors: the repo ships a [gitleaks](https://github.com/gitleaks/gitleaks) pre-commit hook. Turn it on with `pip install pre-commit && pre-commit install`. Test fixtures are synthetic. Never commit real exports.

## Install

Requires Python 3.11 or newer. Ingest and storage use only the standard library.

```bash
git clone <this repo> && cd healthopotamus
python -m venv .venv
.venv/Scripts/activate      # Windows;  source .venv/bin/activate  elsewhere
pip install -e .
healthopotamus init             # creates the data directory, config.toml and health.db
```

## Connect Oura

Oura retired personal access tokens in December 2025, so you need your own (free) API application. Without approval from Oura it is limited to 10 users, which is plenty for personal use.

1. Go to <https://cloud.ouraring.com/oauth/applications> and create an application.
   - **Redirect URI:** `http://localhost:8765/callback`
2. Put the client ID and secret into `config.toml` in your data directory (`healthopotamus init` prints the path). You can set `OURA_CLIENT_ID` / `OURA_CLIENT_SECRET` environment variables instead.
3. Run `healthopotamus oura login`. Approve access in the browser window that opens.
   - On a headless machine (e.g. a Pi over SSH), use `healthopotamus oura login --no-browser`. Open the printed URL on any device, approve, and paste back the URL you get redirected to. It's fine if that page fails to load.
4. Run `healthopotamus sync`. The first run backfills all your history. Later runs re-fetch only the last 7 days, because Oura revises recent data.

Oura refresh tokens are single-use. The app saves each new one before using it, so a crash mid-sync can't lock you out. If you're ever asked to log in again, just rerun step 3.

## Connect Jefit

Jefit's [Open Training API](https://www.jefit.com/open-training-api.txt) is in beta and requires a **Jefit Elite** subscription.

1. Create a token at <https://www.jefit.com/my-jefit/settings/api-tokens>. Choose **Read-only**, because Healthopotamus never writes to Jefit.
2. Add it to `config.toml` under `[jefit]` as `token = "jfit_pat_..."`, or set `JEFIT_TOKEN`.
3. Run `healthopotamus sync`. The first run pulls your whole workout history.

Each workout gets a category (`push`, `pull`, `legs`, `upper`, `lower`, `full_body`, `mixed`, `cardio`). It comes from the routine day's name, or, for workouts not tied to a routine day, from the body parts you trained. Override a day name in `[jefit.categories]`.

Weights are stored in pounds, as Jefit sends them; the views add kg. One-arm and other per-side exercises count both sides, like Jefit does. `volume_lb` covers working sets only. `total_volume_lb` includes warm-ups and matches Jefit's own workout total.

## Import files

```bash
healthopotamus import dailysummary.csv      # Cronometer "Daily Nutrition" export
healthopotamus import BodyFatScale*.csv     # smart-scale export (weight + body composition)
```

The file type is detected from its columns. Importing a newer export replaces the same days instead of duplicating them, and the original file is kept in your data directory.

## Use it

```bash
healthopotamus status
healthopotamus sql "SELECT day, sleep_score, readiness_score, avg_hrv_ms, resting_hr_bpm FROM daily ORDER BY day DESC LIMIT 14"
healthopotamus sql "SELECT strftime('%Y-%m', day) month, ROUND(AVG(avg_hrv_ms),1) hrv FROM daily GROUP BY month"
```

`sql` opens the database read-only, so queries can't modify anything.

### Main views

| View | One row per | Highlights |
|---|---|---|
| `daily` | day | Everything merged: recovery (Oura), training (Jefit), nutrition, body |
| `jefit_workout` | workout | category, routine day, duration, working sets, volume |
| `jefit_set` | set | exercise, body part, set type, weight (lb/kg), reps, cardio duration/distance |
| `nutrition_day` | day | calories, macros, fiber, sodium, caffeine, alcohol |
| `body_measurement` | weigh-in | weight (lb/kg), body fat %, lean and muscle mass, visceral fat, water, BMR |
| `body_day` | day | the day's first weigh-in (usually the morning one) |
| `oura_daily` | day | sleep, readiness and activity scores, sleep stages, HRV, resting HR, steps, temperature |
| `oura_sleep_period` | sleep period | main sleep, naps and rests |
| `oura_main_sleep` | day | the night's main sleep |
| `oura_workout` | workout | Oura-detected or logged workouts |

## Schedule it

- **Linux / Pi:** a cron entry such as `15 * * * * /path/to/.venv/bin/healthopotamus sync >> ~/.local/share/healthopotamus/sync.log 2>&1`
- **Windows:** Task Scheduler running `healthopotamus.exe sync` from the venv's `Scripts` folder

## How it's built

```
src/healthopotamus/
  cli.py              commands
  settings.py         data directory, config, secret files
  db.py               SQLite connection + migration runner
  migrations/*.sql    schema and views (numbered, applied in order)
  sources/oura*.py    Oura OAuth + sync
```

Each source stores its documents **raw** (the exact JSON or CSV row it sent). Typed tables are SQL views on top of that raw data. When a source adds a field, nothing needs re-downloading; we just update a view.

## Development

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT
