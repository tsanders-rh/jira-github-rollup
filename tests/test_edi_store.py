#!/usr/bin/env python3
"""Tests for evidence hashing, the delivery database and the collector.

The load-bearing assertions here are the ones that stop a collection failure
reading as news:

- a relationship we could not check is `unobservable`, never `absent`;
- a partial run never retires a release membership;
- an item we could not read is `unknown`, never `todo`;
- history is appended, never edited, so two runs on one day are two runs.

Every fixture is synthetic.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakejira  # noqa: E402
import schema_v1  # noqa: E402
from edi import collect, config as config_mod, evidence, paths  # noqa: E402
from edi import traverse  # noqa: E402
from edi.sources.github import GithubSource  # noqa: E402
from edi.sources.jira import JiraClient  # noqa: E402
from edi.store import SCHEMA_VERSION, SchemaTooNew, Store  # noqa: E402
from edi.store import schema as schema_mod  # noqa: E402
from test_edi_sources import FakeResult, RecordingGh, minimal_document  # noqa: E402


# --- evidence -------------------------------------------------------------


ISSUE = {
    "key": "RHOAIENG-1234",
    "fields": {
        "summary": "An invented epic",
        "status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
        "issuetype": {"name": "Epic"},
        "labels": ["committed"],
        "updated": "2026-12-18T09:00:00.000+0000",
    },
}


class EvidenceHashTest(unittest.TestCase):
    def test_the_hash_covers_all_five_components(self):
        self.assertEqual(
            sorted(evidence.components(ISSUE)),
            sorted(evidence.COMPONENTS),
        )

    def test_a_pr_state_change_alone_moves_the_hash(self):
        # The criterion this module exists for: a release moves when a PR
        # merges, and nothing on the issue changes when it does.
        before = evidence.evidence_hash(
            ISSUE, pulls=[{"url": "https://example/pr/1", "state": "OPEN"}])
        after = evidence.evidence_hash(
            ISSUE, pulls=[{"url": "https://example/pr/1", "state": "MERGED",
                           "mergedAt": "2026-12-19T10:00:00Z"}])
        self.assertNotEqual(before, after)

    def test_a_ci_result_change_alone_moves_the_hash(self):
        before = evidence.evidence_hash(ISSUE, checks=[{"name": "e2e", "bucket": "pass"}])
        after = evidence.evidence_hash(ISSUE, checks=[{"name": "e2e", "bucket": "fail"}])
        self.assertNotEqual(before, after)

    def test_a_relationship_appearing_moves_the_hash(self):
        before = evidence.evidence_hash(ISSUE)
        after = evidence.evidence_hash(ISSUE, relationships=[
            {"source": "jira:RHOAIENG-1234", "target": "gh:example-org/alpha#7",
             "kind": "upstream_mapping", "provenance": "config-mapping"}])
        self.assertNotEqual(before, after)

    def test_a_milestone_moving_moves_the_hash(self):
        self.assertNotEqual(
            evidence.evidence_hash(ISSUE, milestone="2027-01-20"),
            evidence.evidence_hash(ISSUE, milestone="2027-02-03"),
        )

    def test_a_touched_but_unchanged_issue_keeps_its_hash(self):
        # `updated` ticks when someone adds a watcher. A hash that moves on
        # that defeats incremental collection as thoroughly as one that never
        # moves defeats correctness.
        touched = {"key": ISSUE["key"], "fields": dict(ISSUE["fields"])}
        touched["fields"]["updated"] = "2026-12-19T23:59:00.000+0000"
        self.assertEqual(evidence.evidence_hash(ISSUE),
                         evidence.evidence_hash(touched))

    def test_ordering_does_not_change_the_hash(self):
        one = evidence.evidence_hash(ISSUE, pulls=[{"url": "a", "state": "OPEN"},
                                                   {"url": "b", "state": "MERGED"}])
        other = evidence.evidence_hash(ISSUE, pulls=[{"url": "b", "state": "MERGED"},
                                                     {"url": "a", "state": "OPEN"}])
        self.assertEqual(one, other)

    def test_changed_components_names_which_one_moved(self):
        before = evidence.components(ISSUE, pulls=[{"url": "a", "state": "OPEN"}])
        after = evidence.components(ISSUE, pulls=[{"url": "a", "state": "MERGED"}])
        self.assertEqual(evidence.changed_components(before, after), ["pulls"])

    def test_an_item_never_seen_before_is_stale(self):
        self.assertTrue(evidence.stale(None, "sha256:anything"))
        self.assertTrue(evidence.stale("", "sha256:anything"))

    def test_an_unchanged_item_is_not_stale(self):
        digest = evidence.evidence_hash(ISSUE)
        self.assertFalse(evidence.stale(digest, digest))


# --- store fixtures -------------------------------------------------------


def node(item_id, system="jira", key=None, repo=None, kind="story", depth=0,
         access="ok"):
    return {"itemId": item_id, "system": system,
            "key": key or item_id.split(":", 1)[1], "repo": repo,
            "kind": kind, "depth": depth, "access": access, "roots": []}


def state(status_category="todo", tracking_model="jira-native", **extra):
    base = {"title": "An invented issue", "url": None, "statusName": "To Do",
            "statusCategory": status_category, "trackingModel": tracking_model,
            "trackingConfidence": "high", "assignee": None, "priority": None,
            "estimate": None, "evidenceHash": "sha256:0",
            "contentHash": "sha256:content-0"}
    base.update(extra)
    return base


def collection(run_id, nodes=(), states=None, edges=None, memberships=(),
               completeness="complete", gaps=(), release="example-3.7",
               dependencies=None):
    out = collect.Collection(release, "sha256:config", run_id)
    out.started_at = "2026-12-19T09:00:00Z"
    out.finished_at = "2026-12-19T09:05:00Z"
    out.completeness = completeness
    out.nodes = list(nodes)
    out.states = dict(states or {})
    out.gaps = list(gaps)
    out.memberships = list(memberships)
    if edges is not None:
        out.edges = edges
    if dependencies is not None:
        out.dependencies = dependencies
    return out


def membership(item_id, role="direct", provenance="seed-query",
               commitment="unknown", seed_id="release-scope"):
    return {"itemId": item_id, "role": role, "provenance": provenance,
            "commitment": commitment, "seedId": seed_id}


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)


# --- schema ---------------------------------------------------------------


def _version_1_database():
    """A database as the previous build left it, with a row in every table
    the migration touches."""
    connection = sqlite3.connect(":memory:")
    connection.executescript(schema_v1.DDL)
    connection.execute(
        "INSERT INTO schema_meta (key, value) VALUES ('schema_version', '1')")
    connection.execute(
        "INSERT INTO release (release_id, name) VALUES ('example-3.7', '3.7')")
    connection.execute(
        "INSERT INTO collection_run (run_id, release_id, config_version, "
        "started_at, trigger, status, completeness) "
        "VALUES ('run-1', 'example-3.7', 'sha256:c', '2026-12-18T09:00:00Z', "
        "'manual', 'committed', 'complete')")
    connection.execute(
        "INSERT INTO work_item (item_id, system, item_key, kind, "
        "first_seen_at, first_run_id) VALUES ('jira:RHOAIENG-1234', 'jira', "
        "'RHOAIENG-1234', 'epic', '2026-12-18T09:00:00Z', 'run-1')")
    connection.execute(
        "INSERT INTO work_item_state (run_id, item_id, observed_at, access, "
        "title, status_category, tracking_model, estimate, evidence_hash) "
        "VALUES ('run-1', 'jira:RHOAIENG-1234', '2026-12-18T09:00:00Z', 'ok', "
        "'An invented epic', 'in_progress', 'jira-native', 5.0, 'sha256:0')")
    connection.execute(
        "INSERT INTO release_membership (release_id, item_id, role, "
        "provenance, commitment, first_seen_run, last_seen_run) "
        "VALUES ('example-3.7', 'jira:RHOAIENG-1234', 'direct', 'seed-query', "
        "'committed', 'run-1', 'run-1')")
    connection.execute(
        "INSERT INTO finding (finding_id, release_id, category, severity, "
        "confidence, title, state, first_run_id, last_run_id, opened_at, "
        "changed_at) VALUES ('f1', 'example-3.7', 'planning-gap', 'medium', "
        "'high', 'An invented finding', 'open', 'run-1', 'run-1', "
        "'2026-12-18T09:00:00Z', '2026-12-18T09:00:00Z')")
    connection.commit()
    return connection


def _row_counts(connection):
    tables = [row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'")]
    return {name: connection.execute(
        f"SELECT count(*) FROM {name}").fetchone()[0] for name in tables}


class SchemaTest(StoreTest):
    def test_the_schema_records_its_version(self):
        row = self.store.connection.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
        self.assertEqual(int(row[0]), SCHEMA_VERSION)
        self.assertEqual(self.store.schema_version, SCHEMA_VERSION)

    def test_applying_the_schema_twice_is_harmless(self):
        with self.store.connection:
            self.assertEqual(schema_mod.apply(self.store.connection),
                             SCHEMA_VERSION)

    def test_a_newer_database_is_refused_rather_than_misread(self):
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        schema_mod.apply(connection)
        connection.execute(
            "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'",
            (str(SCHEMA_VERSION + 1),))
        with self.assertRaises(SchemaTooNew):
            schema_mod.apply(connection)

    def test_a_missing_migration_is_an_error_not_a_silent_skip(self):
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        schema_mod.apply(connection)
        connection.execute(
            "UPDATE schema_meta SET value = '0' WHERE key = 'schema_version'")
        with self.assertRaises(SchemaTooNew):
            schema_mod.apply(connection)

    def test_an_inferred_upstream_mapping_cannot_reach_the_database(self):
        # The same constraint as `relate.Relationship`, enforced a second time
        # where a future caller could otherwise write around it.
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.connection:
                self.store.connection.execute(
                    "INSERT INTO relationship (relationship_id, source_id, "
                    "target_id, kind, provenance, explicit, first_seen_at, "
                    "first_run_id) VALUES (?,?,?,?,?,?,?,?)",
                    ("r1", "jira:RHOAIENG-1234", "gh:example-org/alpha#7",
                     "upstream_mapping", "incidental-description", 0,
                     "2026-12-19T09:00:00Z", "run-1"))

    def test_a_version_1_database_migrates_and_keeps_every_row(self):
        connection = _version_1_database()
        self.addCleanup(connection.close)
        before = _row_counts(connection)

        self.assertEqual(schema_mod.apply(connection), SCHEMA_VERSION)

        after = _row_counts(connection)
        for table, count in before.items():
            if table == "finding":
                continue  # copied into risk_finding; asserted below
            self.assertEqual(after.get(table), count,
                             f"{table} lost rows across the migration")
        self.assertEqual(
            connection.execute("SELECT item_id, status_category, estimate "
                               "FROM work_item_state").fetchall(),
            [("jira:RHOAIENG-1234", "in_progress", 5.0)])

    def test_the_migration_adds_the_columns_the_rollup_reads(self):
        connection = _version_1_database()
        self.addCleanup(connection.close)
        schema_mod.apply(connection)
        columns = {row[1] for row in
                   connection.execute("PRAGMA table_info(work_item_state)")}
        for name in schema_mod.V2_STATE_COLUMNS:
            self.assertIn(name, columns)
        # Added, not back-filled with a guess: the previous build never read
        # these fields, so for an already-collected run they are unknown.
        self.assertEqual(
            connection.execute("SELECT status_reason, issue_type, labels "
                               "FROM work_item_state").fetchone(),
            (None, None, None))

    def test_a_version_1_finding_survives_as_a_risk_finding(self):
        connection = _version_1_database()
        self.addCleanup(connection.close)
        schema_mod.apply(connection)
        rows = connection.execute(
            "SELECT finding_id, rule_id, rules_version, title "
            "FROM risk_finding").fetchall()
        self.assertEqual(rows, [("f1", "legacy", "v0", "An invented finding")])
        self.assertNotIn("finding", {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")})

    def test_a_value_outside_a_vocabulary_is_refused_with_its_name(self):
        bad = collection("run-1", nodes=[node("jira:RHOAIENG-1234")],
                         states={"jira:RHOAIENG-1234": state(status_category="nearly")})
        with self.assertRaises(ValueError) as caught:
            self.store.record(bad)
        self.assertIn("status category", str(caught.exception))

    def test_the_phase_1_tables_arrive_with_a_version_1_migration(self):
        # The three tables the lifecycle and the blocker report need. A
        # migrated database that was missing one of them would fail on the
        # first collection, not at open.
        connection = _version_1_database()
        self.addCleanup(connection.close)
        schema_mod.apply(connection)
        present = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table in ("risk_finding", "risk_observation", "dependency",
                      "dependency_observation"):
            self.assertIn(table, present)


# --- the vocabularies on the Phase 1 tables -------------------------------


STAMP = "2026-12-19T09:00:00Z"


def finding_row(**overrides):
    row = {"finding_id": "f1", "rule_id": "an-invented-rule",
           "rules_version": "sha256:rules", "category": "planning-gap",
           "severity": "medium", "confidence": "high",
           "subject_id": "jira:RHOAIENG-1234", "subject": "RHOAIENG-1234",
           "variant": "no-link", "title": "An invented finding",
           "state": "open", "first_run_id": "run-1", "last_run_id": "run-1",
           "opened_at": STAMP, "changed_at": STAMP}
    row.update(overrides)
    return row


def observation_row(**overrides):
    row = {"run_id": "run-1", "finding_id": "f1", "state": "open",
           "severity": "medium", "confidence": "high", "observed_at": STAMP}
    row.update(overrides)
    return row


class FindingVocabularyTest(StoreTest):
    """A finding and its sighting are checked as strictly as a work item.

    The observation's `state` is the one that carries `unobservable`, and a
    value outside the vocabulary there is the quietest possible failure: it
    stores, it counts, and every reader looking for a known state skips it —
    so a parked finding reads as a resolved one.
    """

    def setUp(self):
        super().setUp()
        self.store.record(collection("run-1", nodes=[node("jira:RHOAIENG-1234")],
                                     states={"jira:RHOAIENG-1234": state()}))

    def record(self, row=None, observation=None):
        self.store.record_findings(
            "example-3.7", "run-1", [row or finding_row()],
            [observation or observation_row()])

    def test_a_well_formed_finding_and_sighting_are_stored(self):
        self.record()
        self.assertEqual([row["finding_id"]
                          for row in self.store.findings("example-3.7")], ["f1"])
        self.assertEqual([row["state"]
                          for row in self.store.finding_observations("run-1")],
                         ["open"])

    def test_a_confidence_outside_the_vocabulary_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.record(row=finding_row(confidence="fairly sure"))
        self.assertIn("confidence", str(caught.exception))

    def test_a_misspelled_observation_state_is_refused_not_stored(self):
        with self.assertRaises(ValueError) as caught:
            self.record(observation=observation_row(state="unobserveable"))
        self.assertIn("finding state", str(caught.exception))
        self.assertEqual(self.store.finding_observations("run-1"), [])

    def test_a_severity_outside_the_vocabulary_is_refused_on_the_sighting_too(self):
        with self.assertRaises(ValueError):
            self.record(observation=observation_row(severity="urgent"))


class DependencyVocabularyTest(StoreTest):
    """The same check, where a future caller could write around `Dependency`.

    `depend.Dependency` validates its own provenance; this asserts the store
    does too, for the same reason the `upstream_mapping` CHECK is in the
    schema as well as in `relate.py`.
    """

    def edge(self, **overrides):
        values = {"source": "jira:RHOAIENG-1234", "target_ref": "PLATFORM-900",
                  "target_id": None, "direction": "blocked_by",
                  "provenance": "jira-issue-link", "declared": True,
                  "detail": None}
        values.update(overrides)
        values["key"] = (values["source"], values["target_ref"],
                         values["direction"], values["provenance"])
        return SimpleNamespace(**values)

    def record(self, edge):
        self.store.record(collection(
            "run-1", nodes=[node("jira:RHOAIENG-1234")],
            states={"jira:RHOAIENG-1234": state()}, dependencies=[edge]))

    def test_a_declared_edge_is_stored_with_its_sighting(self):
        self.record(self.edge())
        rows = self.store.connection.execute(
            "SELECT provenance, state FROM dependency JOIN "
            "dependency_observation USING (dependency_id)").fetchall()
        self.assertEqual([tuple(row) for row in rows],
                         [("jira-issue-link", "present")])

    def test_a_provenance_outside_the_vocabulary_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.record(self.edge(provenance="somebody-said-so"))
        self.assertIn("dependency provenance", str(caught.exception))

    def test_a_direction_outside_the_vocabulary_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self.record(self.edge(direction="depends-on"))
        self.assertIn("dependency direction", str(caught.exception))


# --- runs and history -----------------------------------------------------


class RunHistoryTest(StoreTest):
    def item(self, run_id, status_category, run_time="09:00:00"):
        record = collection(run_id,
                            nodes=[node("jira:RHOAIENG-1234")],
                            states={"jira:RHOAIENG-1234":
                                    state(status_category=status_category)})
        record.started_at = f"2026-12-19T{run_time}Z"
        record.finished_at = f"2026-12-19T{run_time}Z"
        return record

    def test_several_runs_on_one_day_are_stored_distinctly(self):
        self.store.record(self.item("run-a", "todo", "09:00:00"))
        self.store.record(self.item("run-b", "in_progress", "13:00:00"))
        self.store.record(self.item("run-c", "done", "17:00:00"))
        self.assertEqual([row["run_id"] for row in self.store.runs()],
                         ["run-c", "run-b", "run-a"])
        self.assertEqual(
            [row["status_category"]
             for row in self.store.state_history("jira:RHOAIENG-1234")],
            ["todo", "in_progress", "done"],
        )

    def test_a_retry_neither_duplicates_nor_overwrites_an_earlier_run(self):
        self.store.record(self.item("run-a", "todo", "09:00:00"))
        self.store.record(self.item("run-b", "in_progress", "13:00:00"))
        # The same run id committed again: the retry.
        self.store.record(self.item("run-b", "in_progress", "13:00:00"))

        self.assertEqual(len(self.store.runs()), 2)
        history = self.store.state_history("jira:RHOAIENG-1234")
        self.assertEqual(len(history), 2)
        # run-a's observation is exactly as it was.
        self.assertEqual(history[0]["run_id"], "run-a")
        self.assertEqual(history[0]["status_category"], "todo")

    def test_a_retry_does_not_duplicate_this_run_s_gaps(self):
        gaps = [{"subject": "jira:RHOAIENG-1234", "reason": "forbidden",
                 "detail": "403", "seed": "release-scope"}]
        record = collection("run-a", nodes=[node("jira:RHOAIENG-1234")],
                            states={"jira:RHOAIENG-1234": state()},
                            completeness="partial", gaps=gaps)
        self.store.record(record)
        self.store.record(record)
        self.assertEqual(len(self.store.gaps("run-a")), 1)

    def test_an_interrupted_run_leaves_the_previous_one_intact(self):
        """One transaction, or none of it.

        A half-written run is worse than no run: the next comparison reads the
        missing half as scope that left the release.
        """
        self.store.record(self.item("run-a", "done", "09:00:00"))

        broken = self.item("run-b", "todo", "13:00:00")
        broken.memberships = [membership("jira:RHOAIENG-1234",
                                         commitment="not-a-commitment")]
        with self.assertRaises(ValueError):
            self.store.record(broken)

        self.assertEqual([row["run_id"] for row in self.store.runs()],
                         ["run-a"])
        history = self.store.state_history("jira:RHOAIENG-1234")
        self.assertEqual([row["run_id"] for row in history], ["run-a"])
        self.assertEqual(history[0]["status_category"], "done")
        self.assertEqual(self.store.states("run-b"), [])

    def test_nothing_in_the_package_updates_work_item_state(self):
        # History is the product. An in-place update is the silent loss of the
        # only record that a number was ever different.
        import ast

        source = os.path.join(ROOT, "edi")
        offenders = []
        for folder, _, filenames in os.walk(source):
            if "__pycache__" in folder:
                continue
            for filename in sorted(filenames):
                if not filename.endswith(".py"):
                    continue
                path = os.path.join(folder, filename)
                with open(path, "r", encoding="utf-8") as handle:
                    tree = ast.parse(handle.read(), filename=path)
                for element in ast.walk(tree):
                    if not isinstance(element, ast.Constant):
                        continue
                    if not isinstance(element.value, str):
                        continue
                    text = " ".join(element.value.split()).lower()
                    if "update work_item_state" in text:
                        offenders.append(path)
        self.assertEqual(offenders, [])

    def test_the_run_records_what_it_saw_and_what_it_missed(self):
        record = collection(
            "run-a",
            nodes=[node("jira:RHOAIENG-1234"),
                   node("jira:RHOAIENG-1235", access="forbidden")],
            states={"jira:RHOAIENG-1234": state(),
                    "jira:RHOAIENG-1235": state(status_category="unknown",
                                                tracking_model="inaccessible")},
            completeness="partial",
            gaps=[{"subject": "jira:RHOAIENG-1235", "reason": "forbidden",
                   "detail": None, "seed": None}],
        )
        self.store.record(record)
        row = self.store.latest_run()
        self.assertEqual(row["items_observed"], 1)
        self.assertEqual(row["items_unreachable"], 1)
        self.assertEqual(row["gap_count"], 1)
        self.assertEqual(row["completeness"], "partial")
        # Committed and complete are different claims.
        self.assertEqual(row["status"], "committed")

    def test_the_latest_complete_run_skips_partial_ones(self):
        self.store.record(self.item("run-a", "todo", "09:00:00"))
        partial = self.item("run-b", "in_progress", "13:00:00")
        partial.completeness = "partial"
        self.store.record(partial)
        self.assertEqual(
            self.store.latest_complete_run("example-3.7")["run_id"], "run-a")
        self.assertEqual(self.store.latest_run()["run_id"], "run-b")

    def test_evidence_hashes_return_the_most_recent_per_item(self):
        first = self.item("run-a", "todo", "09:00:00")
        first.states["jira:RHOAIENG-1234"]["evidenceHash"] = "sha256:one"
        second = self.item("run-b", "in_progress", "13:00:00")
        second.states["jira:RHOAIENG-1234"]["evidenceHash"] = "sha256:two"
        self.store.record(first)
        self.store.record(second)
        self.assertEqual(self.store.evidence_hashes("example-3.7"),
                         {"jira:RHOAIENG-1234": "sha256:two"})

    def test_a_pr_state_change_alone_marks_the_item_for_re_collection(self):
        issue = dict(ISSUE)
        before = evidence.evidence_hash(
            issue, pulls=[{"url": "https://example/pr/1", "state": "OPEN"}])
        record = self.item("run-a", "in_progress", "09:00:00")
        record.states["jira:RHOAIENG-1234"]["evidenceHash"] = before
        self.store.record(record)

        # Nothing about the issue moved. The PR merged.
        after = evidence.evidence_hash(
            issue, pulls=[{"url": "https://example/pr/1", "state": "MERGED",
                           "mergedAt": "2026-12-19T10:00:00Z"}])
        stored = self.store.evidence_hashes("example-3.7")
        self.assertTrue(evidence.stale(stored["jira:RHOAIENG-1234"], after))


# --- relationships --------------------------------------------------------


class RelationshipObservationTest(StoreTest):
    def edges(self):
        from edi.relate import RelationshipSet

        edges = RelationshipSet()
        edges.record("jira:RHOAIENG-1234", "jira:RHOAIENG-1235", "parent",
                     "jira-parent")
        return edges

    def both_nodes(self, access_child="ok"):
        return [node("jira:RHOAIENG-1234", kind="epic"),
                node("jira:RHOAIENG-1235", depth=1, access=access_child)]

    def states_for(self, nodes):
        return {entry["itemId"]: state() for entry in nodes}

    def test_an_edge_seen_this_run_is_present(self):
        nodes = self.both_nodes()
        self.store.record(collection("run-a", nodes=nodes,
                                     states=self.states_for(nodes),
                                     edges=self.edges()))
        rows = self.store.relationships("run-a")
        self.assertEqual([row["state"] for row in rows], ["present"])
        self.assertEqual(rows[0]["provenance"], "jira-parent")

    def test_an_edge_gone_from_a_fully_read_graph_is_absent(self):
        nodes = self.both_nodes()
        self.store.record(collection("run-a", nodes=nodes,
                                     states=self.states_for(nodes),
                                     edges=self.edges()))
        # Both ends read again, the parent link removed in Jira.
        self.store.record(collection("run-b", nodes=nodes,
                                     states=self.states_for(nodes)))
        rows = self.store.relationships("run-b")
        self.assertEqual([row["state"] for row in rows], ["absent"])

    def test_an_edge_we_could_not_check_is_unobservable_not_absent(self):
        # The rule that stops a collection failure looking like scope removal.
        nodes = self.both_nodes()
        self.store.record(collection("run-a", nodes=nodes,
                                     states=self.states_for(nodes),
                                     edges=self.edges()))
        unreadable = self.both_nodes(access_child="forbidden")
        self.store.record(collection("run-b", nodes=unreadable,
                                     states=self.states_for(unreadable),
                                     completeness="partial"))
        rows = self.store.relationships("run-b")
        self.assertEqual([row["state"] for row in rows], ["unobservable"])
        self.assertEqual(self.store.relationships("run-b", state="absent"), [])

    def test_an_edge_whose_ends_were_not_visited_at_all_is_unobservable(self):
        nodes = self.both_nodes()
        self.store.record(collection("run-a", nodes=nodes,
                                     states=self.states_for(nodes),
                                     edges=self.edges()))
        other = [node("jira:RHOAIENG-9999")]
        self.store.record(collection("run-b", nodes=other,
                                     states=self.states_for(other)))
        self.assertEqual([row["state"] for row in self.store.relationships("run-b")],
                         ["unobservable"])

    def test_the_edge_itself_is_recorded_once_across_runs(self):
        nodes = self.both_nodes()
        for run_id in ("run-a", "run-b"):
            self.store.record(collection(run_id, nodes=nodes,
                                         states=self.states_for(nodes),
                                         edges=self.edges()))
        self.assertEqual(len(self.store.relationships()), 1)
        self.assertEqual(self.store.relationships()[0]["first_run_id"], "run-a")


# --- membership -----------------------------------------------------------


class MembershipTest(StoreTest):
    def run_with(self, run_id, items, completeness="complete"):
        nodes = [node(item) for item in items]
        return collection(run_id, nodes=nodes,
                          states={item: state() for item in items},
                          memberships=[membership(item) for item in items],
                          completeness=completeness)

    def test_a_complete_run_retires_an_item_it_no_longer_sees(self):
        self.store.record(self.run_with("run-a", ["jira:A", "jira:B"]))
        self.store.record(self.run_with("run-b", ["jira:A"]))
        current = [row["item_id"] for row in self.store.memberships("example-3.7")]
        self.assertEqual(current, ["jira:A"])
        # Retired, not deleted: the history of having been in scope survives.
        everything = self.store.memberships("example-3.7", current_only=False)
        self.assertEqual(len(everything), 2)

    def test_a_partial_run_never_retires_anything(self):
        # A collection that could not read half the release must not conclude
        # that half the release left it.
        self.store.record(self.run_with("run-a", ["jira:A", "jira:B"]))
        self.store.record(self.run_with("run-b", ["jira:A"], completeness="partial"))
        self.assertEqual(
            sorted(row["item_id"] for row in self.store.memberships("example-3.7")),
            ["jira:A", "jira:B"],
        )

    def test_a_failed_run_never_retires_anything(self):
        self.store.record(self.run_with("run-a", ["jira:A", "jira:B"]))
        empty = collection("run-b", completeness="failed")
        self.store.record(empty)
        self.assertEqual(len(self.store.memberships("example-3.7")), 2)

    def test_the_first_run_that_saw_an_item_is_kept(self):
        self.store.record(self.run_with("run-a", ["jira:A"]))
        self.store.record(self.run_with("run-b", ["jira:A"]))
        row = self.store.memberships("example-3.7")[0]
        self.assertEqual(row["first_seen_run"], "run-a")
        self.assertEqual(row["last_seen_run"], "run-b")

    def test_two_roles_for_one_item_are_two_rows(self):
        record = collection(
            "run-a", nodes=[node("jira:A")], states={"jira:A": state()},
            memberships=[membership("jira:A", role="direct"),
                         membership("jira:A", role="shared",
                                    provenance="parent-of-member")])
        self.store.record(record)
        self.assertEqual(
            [row["role"] for row in self.store.memberships("example-3.7")],
            ["direct", "shared"],
        )


# --- configuration versions ----------------------------------------------


class ReleaseRegistrationTest(StoreTest):
    def test_registering_the_same_configuration_twice_is_one_version(self):
        config = config_mod.validate(minimal_document())
        self.store.register_release(config)
        self.store.register_release(config)
        rows = self.store.connection.execute(
            "SELECT * FROM release_config_version").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["config_version"], config.version_hash)

    def test_editing_the_configuration_is_a_new_version_not_an_edit(self):
        first = config_mod.validate(minimal_document())
        self.store.register_release(first)
        second = config_mod.validate(minimal_document(milestones=[
            {"name": "feature-freeze", "target": "2027-02-03"}]))
        self.store.register_release(second)
        versions = [row["config_version"] for row in self.store.connection.execute(
            "SELECT config_version FROM release_config_version ORDER BY captured_at")]
        self.assertEqual(len(set(versions)), 2)

    def test_a_milestone_without_a_date_is_stored_not_dropped(self):
        config = config_mod.validate(minimal_document())
        self.store.register_release(config)
        rows = {row["name"]: row["target_date"] for row in
                self.store.connection.execute("SELECT name, target_date FROM milestone")}
        self.assertEqual(rows["code-freeze"], None)
        self.assertIn("feature-freeze", rows)


# --- on-disk layout -------------------------------------------------------


class PathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.previous = os.environ.get("EDI_HOME")
        os.environ["EDI_HOME"] = os.path.join(self.tmp, "edi-home")
        self.addCleanup(self._restore)

    def _restore(self):
        if self.previous is None:
            os.environ.pop("EDI_HOME", None)
        else:
            os.environ["EDI_HOME"] = self.previous

    def test_edi_home_overrides_the_default_root(self):
        self.assertTrue(paths.home().startswith(self.tmp))

    def test_the_default_root_sits_under_the_skill_s_one_directory(self):
        os.environ.pop("EDI_HOME")
        # Constraint 5 names exactly one directory outside Jira. A second
        # top-level directory would be a change to it, not a convenience.
        from edi._jgr import cache as jgr_cache

        self.assertTrue(paths.home().startswith(jgr_cache.home()))

    def test_a_release_directory_is_private_to_this_account(self):
        folder = paths.release_dir("example-3.7", create=True)
        self.assertTrue(os.path.isdir(folder))
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)

    def test_the_database_file_is_private_to_this_account(self):
        path = paths.database("example-3.7", create=True)
        store = Store(path)
        self.addCleanup(store.close)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_two_releases_do_not_share_a_database(self):
        self.assertNotEqual(paths.database("example-3.7"),
                            paths.database("example-3.8"))


# --- the collector --------------------------------------------------------


SEED_JQL = 'fixVersion = "Example 3.7"'


def jira_issue(key, issuetype="Story", status="To Do", category="new", **extra):
    return fakejira.issue(key, issuetype=issuetype, status=status,
                          category=category, **extra)


class CollectorHarness:
    """Shared setup, deliberately not a `TestCase`."""

    def collect(self, world, document=None, gh_responses=None, **kwargs):
        self.config = config_mod.validate(document or minimal_document())
        jira = JiraClient(base_url="https://example.atlassian.net", token="t",
                          transport=fakejira.transport(world))
        self.gh = RecordingGh(gh_responses)
        github = GithubSource(self.config, gh=self.gh)
        collector = collect.Collector(self.config, jira=jira, github=github)
        return collector.run(**kwargs)


class UnreadSurfaceTest(unittest.TestCase):
    """Which half of an item a gap says went unread.

    `derive_tracking_model` answers `unknown` instead of `not-established`
    only if it is told the surface was refused rather than empty, and the
    only record of that is the gap's subject.
    """

    def nodes(self):
        return {"jira:RHOAIENG-1234": traverse.Node(
            "jira:RHOAIENG-1234", "jira", "RHOAIENG-1234", kind="epic")}

    def surfaces(self, *subjects):
        gaps = [{"subject": subject, "reason": "forbidden"}
                for subject in subjects]
        return collect.unread_surfaces(gaps, self.nodes())

    def test_a_bare_item_id_marks_that_item_s_own_system(self):
        self.assertEqual(self.surfaces("jira:RHOAIENG-1234"),
                         {("jira:RHOAIENG-1234", "jira")})

    def test_each_link_surface_marks_the_github_side_of_the_named_item(self):
        for suffix in (" remote links", " sub-issues", " timeline", " checks"):
            self.assertEqual(self.surfaces("jira:RHOAIENG-1234" + suffix),
                             {("jira:RHOAIENG-1234", "github")}, suffix)

    def test_a_gap_about_an_item_we_never_recorded_is_ignored(self):
        # A seed query that was refused has the JQL as its subject; there is
        # no node to attribute it to and inventing one would be worse.
        self.assertEqual(self.surfaces("seed release-scope"), set())

    def test_no_gaps_means_nothing_is_marked_unread(self):
        self.assertEqual(collect.unread_surfaces([], self.nodes()), set())


class CollectorTest(CollectorHarness, unittest.TestCase):
    def test_a_run_id_is_distinct_for_two_runs_in_the_same_second(self):
        from edi._jgr import util as jgr_util

        now = jgr_util.utcnow()
        self.assertNotEqual(collect.new_run_id(now), collect.new_run_id(now))

    def test_run_ids_sort_in_the_order_the_runs_happened(self):
        from datetime import timedelta

        from edi._jgr import util as jgr_util

        now = jgr_util.utcnow()
        earlier = collect.new_run_id(now)
        later = collect.new_run_id(now + timedelta(hours=4))
        self.assertLess(earlier, later)

    def test_a_jira_status_becomes_a_normalized_bucket_and_keeps_its_name(self):
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic",
                                                  "In Progress", "indeterminate")]},
                 "children": {}}
        result = self.collect(world)
        entry = result.states["jira:RHOAIENG-1234"]
        self.assertEqual(entry["statusCategory"], "in_progress")
        self.assertEqual(entry["statusName"], "In Progress")

    def test_a_status_override_wins_over_the_category(self):
        # The site that resolves "Won't Do" into Jira's done category.
        document = minimal_document()
        document["jira"]["statusOverrides"] = {"Won't Do": "not_planned"}
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic",
                                                  "Won't Do", "done")]},
                 "children": {}}
        result = self.collect(world, document)
        self.assertEqual(result.states["jira:RHOAIENG-1234"]["statusCategory"],
                         "not_planned")

    def test_an_unreadable_item_is_unknown_and_never_todo(self):
        document = minimal_document(
            mappings=[{"jira": "RHOAIENG-1234", "github": "example-org/alpha#7",
                       "approvedBy": "a.director"}])
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {}}
        responses = {("issue_view", "example-org/alpha", "7"):
                     FakeResult(False, error="HTTP 403: SAML", status="forbidden")}
        result = self.collect(world, document, gh_responses=responses)
        entry = result.states["gh:example-org/alpha#7"]
        self.assertEqual(entry["statusCategory"], "unknown")
        self.assertEqual(entry["trackingModel"], "inaccessible")

    def test_jira_execution_without_a_github_link_is_reported_as_jira_native(self):
        # An epic with no GitHub link is not automatically deficient.
        world = {
            "search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {"RHOAIENG-1234": [
                jira_issue("RHOAIENG-1235", status="In Progress",
                           category="indeterminate"),
                jira_issue("RHOAIENG-1236"),
            ]},
        }
        result = self.collect(world)
        entry = result.states["jira:RHOAIENG-1234"]
        self.assertEqual(entry["trackingModel"], "jira-native")
        self.assertEqual(entry["trackingConfidence"], "medium")

    def test_a_finished_epic_is_execution_even_if_its_children_are_not(self):
        # The epic's own status is movement. Counting only children classed a
        # Done epic with one stale open child as "nothing executing anywhere",
        # which then produced a planning gap against finished work.
        world = {
            "search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic", "Done",
                                             "done")]},
            "children": {"RHOAIENG-1234": [jira_issue("RHOAIENG-1235")]},
        }
        result = self.collect(world)
        self.assertEqual(result.states["jira:RHOAIENG-1234"]["trackingModel"],
                         "jira-native")

    def test_a_refused_child_query_is_unknown_and_never_not_established(self):
        # `not-established` asserts that work is planned and unstarted. We did
        # not read the children, so we cannot assert that about them.
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {}, "forbiddenChildren": ["RHOAIENG-1234"]}
        result = self.collect(world)
        entry = result.states["jira:RHOAIENG-1234"]
        self.assertEqual(entry["trackingModel"], "unknown")
        self.assertEqual(entry["trackingConfidence"], "low")

    def test_an_unreadable_link_list_weakens_the_answer_rather_than_ruling_github_out(self):
        # We read the epic but not its remote links: a link may exist and we
        # cannot tell. "No link found" would be a claim we have not earned.
        world = {
            "search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {"RHOAIENG-1234": [
                jira_issue("RHOAIENG-1235", status="In Progress",
                           category="indeterminate")]},
            "forbiddenRemoteLinks": ["RHOAIENG-1234"],
        }
        entry = self.collect(world).states["jira:RHOAIENG-1234"]
        self.assertEqual(entry["trackingModel"], "jira-native")
        # `medium` is what an epic with no link and no unread surface gets.
        # This one could still be hybrid, so it is weaker than that.
        self.assertEqual(entry["trackingConfidence"], "low")

    def test_an_unreadable_link_list_with_no_movement_is_unknown(self):
        world = {
            "search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {"RHOAIENG-1234": [jira_issue("RHOAIENG-1235")]},
            "forbiddenRemoteLinks": ["RHOAIENG-1234"],
        }
        entry = self.collect(world).states["jira:RHOAIENG-1234"]
        self.assertEqual(entry["trackingModel"], "unknown")

    def test_untouched_jira_children_with_a_live_upstream_is_github_native(self):
        document = minimal_document(
            mappings=[{"jira": "RHOAIENG-1234", "github": "example-org/alpha#7",
                       "approvedBy": "a.director"}])
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {"RHOAIENG-1234": [jira_issue("RHOAIENG-1235")]}}
        responses = {
            ("issue_view", "example-org/alpha", "7"):
                FakeResult(True, {"number": 7, "state": "open"}),
            ("sub_issues", "example-org/alpha", "7"):
                FakeResult(True, [{"number": 8}]),
            ("issue_view", "example-org/alpha", 8):
                FakeResult(True, {"number": 8, "state": "closed"}),
            ("sub_issues", "example-org/alpha", 8): FakeResult(True, []),
            ("timeline", "example-org/alpha", "7"): FakeResult(True, []),
            ("timeline", "example-org/alpha", 8): FakeResult(True, []),
        }
        result = self.collect(world, document, gh_responses=responses)
        self.assertEqual(result.states["jira:RHOAIENG-1234"]["trackingModel"],
                         "github-native")

    def test_a_fix_version_does_not_imply_a_commitment_by_default(self):
        world = {"search": {SEED_JQL: [jira_issue(
            "RHOAIENG-1234", "Epic", fixVersions=[{"name": "Example 3.7"}])]},
            "children": {}}
        result = self.collect(world)
        self.assertEqual(result.memberships[0]["commitment"], "unknown")

    def test_a_fix_version_implies_a_commitment_when_configured_to(self):
        document = minimal_document(commitment={"fixVersionImplies": "committed"})
        world = {"search": {SEED_JQL: [jira_issue(
            "RHOAIENG-1234", "Epic", fixVersions=[{"name": "Example 3.7"}])]},
            "children": {}}
        result = self.collect(world, document)
        self.assertEqual(result.memberships[0]["commitment"], "committed")

    def test_a_label_rule_beats_the_default(self):
        document = minimal_document(
            commitment={"default": "unknown", "labels": {"stretch": "stretch"}})
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic",
                                                  labels=["stretch"])]},
                 "children": {}}
        result = self.collect(world, document)
        self.assertEqual(result.memberships[0]["commitment"], "stretch")

    def test_seed_hits_are_direct_scope_and_their_children_are_contributing(self):
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {"RHOAIENG-1234": [jira_issue("RHOAIENG-1235")]}}
        result = self.collect(world)
        roles = {row["itemId"]: (row["role"], row["provenance"])
                 for row in result.memberships}
        self.assertEqual(roles["jira:RHOAIENG-1234"], ("direct", "seed-query"))
        self.assertEqual(roles["jira:RHOAIENG-1235"],
                         ("contributing", "parent-of-member"))

    def test_an_item_in_two_seeds_keeps_both_roles(self):
        document = minimal_document()
        document["jira"]["seeds"] = [
            {"id": "release-scope", "jql": SEED_JQL},
            {"id": "shared-work", "jql": "project = OTHER", "role": "shared"},
        ]
        shared = jira_issue("RHOAIENG-1234", "Epic")
        world = {"search": {SEED_JQL: [shared], "project = OTHER": [shared]},
                 "children": {}}
        result = self.collect(world, document)
        self.assertEqual(sorted(row["role"] for row in result.memberships),
                         ["direct", "shared"])

    def test_the_summary_always_carries_freshness_and_completeness(self):
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {}}
        summary = self.collect(world).summary()
        for key in ("runId", "collectedAt", "completeness", "itemsObserved",
                    "itemsUnreachable", "gapCount", "gapsByReason",
                    "configVersion"):
            self.assertIn(key, summary)
        self.assertEqual(summary["completeness"], "complete")

    def test_a_collection_that_saw_nothing_is_failed_not_empty_and_clean(self):
        result = self.collect({"search": {}, "children": {}})
        self.assertEqual(result.completeness, "failed")
        self.assertEqual(result.items_observed, 0)

    def test_an_evidence_hash_is_produced_for_every_item(self):
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {"RHOAIENG-1234": [jira_issue("RHOAIENG-1235")]}}
        result = self.collect(world)
        hashes = {entry["evidenceHash"] for entry in result.states.values()}
        self.assertEqual(len(hashes), 2)
        self.assertTrue(all(digest.startswith("sha256:") for digest in hashes))

    def test_a_milestone_change_alone_restates_every_evidence_hash(self):
        # A date moving is a change to what the item's delivery means, even
        # though nothing about the issue moved.
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {}}
        before = self.collect(world).states["jira:RHOAIENG-1234"]["evidenceHash"]
        moved = minimal_document(milestones=[
            {"name": "feature-freeze", "target": "2027-02-03"}])
        after = self.collect(world, moved).states["jira:RHOAIENG-1234"]["evidenceHash"]
        self.assertNotEqual(before, after)


class CollectorStoreTest(CollectorHarness, unittest.TestCase):
    def test_a_collection_round_trips_through_the_database(self):
        world = {
            "search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {"RHOAIENG-1234": [jira_issue("RHOAIENG-1235")]},
        }
        result = self.collect(world, run_id="run-a")
        with Store(":memory:") as store:
            store.register_release(self.config)
            store.record(result)
            states = store.states("run-a")
            self.assertEqual([row["item_id"] for row in states],
                             ["jira:RHOAIENG-1234", "jira:RHOAIENG-1235"])
            self.assertEqual(states[0]["kind"], "epic")
            self.assertEqual(
                [row["kind"] for row in store.relationships("run-a")], ["parent"])
            self.assertEqual(len(store.memberships("example-3.7")), 2)

    def test_a_partial_collection_is_recorded_as_partial(self):
        world = {"search": {SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {},
                 "forbiddenChildren": ["RHOAIENG-1234"]}
        result = self.collect(world, run_id="run-a")
        with Store(":memory:") as store:
            store.record(result)
            row = store.latest_run()
            self.assertEqual(row["completeness"], "partial")
            self.assertEqual([gap["reason"] for gap in store.gaps("run-a")],
                             ["forbidden"])


if __name__ == "__main__":
    unittest.main()
