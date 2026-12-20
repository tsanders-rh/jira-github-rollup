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

- **`risk_finding` and `risk_observation` are separate, for the same reason as
  the relationship pair.** A finding has an identity that outlives any one run
  and a duration measured across runs; whether this run could still see its
  subject is an observation, and one of its states is `unobservable`. Folding
  them together would make a run that could not look indistinguishable from a
  run that looked and found the problem gone, which is the difference between
  parking a finding and resolving it.

- **`dependency` keeps the raw reference even when it resolves to nothing.** A
  "blocked by PLATFORM-900" that this collection cannot see is a dependency
  whose target is unresolved, not an absence of a dependency.
"""

from __future__ import annotations

SCHEMA_VERSION = 2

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
--
-- `status_reason`, `issue_type`, `labels` and `fix_versions` are raw, not
-- normalized. The rollup needs to tell "closed as completed" from "closed with
-- nothing recorded", the work-type classification is a configuration decision
-- that must be re-appliable to history without re-collecting it, and the
-- comparison needs the fix versions an item actually carried on a given run
-- rather than whether it was in scope under today's config. Normalizing any of
-- them on the way in would freeze a config choice into the record.
--
-- Two hashes, not one. `evidence_hash` covers the item and its surroundings
-- and decides whether it is worth re-reading; `content_hash` covers only its
-- own fields and is what a comparison asks. An item whose child was created
-- has a new evidence hash and the same content hash, and reporting that as a
-- change to the parent is noise on every parent in the release.
CREATE TABLE IF NOT EXISTS work_item_state (
    run_id              TEXT NOT NULL REFERENCES collection_run(run_id),
    item_id             TEXT NOT NULL REFERENCES work_item(item_id),
    observed_at         TEXT NOT NULL,
    access              TEXT NOT NULL,
    title               TEXT,
    url                 TEXT,
    status_name         TEXT,
    status_category     TEXT NOT NULL,
    status_reason       TEXT,
    issue_type          TEXT,
    labels              TEXT,
    fix_versions        TEXT,
    milestone_due       TEXT,
    tracking_model      TEXT NOT NULL,
    tracking_confidence TEXT,
    assignee            TEXT,
    priority            TEXT,
    estimate            REAL,
    depth               INTEGER,
    evidence_hash       TEXT NOT NULL,
    content_hash        TEXT,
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

-- The identity of a finding: `sha256(rule_id + subject_id + variant)`, so the
-- same problem detected on Monday and on Friday is one row with a duration
-- rather than two findings that look like it got worse. The variant is in the
-- hash because one rule reports several flavours of its condition in a single
-- run — one hit per access state, per gap reason, per contradicted child — and
-- without it they would collapse onto each other and all but one would be lost.
-- It is a column as well as a hash input so the row says which flavour it is
-- without anybody having to recompute the hash to find out.
--
-- `rules_version` is stamped here because a finding produced under one
-- definition of a rule is not the same claim as one produced under another.
-- Changing a rule invalidates the findings it produced; it does not silently
-- reinterpret them.
--
-- `first_run_id` and `opened_at` answer two different questions and a
-- reopened finding is where they part company. `first_run_id` is the run that
-- opened this finding the first time ever; `opened_at` is the start of the
-- current spell. A problem that was fixed in March and recurred in November
-- has not been open since March, and ranking by duration must not say so.
CREATE TABLE IF NOT EXISTS risk_finding (
    finding_id    TEXT NOT NULL,
    release_id    TEXT NOT NULL,
    rule_id       TEXT NOT NULL,
    rules_version TEXT NOT NULL,
    category      TEXT NOT NULL,
    severity      TEXT NOT NULL,
    confidence    TEXT NOT NULL,
    subject_id    TEXT,
    subject       TEXT,
    subject_url   TEXT,
    variant       TEXT,
    title         TEXT NOT NULL,
    detail        TEXT,
    evidence      TEXT,
    action        TEXT,
    owner         TEXT,
    state         TEXT NOT NULL,
    first_run_id  TEXT NOT NULL,
    last_run_id   TEXT NOT NULL,
    opened_at     TEXT NOT NULL,
    changed_at    TEXT NOT NULL,
    resolved_at   TEXT,
    PRIMARY KEY (release_id, finding_id)
);

CREATE INDEX IF NOT EXISTS idx_finding_state
    ON risk_finding (release_id, state);

-- One sighting per run. `state` is the finding's state as of that run, so a
-- run that could not read the subject records `unobservable` and the finding
-- keeps its duration.
CREATE TABLE IF NOT EXISTS risk_observation (
    run_id      TEXT NOT NULL REFERENCES collection_run(run_id),
    finding_id  TEXT NOT NULL,
    release_id  TEXT NOT NULL,
    state       TEXT NOT NULL,
    severity    TEXT NOT NULL,
    confidence  TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    detail      TEXT,
    PRIMARY KEY (run_id, finding_id)
);

-- `target_ref` is what the source actually said; `target_id` is what it
-- resolved to, or NULL. A dependency on something outside the configured
-- scope is still a dependency, and dropping it would make the blocker report
-- quietly optimistic.
CREATE TABLE IF NOT EXISTS dependency (
    dependency_id TEXT PRIMARY KEY,
    source_id     TEXT NOT NULL,
    target_ref    TEXT NOT NULL,
    target_id     TEXT,
    direction     TEXT NOT NULL,
    provenance    TEXT NOT NULL,
    declared      INTEGER NOT NULL,
    detail        TEXT,
    first_seen_at TEXT NOT NULL,
    first_run_id  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dependency_source ON dependency (source_id);

CREATE TABLE IF NOT EXISTS dependency_observation (
    run_id        TEXT NOT NULL REFERENCES collection_run(run_id),
    dependency_id TEXT NOT NULL REFERENCES dependency(dependency_id),
    state         TEXT NOT NULL,
    observed_at   TEXT NOT NULL,
    PRIMARY KEY (run_id, dependency_id)
);
"""

#: Columns added to `work_item_state` in version 2, in the order the DDL
#: declares them. Named once so the migration and the writer cannot disagree.
V2_STATE_COLUMNS = ("status_reason", "issue_type", "labels", "fix_versions",
                    "milestone_due", "content_hash")


def _v1_to_v2(connection):
    """Add the raw fields the rollup needs, and split `finding` in two.

    `finding` in version 1 was declared and never written — nothing in the
    package inserted a row. The migration copies anything that is there anyway
    rather than assuming that, because a database this code did not write is
    exactly the case a migration exists for.
    """
    for column in V2_STATE_COLUMNS:
        connection.execute(f"ALTER TABLE work_item_state ADD COLUMN {column} TEXT")

    present = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "finding" in present:
        connection.execute(
            "INSERT OR IGNORE INTO risk_finding ("
            " finding_id, release_id, rule_id, rules_version, category,"
            " severity, confidence, subject_id, title, detail, action, owner,"
            " state, first_run_id, last_run_id, opened_at, changed_at"
            ") SELECT finding_id, release_id, 'legacy', 'v0', category,"
            " severity, confidence, subject_id, title, detail, action, owner,"
            " state, first_run_id, last_run_id, opened_at, changed_at"
            " FROM finding")
        connection.execute("DROP TABLE finding")


#: Each entry upgrades from `version` to `version + 1`.
MIGRATIONS = {1: _v1_to_v2}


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
