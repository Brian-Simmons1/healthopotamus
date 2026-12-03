-- How far each source/endpoint has been synced, independent of whether it returned data.
-- Without this, an endpoint with no data (e.g. vO2_max for someone without that feature)
-- would be re-backfilled from scratch on every sync.
CREATE TABLE sync_state (
    source      TEXT NOT NULL,
    key         TEXT NOT NULL,
    synced_through TEXT NOT NULL,   -- YYYY-MM-DD, inclusive
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (source, key)
);
