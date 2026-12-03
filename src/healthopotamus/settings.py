"""Where data lives, and loading the user's config.

Everything personal (database, tokens, config, raw exports) lives in one data directory
outside the source tree:

    HEALTHOPOTAMUS_DATA_DIR            if set
    %LOCALAPPDATA%\\healthopotamus      on Windows
    $XDG_DATA_HOME/healthopotamus      elsewhere (default ~/.local/share/healthopotamus)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

APP_NAME = "healthopotamus"


def data_dir() -> Path:
    if env := os.environ.get("HEALTHOPOTAMUS_DATA_DIR"):
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(base) / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / APP_NAME


def db_path() -> Path:
    return data_dir() / "health.db"


def config_path() -> Path:
    return data_dir() / "config.toml"


def secrets_dir() -> Path:
    return data_dir() / "secrets"


def ensure_data_dir() -> Path:
    """Create the data directory (and a starter config) if missing. Returns the config path."""
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    secrets_dir().mkdir(exist_ok=True)
    _restrict(secrets_dir(), 0o700)
    cfg = config_path()
    if not cfg.exists():
        example = resources.files("healthopotamus").joinpath("config.example.toml")
        with resources.as_file(example) as src:
            shutil.copyfile(src, cfg)
        _restrict(cfg, 0o600)
    return cfg


@dataclass
class OuraConfig:
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = "http://localhost:8765/callback"
    backfill_start: str = "2015-01-01"
    overlap_days: int = 7
    endpoints: list[str] = field(default_factory=lambda: [
        "daily_sleep", "sleep", "daily_readiness", "daily_activity",
        "daily_stress", "daily_spo2", "daily_resilience",
        "daily_cardiovascular_age", "vO2_max", "workout", "session", "enhanced_tag",
    ])


@dataclass
class JefitConfig:
    # Personal access token from https://www.jefit.com/my-jefit/settings/api-tokens
    # (Read-only is enough; requires Jefit Elite). JEFIT_TOKEN env var overrides.
    token: str = ""
    backfill_start: str = "2010-01-01"
    overlap_days: int = 7
    # Routine day name -> category, for names the keyword rules get wrong.
    categories: dict[str, str] = field(default_factory=dict)


@dataclass
class NutritionConfig:
    # Days with less than this logged count as partly logged (nutrition blanked in `daily`).
    min_logged_kcal: float = 1000


@dataclass
class Config:
    oura: OuraConfig
    jefit: JefitConfig = field(default_factory=JefitConfig)
    nutrition: NutritionConfig = field(default_factory=NutritionConfig)


def load_config(path: Path | None = None) -> Config:
    path = path or config_path()
    raw = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    o = raw.get("oura", {})
    oura = OuraConfig(**{k: v for k, v in o.items() if k in OuraConfig.__dataclass_fields__})
    # Environment variables win, so secrets can be kept out of the config file entirely.
    oura.client_id = os.environ.get("OURA_CLIENT_ID", oura.client_id)
    oura.client_secret = os.environ.get("OURA_CLIENT_SECRET", oura.client_secret)
    j = raw.get("jefit", {})
    jefit = JefitConfig(**{k: v for k, v in j.items() if k in JefitConfig.__dataclass_fields__})
    jefit.token = os.environ.get("JEFIT_TOKEN", jefit.token)
    n = raw.get("nutrition", {})
    nutrition = NutritionConfig(**{k: v for k, v in n.items() if k in NutritionConfig.__dataclass_fields__})
    return Config(oura=oura, jefit=jefit, nutrition=nutrition)


def apply_db_settings(conn, cfg: "Config") -> None:
    """Copy config values that SQL views depend on into the app_setting table."""
    conn.execute("INSERT INTO app_setting (key, value) VALUES ('min_logged_kcal', ?) "
                 "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                 (str(float(cfg.nutrition.min_logged_kcal)),))
    conn.commit()


# --- small secret-file helpers -------------------------------------------------------

def read_secret_json(name: str) -> dict | None:
    p = secrets_dir() / name
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def write_secret_json(name: str, data: dict) -> None:
    """Write atomically: a crash mid-write must never lose a single-use refresh token."""
    secrets_dir().mkdir(parents=True, exist_ok=True)
    p = secrets_dir() / name
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _restrict(tmp, 0o600)
    os.replace(tmp, p)


def _restrict(path: Path, mode: int) -> None:
    # On Windows the data dir is already under the user's profile; chmod is a no-op there.
    if sys.platform != "win32":
        os.chmod(path, mode)
