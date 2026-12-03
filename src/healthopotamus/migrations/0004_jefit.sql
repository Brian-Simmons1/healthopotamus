-- Jefit (Open Training API) workouts, and `daily` widened with training.

-- One row per workout session, exactly as /v2/user/sessions returned it (logs + sets nested
-- in `data`). Keyed by the session's local_id, which is what Jefit's own URLs use.
CREATE TABLE jefit_session (
    local_id        INTEGER PRIMARY KEY,
    day             TEXT NOT NULL,          -- local calendar date the session started
    started_at      TEXT NOT NULL,          -- local ISO datetime
    day_id          TEXT,                   -- routine day ('u_...'), NULL for unplanned sessions
    category        TEXT,                   -- push | pull | legs | upper | lower | full_body | mixed | cardio | other
    category_source TEXT,                   -- config | day_name | body_parts
    data            TEXT NOT NULL CHECK (json_valid(data)),
    fetched_at      TEXT NOT NULL
);
CREATE INDEX jefit_session_day ON jefit_session (day);

-- Exercise catalogue (library d_... + your custom u_...), for names and body parts.
CREATE TABLE jefit_exercise (
    id           TEXT PRIMARY KEY,          -- global id, as used on session logs
    local_id     TEXT,
    name         TEXT NOT NULL,
    body_parts   TEXT,                      -- JSON array, main body part first
    input_format TEXT,
    fetched_at   TEXT NOT NULL
);

-- Routine days, for naming sessions ("Push", "Legs full gym", ...).
CREATE TABLE jefit_day (
    id            TEXT PRIMARY KEY,
    name          TEXT,
    routine_id    TEXT,
    routine_name  TEXT,
    fetched_at    TEXT NOT NULL
);

-- One row per exercise performed in a session.
CREATE VIEW jefit_log AS
SELECT s.local_id                                    AS session_id,
       s.day,
       s.category,
       json_extract(l.value, '$.local_id')           AS log_id,
       json_extract(l.value, '$.exercise_id')        AS exercise_id,
       e.name                                        AS exercise,
       json_extract(e.body_parts, '$[0]')            AS body_part,
       json_extract(l.value, '$.record_type')        AS record_type,
       json_extract(l.value, '$.record')             AS record_lb
FROM jefit_session s, json_each(s.data, '$.logs') l
LEFT JOIN jefit_exercise e ON e.id = json_extract(l.value, '$.exercise_id');

-- One row per set. Only the fields that apply to the record type are set (Jefit omits the rest).
-- Weights are pounds in the API; kg is derived.
CREATE VIEW jefit_set AS
SELECT s.local_id                                    AS session_id,
       s.day,
       s.category,
       json_extract(l.value, '$.local_id')           AS log_id,
       json_extract(l.value, '$.exercise_id')        AS exercise_id,
       e.name                                        AS exercise,
       json_extract(e.body_parts, '$[0]')            AS body_part,
       json_extract(l.value, '$.record_type')        AS record_type,
       json_extract(st.value, '$.index')             AS set_index,
       json_extract(st.value, '$.type')              AS set_type,      -- default | warm-up | drop | failure
       json_extract(st.value, '$.weight')            AS weight_lb,
       ROUND(json_extract(st.value, '$.weight') * 0.45359237, 2) AS weight_kg,
       json_extract(st.value, '$.reps')              AS reps,
       json_extract(st.value, '$.duration')          AS duration_s,
       json_extract(st.value, '$.distance')          AS distance,
       json_extract(st.value, '$.calories')          AS calories,
       json_extract(st.value, '$.interval')          AS rest_s
FROM jefit_session s,
     json_each(s.data, '$.logs') l,
     json_each(l.value, '$.log_sets') st
LEFT JOIN jefit_exercise e ON e.id = json_extract(l.value, '$.exercise_id');

-- One row per session with headline numbers. Working = not a warm-up.
CREATE VIEW jefit_workout AS
WITH agg AS (
    SELECT session_id,
           SUM(set_type IS NOT 'warm-up' AND record_type IN ('weight_and_reps', 'reps')) AS working_sets,
           ROUND(SUM(CASE WHEN set_type IS NOT 'warm-up' AND record_type = 'weight_and_reps'
                          THEN weight_lb * reps END))                                     AS volume_lb
    FROM jefit_set GROUP BY session_id
)
SELECT s.local_id                                         AS session_id,
       s.day,
       s.started_at,
       s.category,
       d.name                                             AS day_name,
       ROUND((json_extract(s.data, '$.workout_time') + json_extract(s.data, '$.rest_time')) / 60.0, 1) AS training_min,
       ROUND(json_extract(s.data, '$.total_time') / 60.0, 1) AS total_min,
       json_extract(s.data, '$.exercise_count')           AS exercises,
       COALESCE(a.working_sets, 0)                        AS working_sets,
       a.volume_lb,
       json_extract(s.data, '$.records_broken')           AS records_broken
FROM jefit_session s
LEFT JOIN agg a       ON a.session_id = s.local_id
LEFT JOIN jefit_day d ON d.id = s.day_id;

-- Training per calendar day (several sessions on one day are summed).
CREATE VIEW training_day AS
SELECT day,
       COUNT(*)                                         AS workouts,
       GROUP_CONCAT(DISTINCT category)                  AS workout_type,
       SUM(working_sets)                                AS working_sets,
       SUM(volume_lb)                                   AS volume_lb,
       ROUND(SUM(volume_lb) * 0.45359237)               AS volume_kg,
       SUM(training_min)                                AS training_min
FROM jefit_workout
GROUP BY day;

DROP VIEW daily;
CREATE VIEW daily AS
WITH days AS (
    SELECT day FROM oura_daily
    UNION
    SELECT day FROM nutrition_day
    UNION
    SELECT day FROM training_day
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
       n.sodium_mg, n.caffeine_mg, n.alcohol_g
FROM days d
LEFT JOIN oura_daily    o ON o.day = d.day
LEFT JOIN training_day  t ON t.day = d.day
LEFT JOIN nutrition_day n ON n.day = d.day;
