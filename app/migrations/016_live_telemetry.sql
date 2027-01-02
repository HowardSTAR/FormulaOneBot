CREATE TABLE live_telemetry_cache (
    id SMALLINT PRIMARY KEY CHECK (id=1),
    payload TEXT NOT NULL DEFAULT '{}',
    refresh_at DOUBLE PRECISION NOT NULL DEFAULT 0,
    lease_until DOUBLE PRECISION NOT NULL DEFAULT 0
);
INSERT INTO live_telemetry_cache(id) VALUES(1);
INSERT INTO schema_additions VALUES (16, extract(epoch FROM now()));
