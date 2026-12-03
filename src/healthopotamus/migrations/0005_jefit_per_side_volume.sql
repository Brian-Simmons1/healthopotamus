-- Volume for exercises logged per side. Jefit flags these with double_entered_weight = 1 or
-- unilateral = 1 (one-arm curls, one-arm cable rows, ...): the logged weight is ONE side, so
-- volume counts it twice. Together with warm-ups this reproduces Jefit's own session
-- total_weight; our headline `volume_lb` leaves warm-ups out, `total_volume_lb` keeps them.
ALTER TABLE jefit_exercise ADD COLUMN double_entered_weight INTEGER;
ALTER TABLE jefit_exercise ADD COLUMN unilateral INTEGER;

DROP VIEW jefit_set;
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
       CASE WHEN e.double_entered_weight = 1 OR e.unilateral = 1 THEN 2 ELSE 1 END AS sides,
       CASE WHEN json_extract(l.value, '$.record_type') = 'weight_and_reps'
            THEN json_extract(st.value, '$.weight') * json_extract(st.value, '$.reps')
                 * CASE WHEN e.double_entered_weight = 1 OR e.unilateral = 1 THEN 2 ELSE 1 END
       END                                           AS volume_lb,
       json_extract(st.value, '$.duration')          AS duration_s,
       json_extract(st.value, '$.distance')          AS distance,
       json_extract(st.value, '$.calories')          AS calories,
       json_extract(st.value, '$.interval')          AS rest_s
FROM jefit_session s,
     json_each(s.data, '$.logs') l,
     json_each(l.value, '$.log_sets') st
LEFT JOIN jefit_exercise e ON e.id = json_extract(l.value, '$.exercise_id');

DROP VIEW jefit_workout;
CREATE VIEW jefit_workout AS
WITH agg AS (
    SELECT session_id,
           SUM(set_type IS NOT 'warm-up' AND record_type IN ('weight_and_reps', 'reps')) AS working_sets,
           ROUND(SUM(CASE WHEN set_type IS NOT 'warm-up' THEN volume_lb END))           AS volume_lb,
           ROUND(SUM(volume_lb))                                                        AS total_volume_lb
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
       a.volume_lb,                                       -- working sets only
       a.total_volume_lb,                                 -- incl. warm-ups; equals Jefit's total_weight
       json_extract(s.data, '$.records_broken')           AS records_broken
FROM jefit_session s
LEFT JOIN agg a       ON a.session_id = s.local_id
LEFT JOIN jefit_day d ON d.id = s.day_id;
