-- Smart scale weigh-ins (weight + body composition), and `daily` widened with body metrics.

-- One row per weigh-in, keyed by its timestamp so re-importing an export is idempotent.
-- `data` keeps every column under its original header; mass columns are in `unit`.
CREATE TABLE scale_measurement (
    measured_at  TEXT PRIMARY KEY,         -- local ISO datetime
    day          TEXT NOT NULL,
    unit         TEXT NOT NULL,            -- 'lb' or 'kg', as exported
    data         TEXT NOT NULL CHECK (json_valid(data)),
    file_sha256  TEXT NOT NULL REFERENCES import_file (sha256),
    imported_at  TEXT NOT NULL
);
CREATE INDEX scale_measurement_day ON scale_measurement (day);

CREATE VIEW body_measurement AS
WITH m AS (
    SELECT measured_at, day, data,
           CASE unit WHEN 'kg' THEN 1.0 ELSE 0.45359237 END AS to_kg,
           CASE unit WHEN 'kg' THEN 2.20462262 ELSE 1.0 END AS to_lb
    FROM scale_measurement
)
SELECT measured_at,
       day,
       ROUND(json_extract(data, '$.Weight') * to_lb, 1)            AS weight_lb,
       ROUND(json_extract(data, '$.Weight') * to_kg, 2)            AS weight_kg,
       json_extract(data, '$.BMI')                                  AS bmi,
       json_extract(data, '$."Body Fat(%)"')                        AS body_fat_pct,
       ROUND(json_extract(data, '$."Lean Body Mass"') * to_lb, 1)  AS lean_mass_lb,
       ROUND(json_extract(data, '$."Lean Body Mass"') * to_kg, 2)  AS lean_mass_kg,
       ROUND(json_extract(data, '$."Muscle Mass"') * to_lb, 1)     AS muscle_mass_lb,
       ROUND(json_extract(data, '$."Muscle Mass"') * to_kg, 2)     AS muscle_mass_kg,
       json_extract(data, '$."Skeletal Muscle Rate"')               AS skeletal_muscle_pct,
       json_extract(data, '$."Subcutaneous Fat"')                   AS subcutaneous_fat_pct,
       json_extract(data, '$.VisceralFat')                          AS visceral_fat,
       json_extract(data, '$."Body Water(%)"')                      AS body_water_pct,
       json_extract(data, '$."Protein Rate"')                       AS protein_pct,
       ROUND(json_extract(data, '$."Bone Mass"') * to_kg, 2)       AS bone_mass_kg,
       json_extract(data, '$.BMR')                                  AS bmr_kcal,
       TRIM(json_extract(data, '$."Body Type"'))                    AS body_type,
       json_extract(data, '$."body Score"')                         AS body_score
FROM m;

-- One row per day: the FIRST weigh-in (usually the morning one, the most comparable),
-- plus how many readings that day had.
CREATE VIEW body_day AS
SELECT b.*, c.weigh_ins
FROM body_measurement b
JOIN (SELECT day, MIN(measured_at) AS first_at, COUNT(*) AS weigh_ins
      FROM scale_measurement GROUP BY day) c
  ON c.day = b.day AND c.first_at = b.measured_at;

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
       -- nutrition
       n.source AS nutrition_source,
       n.kcal, n.protein_g, n.carbs_g, n.fat_g, n.fiber_g, n.sugars_g,
       n.sodium_mg, n.caffeine_mg, n.alcohol_g,
       -- body (scale, first weigh-in of the day)
       b.weight_lb, b.weight_kg, b.body_fat_pct, b.lean_mass_lb, b.lean_mass_kg,
       b.skeletal_muscle_pct, b.visceral_fat
FROM days d
LEFT JOIN oura_daily    o ON o.day = d.day
LEFT JOIN training_day  t ON t.day = d.day
LEFT JOIN nutrition_day n ON n.day = d.day
LEFT JOIN body_day      b ON b.day = d.day;
