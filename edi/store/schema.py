"""The SQLite schema, and the path forward when it changes.

Shape notes that are decisions rather than SQL:

- **`work_item_state` is keyed `(run_id, item_id)`.** There is no `UPDATE`
  against it anywhere in this package. History is the product, not a byproduct,
  and an in-place update is a silent loss of the only record that a number was
  ever different.

- **`relationship` and `relationship_observation` are separate tables.** The
  edge is a durable thing with an identity; whether we saw it on a given run is
  an observation with three states. Folding them together would force `absent`
  and `unobservable` into one row and make a failed collection indistinguishable
  from a descoping.

- **`release_membership` carries `current` and both `first_seen_run` and
  `last_seen_run`.** `current` is only ever set from a complete run, so a
  partial collection cannot quietly drop an item out of the release.

- **`collection_run` has `completeness` and `status`.** `status` is the
  transaction's own state; `completeness` is what the run managed to see. A run
  that was committed is not thereby a run that saw everything.
"""

from __future__ import annotations

SCHEMA_VERSION = 1

DDL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS release (
    release_id TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    product    TEXT,
    status     TEXT NOT NULL DEFAULT 'active'
);

-- Every edit to a release's configuration is a new row, never an update.
-- A metric computed under one definition of scope is not comparable with one
-- computed under another, and the report has to be able to say so.
CREATE TABLE IF NOT EXISTS release_config_version (
    config_version TEXT NOT NULL,
    release_id     TEXT NOT NULL REFERENCES release(release_id),
    captured_at    TEXT NOT NULL,
    source_path    TEXT,
    document       TEXT NOT NULL,
    PRIMARY KEY (release_id, config_version)
);

-- Milestones belong to a config version, so a date moving is observable as a
-- change rather than overwriting the date it moved from.
CREATE TABLE IF NOT EXISTS milestone (
    release_id     TEXT NOT NULL,
    config_version TEXT NOT NULL,
    name           TEXT NOT NULL,
    target_date    TEXT,
    kind           TEXT NOT NULL,
    source         TEXT NOT NULL,
    PRIMARY KEY (release_id, config_version, name)
);

CREATE TABLE IF NOT EXISTS collection_run (
    run_id            TEXT PRIMARY KEY,
    release_id        TEXT NOT NULL,
    config_version    TEXT NOT NULL,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    trigger           TEXT NOT NULL,
    status            TEXT NOT NULL,
    completeness      TEXT NOT NULL,
    items_observed    INTEGER NOT NULL DEFAULT 0,
    items_unreachable INTEGER NOT NULL DEFAULT 0,
    gap_count         INTEGER NOT NULL DEFAULT 0,
    requests_jira     INTEGER NOT NULL DEFAULT 0,
    requests_github   INTEGER NOT NULL DEFAULT 0,
    truncated         INTEGER NOT NULL DEFAULT 0,
    note              TEXT
);

CREATE INDEX IF NOT EXISTS idx_run_release_started
    ON collection_run (release_id, started_at);

CREATE TABLE IF NOT EXISTS collection_gap (
    run_id  TEXT NOT NULL REFERENCES collection_run(run_id),
    seq     INTEGER NOT NULL,
    subject TEXT NOT NULL,
    reason  TEXT NOT NULL,
    detail  TEXT,
    seed    TEXT,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE IF NOT EXISTS work_item (
    item_id       TEXT PRIMARY KEY,
    system        TEXT NOT NULL,
    item_key      TEXT NOT NULL,
    repo          TEXT,
    kind          TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    first_run_id  TEXT NOT NULL
);

-- Append-only. One row per item per run, no exceptions and no UPDATE.
CREATE TABLE IF NOT EXISTS work_item_state (
    run_id              TEXT NOT NULL REFERENCES collection_run(run_id),
    item_id             TEXT NOT NULL REFERENCES work_item(item_id),
    observed_at         TEXT NOT NULL,
    access              TEXT NOT NULL,
    title               TEXT,
    url                 TEXT,
    status_name         TEXT,
    status_category     TEXT NOT NULL,
    tracking_model      TEXT NOT NULL,
    tracking_confidence TEXT,
    assignee            TEXT,
    priority            TEXT,
    estimate            REAL,
    depth               INTEGER,
    evidence_hash       TEXT NOT NULL,
    PRIMARY KEY (run_id, item_id)
);

CREATE INDEX IF NOT EXISTS idx_state_item ON work_item_state (item_id, run_id);

CREATE TABLE IF NOT EXISTS relationship (
    relationship_id TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL,
    target_id       TEXT NOT NULL,
    kind            TEXT NOT NULL,
    provenance      TEXT NOT NULL,
    explicit        INTEGER NOT NULL,
    detail          TEXT,
    first_seen_at   TEXT NOT NULL,
    first_run_id    TEXT NOT NULL,
    -- The constraint, in the schema as well as in relate.Relationship: an
    -- upstream mapping can never be an inference.
    CHECK (kind <> 'upstream_mapping' OR explicit = 1)
);

CREATE INDEX IF NOT EXISTS idx_rel_source ON relationship (source_id);
CREATE INDEX IF NOT EXISTS idx_rel_target ON relationship (target_id);

-- present / absent / unobservable. The third value is the point of the table.
CREATE TABLE IF NOT EXISTS relationship_observation (
    run_id          TEXT NOT NULL REFERENCES collection_run(run_id),
    relationship_id TEXT NOT NULL REFERENCES relationship(relationship_id),
    state           TEXT NOT NULL,
    observed_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, relationship_id)
);

CREATE TABLE IF NOT EXISTS release_membership (
    release_id     TEXT NOT NULL,
    item_id        TEXT NOT NULL,
    role           TEXT NOT NULL,
    provenance     TEXT NOT NULL,
    commitment     TEXT NOT NULL,
    seed_id        TEXT,
    first_seen_run TEXT NOT NULL,
    last_seen_run  TEXT NOT NULL,
    current        INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (release_id, item_id, role)
);

CREATE INDEX IF NOT EXISTS idx_membership_current
    ON release_membership (release_id, current);

CREATE TABLE IF NOT EXISTS finding (
    finding_id   TEXT NOT NULL,
    release_id   TEXT NOT NULL,
    category     TEXT NOT NULL,
    severity     TEXT NOT NULL,
    confidence   TEXT NOT NULL,
    subject_id   TEXT,
    title        TEXT NOT NULL,
    detail       TEXT,
    action       TEXT,
    owner        TEXT,
    state        TEXT NOT NULL,
    first_run_id TEXT NOT NULL,
    last_run_id  TEXT NOT NULL,
    opened_at    TEXT NOT NULL,
    changed_at   TEXT NOT NULL,
    PRIMARY KEY (release_id, finding_id)
);
"""

#: Each entry upgrades from `version` to `version + 1`. Empty today, and the
#: list is here rather than invented later so the first migration is a row in
#: a table rather than an archaeology exercise.
MIGRATIONS = {}


class SchemaTooNew(Exception):
    """The database was written by a later version of this package."""


def apply(connection):
    """Create or upgrade the schema. Returns the version in force."""
    connection.executescript(DDL)
    row = connection.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    current = int(row[0]) if row else None

    if current is None:
        connection.execute(
            "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        return SCHEMA_VERSION

    if current > SCHEMA_VERSION:
        raise SchemaTooNew(
            f"the database is at schema version {current} and this build "
            f"understands {SCHEMA_VERSION}. Upgrade rather than downgrade: "
            "the older build would read the newer rows wrong, not refuse them."
        )

    while current < SCHEMA_VERSION:
        step = MIGRATIONS.get(current)
        if step is None:
            raise SchemaTooNew(
                f"no migration from schema version {current} to {current + 1}"
            )
        step(connection)
        current += 1
        connection.execute(
            "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'",
            (str(current),),
        )
    return current
