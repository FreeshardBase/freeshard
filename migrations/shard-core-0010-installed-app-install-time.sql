-- shard-core-0010-installed-app-install-time
-- depends: shard-core-0009-unpaired-terminals

-- Existing rows have no recoverable historical install time, so they all
-- backfill to the same now() from the DEFAULT; get_all breaks those ties on
-- name so the order stays deterministic.
ALTER TABLE installed_apps ADD COLUMN IF NOT EXISTS installed_at TIMESTAMPTZ NOT NULL DEFAULT now();
