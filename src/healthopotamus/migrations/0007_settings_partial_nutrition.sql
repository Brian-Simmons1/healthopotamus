-- App settings stored in the database, so SQL views can use them. They are written from
-- config.toml whenever the app opens the database for writing (see settings.apply_db_settings).
CREATE TABLE app_setting (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Days logged below this many kcal are treated as partly logged: `daily` blanks their
-- nutrition columns and sets nutrition_partial = 1. Raw numbers stay in nutrition_day.
INSERT INTO app_setting (key, value) VALUES ('min_logged_kcal', '1000');

DROP VIEW daily;
CREATE VIEW daily AS
WITH days AS (
    SELECT day FROM oura_daily
    UNION
    SELECT day FROM nutrition_day
    UNION
    SELECT day FROM training_day
    UNION
    SELECT day FROM body_day
),
cutoff AS (
    SELECT CAST(value AS REAL) AS kcal FROM app_setting WHERE key = 'min_logged_kcal'
),
n AS (
    SELECT nd.*, CASE WHEN nd.kcal < (SELECT kcal FROM cutoff) THEN 1 ELSE 0 END AS partial
    FROM nutrition_day nd
)
SELECT d.day,
       -- recovery (Oura)
       o.sleep_score, o.readiness_score, o.activity_score,
       o.total_sleep_s, o.deep_sleep_s, o.rem_sleep_s, o.sleep_efficiency,
       o.avg_hrv_ms, o.resting_hr_bpm, o.bedtime_start, o.bedtime_end,
       o.temp_deviation_c, o.steps, o.active_calories, o.total_calories,
       o.stress_high_s, o.recovery_high_s, o.spo2_avg_pct,
       -- training (Jefit)
       t.workouts, t.workout_type, t.working_sets, t.volume_lb, t.volume_kg, t.training_min,
       -- nutrition (blank on partly logged days; see nutrition_partial)
       n.source AS nutrition_source,
       n.partial AS nutrition_partial,
       CASE WHEN n.partial = 0 THEN n.kcal END        AS kcal,
       CASE WHEN n.partial = 0 THEN n.protein_g END   AS protein_g,
       CASE WHEN n.partial = 0 THEN n.carbs_g END     AS carbs_g,
       CASE WHEN n.partial = 0 THEN n.fat_g END       AS fat_g,
       CASE WHEN n.partial = 0 THEN n.fiber_g END     AS fiber_g,
       CASE WHEN n.partial = 0 THEN n.sugars_g END    AS sugars_g,
       CASE WHEN n.partial = 0 THEN n.sodium_mg END   AS sodium_mg,
       CASE WHEN n.partial = 0 THEN n.caffeine_mg END AS caffeine_mg,
       CASE WHEN n.partial = 0 THEN n.alcohol_g END   AS alcohol_g,
       -- body (scale, first weigh-in of the day)
       b.weight_lb, b.weight_kg, b.body_fat_pct, b.lean_mass_lb, b.lean_mass_kg,
       b.skeletal_muscle_pct, b.visceral_fat
FROM days d
LEFT JOIN oura_daily   o ON o.day = d.day
LEFT JOIN training_day t ON t.day = d.day
LEFT JOIN n              ON n.day = d.day
LEFT JOIN body_day     b ON b.day = d.day;
