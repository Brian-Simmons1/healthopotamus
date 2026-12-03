-- Core bookkeeping + Oura.
--
-- Design: each source keeps its documents RAW (the exact JSON/CSV row it sent) in its own
-- table. Typed, queryable shapes are SQL VIEWS over that raw data. So:
--   * nothing is lost when a source adds a field (just change the view),
--   * re-parsing never needs a re-download,
--   * views can be fixed in a migration without touching data.

-- One row per sync/import attempt, for "when did this last run and did it work?"
CREATE TABLE ingest_run (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,              -- 'oura', 'mfp', 'jefit', ...
    started_at  TEXT NOT NULL,              -- UTC ISO-8601
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT 'running',  -- running | ok | error
    detail      TEXT                        -- JSON: counts per endpoint, error text
);

-- Raw Oura API v2 documents, one row per document id per collection.
CREATE TABLE oura_document (
    endpoint    TEXT NOT NULL,              -- e.g. 'daily_sleep', 'sleep', 'workout'
    id          TEXT NOT NULL,              -- Oura's document id
    day         TEXT,                       -- YYYY-MM-DD (Oura's 'day' field)
    data        TEXT NOT NULL CHECK (json_valid(data)),
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (endpoint, id)
);
CREATE INDEX oura_document_day ON oura_document (endpoint, day);

-- ---------------------------------------------------------------------------------------
-- Typed views over Oura
-- ---------------------------------------------------------------------------------------

CREATE VIEW oura_daily_sleep AS
SELECT day,
       json_extract(data, '$.score')                            AS sleep_score,
       json_extract(data, '$.contributors.deep_sleep')          AS contrib_deep_sleep,
       json_extract(data, '$.contributors.efficiency')          AS contrib_efficiency,
       json_extract(data, '$.contributors.latency')             AS contrib_latency,
       json_extract(data, '$.contributors.rem_sleep')           AS contrib_rem_sleep,
       json_extract(data, '$.contributors.restfulness')         AS contrib_restfulness,
       json_extract(data, '$.contributors.timing')              AS contrib_timing,
       json_extract(data, '$.contributors.total_sleep')         AS contrib_total_sleep
FROM oura_document WHERE endpoint = 'daily_sleep';

-- Every sleep period (main sleep, naps, rests). Durations in seconds.
CREATE VIEW oura_sleep_period AS
SELECT id,
       day,
       json_extract(data, '$.type')                     AS type,
       json_extract(data, '$.bedtime_start')            AS bedtime_start,
       json_extract(data, '$.bedtime_end')              AS bedtime_end,
       json_extract(data, '$.time_in_bed')              AS time_in_bed_s,
       json_extract(data, '$.total_sleep_duration')     AS total_sleep_s,
       json_extract(data, '$.deep_sleep_duration')      AS deep_sleep_s,
       json_extract(data, '$.rem_sleep_duration')       AS rem_sleep_s,
       json_extract(data, '$.light_sleep_duration')     AS light_sleep_s,
       json_extract(data, '$.awake_time')               AS awake_s,
       json_extract(data, '$.latency')                  AS latency_s,
       json_extract(data, '$.efficiency')               AS efficiency,
       json_extract(data, '$.average_hrv')              AS avg_hrv_ms,
       json_extract(data, '$.average_heart_rate')       AS avg_hr_bpm,
       json_extract(data, '$.lowest_heart_rate')        AS lowest_hr_bpm,
       json_extract(data, '$.average_breath')           AS avg_breath_rate,
       json_extract(data, '$.restless_periods')         AS restless_periods
FROM oura_document
WHERE endpoint = 'sleep' AND json_extract(data, '$.type') IS NOT 'deleted';

-- The night's main sleep: the longest 'long_sleep' (falls back to the longest period).
CREATE VIEW oura_main_sleep AS
SELECT * FROM (
    SELECT p.*,
           ROW_NUMBER() OVER (
               PARTITION BY day
               ORDER BY (type = 'long_sleep') DESC, total_sleep_s DESC
           ) AS rn
    FROM oura_sleep_period p
) WHERE rn = 1;

CREATE VIEW oura_daily_readiness AS
SELECT day,
       json_extract(data, '$.score')                                   AS readiness_score,
       json_extract(data, '$.temperature_deviation')                   AS temp_deviation_c,
       json_extract(data, '$.temperature_trend_deviation')             AS temp_trend_deviation_c,
       json_extract(data, '$.contributors.hrv_balance')                AS contrib_hrv_balance,
       json_extract(data, '$.contributors.resting_heart_rate')         AS contrib_resting_hr,
       json_extract(data, '$.contributors.recovery_index')             AS contrib_recovery_index,
       json_extract(data, '$.contributors.sleep_balance')              AS contrib_sleep_balance,
       json_extract(data, '$.contributors.activity_balance')           AS contrib_activity_balance
FROM oura_document WHERE endpoint = 'daily_readiness';

CREATE VIEW oura_daily_activity AS
SELECT day,
       json_extract(data, '$.score')                        AS activity_score,
       json_extract(data, '$.steps')                        AS steps,
       json_extract(data, '$.active_calories')              AS active_calories,
       json_extract(data, '$.total_calories')               AS total_calories,
       json_extract(data, '$.equivalent_walking_distance')  AS walking_equiv_m,
       json_extract(data, '$.high_activity_time')           AS high_activity_s,
       json_extract(data, '$.medium_activity_time')         AS medium_activity_s,
       json_extract(data, '$.low_activity_time')            AS low_activity_s,
       json_extract(data, '$.sedentary_time')               AS sedentary_s,
       json_extract(data, '$.non_wear_time')                AS non_wear_s
FROM oura_document WHERE endpoint = 'daily_activity';

CREATE VIEW oura_daily_stress AS
SELECT day,
       json_extract(data, '$.stress_high')      AS stress_high_s,
       json_extract(data, '$.recovery_high')    AS recovery_high_s,
       json_extract(data, '$.day_summary')      AS stress_summary
FROM oura_document WHERE endpoint = 'daily_stress';

CREATE VIEW oura_daily_spo2 AS
SELECT day,
       json_extract(data, '$.spo2_percentage.average')      AS spo2_avg_pct,
       json_extract(data, '$.breathing_disturbance_index')  AS breathing_disturbance_index
FROM oura_document WHERE endpoint = 'daily_spo2';

CREATE VIEW oura_workout AS
SELECT id,
       day,
       json_extract(data, '$.activity')         AS activity,
       json_extract(data, '$.label')            AS label,
       json_extract(data, '$.intensity')        AS intensity,
       json_extract(data, '$.source')           AS source,
       json_extract(data, '$.start_datetime')   AS start_datetime,
       json_extract(data, '$.end_datetime')     AS end_datetime,
       json_extract(data, '$.calories')         AS calories,
       json_extract(data, '$.distance')         AS distance_m
FROM oura_document WHERE endpoint = 'workout';

-- One row per day with the headline Oura numbers. Later migrations widen `daily`
-- with training and nutrition.
CREATE VIEW oura_daily AS
WITH days AS (
    SELECT DISTINCT day FROM oura_document
    WHERE day IS NOT NULL
      AND endpoint IN ('daily_sleep', 'sleep', 'daily_readiness', 'daily_activity')
)
SELECT d.day,
       s.sleep_score,
       r.readiness_score,
       a.activity_score,
       m.total_sleep_s,
       m.deep_sleep_s,
       m.rem_sleep_s,
       m.efficiency          AS sleep_efficiency,
       m.avg_hrv_ms,
       m.lowest_hr_bpm       AS resting_hr_bpm,
       m.bedtime_start,
       m.bedtime_end,
       r.temp_deviation_c,
       a.steps,
       a.active_calories,
       a.total_calories,
       st.stress_high_s,
       st.recovery_high_s,
       sp.spo2_avg_pct
FROM days d
LEFT JOIN oura_daily_sleep     s  ON s.day  = d.day
LEFT JOIN oura_daily_readiness r  ON r.day  = d.day
LEFT JOIN oura_daily_activity  a  ON a.day  = d.day
LEFT JOIN oura_main_sleep      m  ON m.day  = d.day
LEFT JOIN oura_daily_stress    st ON st.day = d.day
LEFT JOIN oura_daily_spo2      sp ON sp.day = d.day;

CREATE VIEW daily AS SELECT * FROM oura_daily;
