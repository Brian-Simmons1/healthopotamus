-- File imports (CSV exports) + Cronometer daily nutrition, and `daily` widened with nutrition.

-- Every imported file, by content hash. The original is copied into <data dir>/raw/.
CREATE TABLE import_file (
    sha256        TEXT PRIMARY KEY,
    source        TEXT NOT NULL,          -- 'cronometer', 'mfp', 'jefit', ...
    kind          TEXT NOT NULL,          -- e.g. 'daily_summary'
    original_name TEXT NOT NULL,
    stored_path   TEXT NOT NULL,
    rows          INTEGER NOT NULL,
    first_day     TEXT,
    last_day      TEXT,
    imported_at   TEXT NOT NULL
);

-- Cronometer "Daily Nutrition" export: one row per day. `data` holds every column keyed by
-- its original header (e.g. "Protein (g)"); blank cells are JSON null, never 0, because blank
-- means "not tracked" in Cronometer. Re-importing replaces rows for the same day.
CREATE TABLE cronometer_daily (
    day         TEXT PRIMARY KEY,
    data        TEXT NOT NULL CHECK (json_valid(data)),
    file_sha256 TEXT NOT NULL REFERENCES import_file (sha256),
    imported_at TEXT NOT NULL
);

CREATE VIEW cronometer_nutrition_day AS
SELECT day,
       json_extract(data, '$."Energy (kcal)"')     AS kcal,
       json_extract(data, '$."Protein (g)"')       AS protein_g,
       json_extract(data, '$."Carbs (g)"')         AS carbs_g,
       json_extract(data, '$."Net Carbs (g)"')     AS net_carbs_g,
       json_extract(data, '$."Fat (g)"')           AS fat_g,
       json_extract(data, '$."Fiber (g)"')         AS fiber_g,
       json_extract(data, '$."Sugars (g)"')        AS sugars_g,
       json_extract(data, '$."Added Sugars (g)"')  AS added_sugars_g,
       json_extract(data, '$."Saturated (g)"')     AS saturated_fat_g,
       json_extract(data, '$."Sodium (mg)"')       AS sodium_mg,
       json_extract(data, '$."Potassium (mg)"')    AS potassium_mg,
       json_extract(data, '$."Caffeine (mg)"')     AS caffeine_mg,
       json_extract(data, '$."Alcohol (g)"')       AS alcohol_g,
       json_extract(data, '$."Water (g)"')         AS water_g,
       json_extract(data, '$."Leucine (g)"')       AS leucine_g,
       json_extract(data, '$.Completed')           AS completed
FROM cronometer_daily;

-- Source-neutral nutrition. MyFitnessPal will be UNIONed in here; `source` says where a row came from.
CREATE VIEW nutrition_day AS
SELECT day, 'cronometer' AS source, kcal, protein_g, carbs_g, net_carbs_g, fat_g, fiber_g,
       sugars_g, sodium_mg, caffeine_mg, alcohol_g, completed
FROM cronometer_nutrition_day;

DROP VIEW daily;
CREATE VIEW daily AS
WITH days AS (
    SELECT day FROM oura_daily
    UNION
    SELECT day FROM nutrition_day
)
SELECT d.day,
       -- recovery (Oura)
       o.sleep_score, o.readiness_score, o.activity_score,
       o.total_sleep_s, o.deep_sleep_s, o.rem_sleep_s, o.sleep_efficiency,
       o.avg_hrv_ms, o.resting_hr_bpm, o.bedtime_start, o.bedtime_end,
       o.temp_deviation_c, o.steps, o.active_calories, o.total_calories,
       o.stress_high_s, o.recovery_high_s, o.spo2_avg_pct,
       -- nutrition
       n.source AS nutrition_source,
       n.kcal, n.protein_g, n.carbs_g, n.fat_g, n.fiber_g, n.sugars_g,
       n.sodium_mg, n.caffeine_mg, n.alcohol_g
FROM days d
LEFT JOIN oura_daily    o ON o.day = d.day
LEFT JOIN nutrition_day n ON n.day = d.day;
