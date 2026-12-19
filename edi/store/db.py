"""Reading and writing the delivery database.

Everything a run produces is written inside one transaction. If the process is
interrupted the transaction is rolled back and the database holds the previous
runs intact — a half-written run that looks complete is worse than no run,
because the next comparison would read it as change.

Two rules are enforced here rather than left to callers:

- **Only a complete run may change `release_membership.current`.** A partial
  collection that could not read half the release must not be allowed to
  conclude that half the release left it.
- **`work_item_state` is never updated.** Re-committing the same `run_id` —
  which is what a retry is — deletes that run's rows and writes them again.
  Re-committing a *different* run appends. There is no path that edits an
  earlier run's observation in place.
"""

from __future__ import annotations

import os
import sqlite3

from .. import model
from .._jgr import util as _util
from . import schema


class Store:
    """A delivery database. One file, one release family, many runs."""

    def __init__(self, path, create=True):
        self.path = path
        if path != ":memory:":
            folder = os.path.dirname(os.path.abspath(path))
            if create and folder and not os.path.isdir(folder):
                os.makedirs(folder, mode=0o700, exist_ok=True)
        existed = path == ":memory:" or os.path.exists(path)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        with self.connection:
            self.schema_version = schema.apply(self.connection)
        if not existed and path != ":memory:":
            # The file holds internal delivery data: issue titles, owners,
            # release scope. It is outside the repository, but that only keeps
            # it out of git — the permissions are what keep it off other
            # accounts on this machine.
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # --- release and configuration ---------------------------------------

    def register_release(self, config, now=None):
        """Record the release and this version of its configuration.

        Idempotent: the same configuration registered twice is one row,
        because the version is a hash of the document.
        """
        stamp = now or _util.iso(_util.utcnow())
        with self.connection:
            self.connection.execute(
                "INSERT INTO release (release_id, name, product, status) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(release_id) DO UPDATE SET "
                "name = excluded.name, product = excluded.product, "
                "status = excluded.status",
                (config.release_id, config.name, config.product, config.status),
            )
            self.connection.execute(
                "INSERT OR IGNORE INTO release_config_version "
                "(config_version, release_id, captured_at, source_path, document) "
                "VALUES (?, ?, ?, ?, ?)",
                (config.version_hash, config.release_id, stamp,
                 config.source_path, _util.canonical(config.document)),
            )
            for milestone in config.milestones:
                self.connection.execute(
                    "INSERT OR REPLACE INTO milestone "
                    "(release_id, config_version, name, target_date, kind, source) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (config.release_id, config.version_hash, milestone["name"],
                     milestone["target"], milestone["kind"], milestone["source"]),
                )
        return config.version_hash

    # --- runs -------------------------------------------------------------

    def record(self, collection):
        """Persist one collection, atomically. Returns the run id."""
        run_id = collection.run_id
        stamp = collection.finished_at or _util.iso(_util.utcnow())

        with self.connection:  # one transaction; rollback on any exception
            self._clear_run(run_id)
            self.connection.execute(
                "INSERT OR REPLACE INTO collection_run ("
                " run_id, release_id, config_version, started_at, finished_at,"
                " trigger, status, completeness, items_observed,"
                " items_unreachable, gap_count, requests_jira, requests_github,"
                " truncated, note"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    collection.release_id,
                    collection.config_version,
                    collection.started_at,
                    stamp,
                    _checked(collection.trigger, model.RUN_TRIGGERS, "trigger"),
                    "committed",
                    _checked(collection.completeness, model.RUN_COMPLETENESS,
                             "completeness"),
                    collection.items_observed,
                    collection.items_unreachable,
                    len(collection.gaps),
                    collection.requests.get("jira", 0),
                    collection.requests.get("github", 0),
                    1 if collection.truncated else 0,
                    collection.note,
                ),
            )

            for index, gap in enumerate(collection.gaps):
                self.connection.execute(
                    "INSERT INTO collection_gap "
                    "(run_id, seq, subject, reason, detail, seed) "
                    "VALUES (?,?,?,?,?,?)",
                    (run_id, index, gap["subject"],
                     _checked(gap["reason"], model.GAP_REASONS, "gap reason"),
                     gap.get("detail"), gap.get("seed")),
                )

            self._write_items(run_id, stamp, collection)
            self._write_relationships(run_id, stamp, collection)
            self._write_memberships(run_id, collection)

        return run_id

    def _clear_run(self, run_id):
        """Make a retry of the same run id idempotent.

        Only this run's rows go. Earlier runs are untouched, which is the
        difference between retrying a collection and rewriting history.
        """
        for table in ("relationship_observation", "work_item_state",
                      "collection_gap"):
            self.connection.execute(f"DELETE FROM {table} WHERE run_id = ?",
                                    (run_id,))

    def _write_items(self, run_id, stamp, collection):
        for node in collection.nodes:
            item_id = node["itemId"]
            self.connection.execute(
                "INSERT OR IGNORE INTO work_item "
                "(item_id, system, item_key, repo, kind, first_seen_at, first_run_id) "
                "VALUES (?,?,?,?,?,?,?)",
                (item_id, node["system"], node["key"], node.get("repo"),
                 node["kind"], stamp, run_id),
            )
            state = collection.states.get(item_id, {})
            self.connection.execute(
                "INSERT OR REPLACE INTO work_item_state ("
                " run_id, item_id, observed_at, access, title, url, status_name,"
                " status_category, tracking_model, tracking_confidence, assignee,"
                " priority, estimate, depth, evidence_hash"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id, item_id, stamp,
                    _checked(node["access"], model.ACCESS, "access"),
                    state.get("title"), state.get("url"),
                    state.get("statusName"),
                    _checked(state.get("statusCategory", "unknown"),
                             model.STATUS_CATEGORIES, "status category"),
                    _checked(state.get("trackingModel", "unknown"),
                             model.TRACKING_MODELS, "tracking model"),
                    state.get("trackingConfidence"),
                    state.get("assignee"), state.get("priority"),
                    state.get("estimate"), node.get("depth"),
                    state.get("evidenceHash", ""),
                ),
            )

    def _write_relationships(self, run_id, stamp, collection):
        seen = set()
        for edge in collection.edges:
            relationship_id = _util.sha256(list(edge.key))
            seen.add(relationship_id)
            self.connection.execute(
                "INSERT OR IGNORE INTO relationship ("
                " relationship_id, source_id, target_id, kind, provenance,"
                " explicit, detail, first_seen_at, first_run_id"
                ") VALUES (?,?,?,?,?,?,?,?,?)",
                (relationship_id, edge.source, edge.target, edge.kind,
                 edge.provenance, 1 if edge.explicit else 0, edge.detail,
                 stamp, run_id),
            )
            self.connection.execute(
                "INSERT OR REPLACE INTO relationship_observation "
                "(run_id, relationship_id, state, observed_at) VALUES (?,?,?,?)",
                (run_id, relationship_id, "present", stamp),
            )

        # Every edge this database already knows about and did not see this
        # run. `absent` only where both ends were read successfully; otherwise
        # `unobservable`, because not looking is not the same as looking and
        # finding nothing.
        readable = {node["itemId"] for node in collection.nodes
                    if node["access"] == "ok"}
        for row in self.connection.execute(
            "SELECT relationship_id, source_id, target_id FROM relationship"
        ).fetchall():
            if row["relationship_id"] in seen:
                continue
            both_read = (row["source_id"] in readable
                         and row["target_id"] in readable)
            self.connection.execute(
                "INSERT OR REPLACE INTO relationship_observation "
                "(run_id, relationship_id, state, observed_at) VALUES (?,?,?,?)",
                (run_id, row["relationship_id"],
                 "absent" if both_read else "unobservable", stamp),
            )

    def _write_memberships(self, run_id, collection):
        complete = collection.completeness == "complete"
        for entry in collection.memberships:
            self.connection.execute(
                "INSERT INTO release_membership ("
                " release_id, item_id, role, provenance, commitment, seed_id,"
                " first_seen_run, last_seen_run, current"
                ") VALUES (?,?,?,?,?,?,?,?,1) "
                "ON CONFLICT(release_id, item_id, role) DO UPDATE SET "
                " provenance = excluded.provenance,"
                " commitment = excluded.commitment,"
                " seed_id = excluded.seed_id,"
                " last_seen_run = excluded.last_seen_run,"
                " current = 1",
                (collection.release_id, entry["itemId"],
                 _checked(entry["role"], model.MEMBERSHIP_ROLES, "role"),
                 _checked(entry["provenance"], model.MEMBERSHIP_PROVENANCE,
                          "membership provenance"),
                 _checked(entry.get("commitment", "unknown"), model.COMMITMENTS,
                          "commitment"),
                 entry.get("seedId"), run_id, run_id),
            )

        if not complete:
            # A partial run may add and refresh membership. It may not retire
            # any, because it does not know what it failed to see.
            return
        self.connection.execute(
            "UPDATE release_membership SET current = 0 "
            "WHERE release_id = ? AND last_seen_run <> ?",
            (collection.release_id, run_id),
        )

    # --- reading ----------------------------------------------------------

    def runs(self, release_id=None, limit=None):
        sql = "SELECT * FROM collection_run"
        params = []
        if release_id:
            sql += " WHERE release_id = ?"
            params.append(release_id)
        sql += " ORDER BY started_at DESC, run_id DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [dict(row) for row in self.connection.execute(sql, params)]

    def run(self, run_id):
        row = self.connection.execute(
            "SELECT * FROM collection_run WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def latest_run(self, release_id=None):
        rows = self.runs(release_id, limit=1)
        return rows[0] if rows else None

    def latest_complete_run(self, release_id):
        row = self.connection.execute(
            "SELECT * FROM collection_run WHERE release_id = ? "
            "AND completeness = 'complete' ORDER BY started_at DESC LIMIT 1",
            (release_id,),
        ).fetchone()
        return dict(row) if row else None

    def states(self, run_id):
        return [dict(row) for row in self.connection.execute(
            "SELECT s.*, i.system, i.item_key, i.repo, i.kind "
            "FROM work_item_state s JOIN work_item i USING (item_id) "
            "WHERE s.run_id = ? ORDER BY s.item_id", (run_id,))]

    def state_history(self, item_id):
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM work_item_state WHERE item_id = ? "
            "ORDER BY observed_at, run_id", (item_id,))]

    def gaps(self, run_id):
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM collection_gap WHERE run_id = ? ORDER BY seq",
            (run_id,))]

    def relationships(self, run_id=None, state=None):
        if run_id is None:
            return [dict(row) for row in self.connection.execute(
                "SELECT * FROM relationship ORDER BY relationship_id")]
        sql = ("SELECT r.*, o.state, o.observed_at FROM relationship r "
               "JOIN relationship_observation o USING (relationship_id) "
               "WHERE o.run_id = ?")
        params = [run_id]
        if state:
            sql += " AND o.state = ?"
            params.append(state)
        sql += " ORDER BY r.source_id, r.kind, r.target_id"
        return [dict(row) for row in self.connection.execute(sql, params)]

    def memberships(self, release_id, current_only=True):
        sql = "SELECT * FROM release_membership WHERE release_id = ?"
        if current_only:
            sql += " AND current = 1"
        sql += " ORDER BY item_id, role"
        return [dict(row) for row in self.connection.execute(sql, (release_id,))]

    def evidence_hashes(self, release_id):
        """The most recent hash per item, for incremental collection."""
        rows = self.connection.execute(
            "SELECT s.item_id, s.evidence_hash FROM work_item_state s "
            "JOIN collection_run r USING (run_id) "
            "WHERE r.release_id = ? ORDER BY r.started_at, s.run_id",
            (release_id,),
        )
        return {row["item_id"]: row["evidence_hash"] for row in rows}


def _checked(value, allowed, label):
    if value not in allowed:
        raise ValueError(
            f"{value!r} is not a permitted {label}; expected one of "
            + ", ".join(allowed)
        )
    return value
