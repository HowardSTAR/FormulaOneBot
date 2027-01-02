-- Shared, single-flight snapshot for web, Telegram and iOS.
CREATE TABLE live_timing_cache (
    id SMALLINT PRIMARY KEY CHECK (id=1),
    payload TEXT NOT NULL DEFAULT '{}',
    refresh_at DOUBLE PRECISION NOT NULL DEFAULT 0,
    lease_until DOUBLE PRECISION NOT NULL DEFAULT 0
);
INSERT INTO live_timing_cache(id) VALUES(1);

INSERT INTO schema_additions VALUES (15, extract(epoch FROM now()));
