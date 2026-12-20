#!/usr/bin/env python3
"""Tests for change detection against a named baseline.

The assertions that matter most are the four refusals in `edi/compare.py`:

- one stored run reports `no-baseline`, never a release that is all new;
- a partial run never retires scope, however obvious the absence looks;
- an item that went unreadable is `access-lost`, never `removed`;
- scope leaving is `removed` and is never a completion.

Every fixture is synthetic.
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from edi import compare, config as config_mod, model  # noqa: E402
from edi.relate import RelationshipSet  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_sources import minimal_document  # noqa: E402
from test_edi_store import collection, membership, node, state  # noqa: E402


def cfg(**overrides):
    return config_mod.validate(minimal_document(**overrides))


def item(item_id, access="ok", kind="story", repo=None, key=None, **overrides):
    """One item as a run observed it: a walk node plus its state."""
    return {"itemId": item_id, "access": access, "kind": kind, "repo": repo,
            "key": key, "overrides": overrides}


def record(store, run_id, items, started="2026-12-19T09:00:00Z",
           completeness="complete", edges=(), config_version="sha256:config",
           release="example-3.7"):
    """Persist one run built out of `item()` entries."""
    nodes, states, members = [], {}, []
    for entry in items:
        item_id = entry["itemId"]
        system = "github" if item_id.startswith("gh:") else "jira"
        nodes.append(node(item_id, system=system,
                          key=entry["key"] or item_id.split(":", 1)[1],
                          repo=entry["repo"], kind=entry["kind"],
                          access=entry["access"]))
        states[item_id] = state(**entry["overrides"])
        members.append(membership(item_id, commitment="committed"))

    relationships = RelationshipSet()
    for source, target, kind in edges:
        relationships.record(source, target, kind, "jira-parent")

    made = collection(run_id, nodes=nodes, states=states,
                      edges=relationships, memberships=members,
                      completeness=completeness, release=release)
    made.started_at = started
    made.finished_at = started
    made.config_version = config_version
    store.record(made)
    return store.run(run_id)


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.config = cfg()
        self.store.register_release(self.config)

    def changes(self, run, spec=None, config=None):
        return compare.build(self.store, config or self.config, run, spec=spec)

    def kinds(self, block):
        return [change["kind"] for change in block["changes"]]

    def only(self, block, item_id=None):
        """The single change in a block, asserted to be single."""
        found = [change for change in block["changes"]
                 if item_id is None or change["itemId"] == item_id]
        self.assertEqual(len(found), 1, self.kinds(block))
        return found[0]


# --- baseline selection ---------------------------------------------------


class BaselineTest(CompareTest):
    def test_one_run_reports_no_baseline_rather_than_a_release_of_new_items(self):
        run = record(self.store, "run-1",
                     [item("jira:RHOAIENG-1234"), item("jira:RHOAIENG-1235")])
        block = self.changes(run)

        self.assertEqual(block["baseline"]["state"], model.NO_BASELINE)
        self.assertEqual(block["changes"], [])
        self.assertEqual(block["total"], 0)
        self.assertIn("first stored collection", block["baseline"]["reason"])
        # The failure this test exists for: two items in the release and a
        # report that calls both of them additions.
        self.assertEqual(block["counts"]["added"], 0)

    def test_previous_is_the_run_immediately_before_this_one(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-17T09:00:00Z")
        record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z")
        run = record(self.store, "run-3", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")

        block = self.changes(run, "previous")
        self.assertEqual(block["baseline"]["run"]["runId"], "run-2")

    def test_yesterday_skips_an_earlier_run_on_the_same_day(self):
        # Two collections this morning. The second compared against the first
        # would answer a different question from the one "yesterday" asks.
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z")
        record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
               started="2026-12-19T07:00:00Z")
        run = record(self.store, "run-3", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")

        self.assertEqual(self.changes(run, "yesterday")["baseline"]["run"]["runId"],
                         "run-1")
        self.assertEqual(self.changes(run, "previous")["baseline"]["run"]["runId"],
                         "run-2")

    def test_a_window_longer_than_the_history_is_named_unavailable(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z")
        run = record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")

        block = self.changes(run, "7-days")
        self.assertEqual(block["baseline"]["state"], model.BASELINE_UNAVAILABLE)
        # Unavailable, and it says how far back the history does go.
        self.assertIn("2026-12-18T09:00:00Z", block["baseline"]["reason"])
        self.assertEqual(block["changes"], [])

    def test_a_window_inside_the_history_resolves(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-01T09:00:00Z")
        record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z")
        run = record(self.store, "run-3", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")
        self.assertEqual(self.changes(run, "7-days")["baseline"]["run"]["runId"],
                         "run-1")

    def test_a_pinned_date_takes_the_last_run_of_that_day(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-15T09:00:00Z")
        record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
               started="2026-12-15T17:00:00Z")
        record(self.store, "run-3", [item("jira:RHOAIENG-1234")],
               started="2026-12-16T09:00:00Z")
        run = record(self.store, "run-4", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")
        self.assertEqual(
            self.changes(run, "2026-12-15")["baseline"]["run"]["runId"], "run-2")

    def test_first_is_the_oldest_run_for_the_release(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-01T09:00:00Z")
        record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z")
        run = record(self.store, "run-3", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")
        self.assertEqual(self.changes(run, "first")["baseline"]["run"]["runId"],
                         "run-1")

    def test_a_run_id_selects_that_exact_run(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-01T09:00:00Z")
        record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z")
        run = record(self.store, "run-3", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")
        self.assertEqual(self.changes(run, "run-1")["baseline"]["run"]["runId"],
                         "run-1")

    def test_an_unrecognized_baseline_is_refused_rather_than_guessed(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z")
        run = record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")
        block = self.changes(run, "last tuesday")
        self.assertEqual(block["baseline"]["state"], model.BASELINE_UNAVAILABLE)
        self.assertIn("not a baseline", block["baseline"]["reason"])

    def test_the_release_config_supplies_the_default_baseline(self):
        config = cfg(changeDetection={"baseline": "first"})
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-01T09:00:00Z")
        record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z")
        run = record(self.store, "run-3", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")
        block = self.changes(run, config=config)
        self.assertEqual(block["baseline"]["requested"], "first")
        self.assertEqual(block["baseline"]["run"]["runId"], "run-1")


# --- the typed changes ----------------------------------------------------


class ChangeKindTest(CompareTest):
    def two_runs(self, before, after, completeness="complete",
                 before_edges=(), after_edges=()):
        record(self.store, "run-1", before, started="2026-12-18T09:00:00Z",
               edges=before_edges)
        run = record(self.store, "run-2", after, started="2026-12-19T09:00:00Z",
                     completeness=completeness, edges=after_edges)
        return self.changes(run, "previous")

    def test_an_item_first_seen_this_run_is_added(self):
        block = self.two_runs([item("jira:RHOAIENG-1234")],
                              [item("jira:RHOAIENG-1234"),
                               item("jira:RHOAIENG-1250")])
        change = self.only(block, "jira:RHOAIENG-1250")
        self.assertEqual(change["kind"], "added")
        self.assertIn("newly visible", change["detail"])

    def test_an_item_gone_from_a_complete_run_is_removed(self):
        block = self.two_runs([item("jira:RHOAIENG-1234"),
                               item("jira:RHOAIENG-1250")],
                              [item("jira:RHOAIENG-1234")])
        change = self.only(block, "jira:RHOAIENG-1250")
        self.assertEqual(change["kind"], "removed")

    def test_scope_leaving_is_never_reported_as_completion(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234"),
             item("jira:RHOAIENG-1250", statusCategory="in_progress")],
            [item("jira:RHOAIENG-1234")])
        change = self.only(block, "jira:RHOAIENG-1250")

        self.assertEqual(change["kind"], "removed")
        # The last state observed, labelled as such, and no completion.
        self.assertEqual(change["from"], "open")
        self.assertIsNone(change["to"])
        self.assertIn("not work finishing", change["detail"])
        self.assertEqual(block["counts"]["status-changed"], 0)
        self.assertNotIn("completed", [change["to"] for change in block["changes"]])

    def test_a_partial_run_retires_nothing(self):
        block = self.two_runs([item("jira:RHOAIENG-1234"),
                               item("jira:RHOAIENG-1250")],
                              [item("jira:RHOAIENG-1234")],
                              completeness="partial")
        self.assertEqual(block["counts"]["removed"], 0)
        self.assertEqual([entry["itemId"] for entry in block["notAssessed"]],
                         ["jira:RHOAIENG-1250"])
        self.assertTrue(any("no scope was retired" in caveat
                            for caveat in block["caveats"]))

    def test_an_item_that_went_unreadable_is_access_lost_not_removed(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", statusCategory="in_progress")],
            [item("jira:RHOAIENG-1234", access="forbidden")])
        change = self.only(block)
        self.assertEqual(change["kind"], "access-lost")
        self.assertEqual(block["counts"]["removed"], 0)
        # And no status change: the category only moved because we went blind.
        self.assertEqual(block["counts"]["status-changed"], 0)

    def test_an_item_that_became_readable_again_is_access_restored(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", access="forbidden")],
            [item("jira:RHOAIENG-1234", statusCategory="in_progress")])
        self.assertEqual(self.only(block)["kind"], "access-restored")

    def test_an_item_unreadable_in_both_runs_produces_no_change(self):
        block = self.two_runs([item("jira:RHOAIENG-1234", access="forbidden")],
                              [item("jira:RHOAIENG-1234", access="forbidden")])
        self.assertEqual(block["changes"], [])

    def test_a_status_move_is_typed_and_carries_both_ends(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", statusCategory="todo",
                  statusName="To Do")],
            [item("jira:RHOAIENG-1234", statusCategory="in_progress",
                  statusName="In Progress")])
        change = self.only(block)
        self.assertEqual(change["kind"], "status-changed")
        self.assertEqual((change["from"], change["to"]),
                         ("To Do", "In Progress"))

    def test_an_item_that_came_back_is_reopened_not_another_status_change(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", statusCategory="done",
                  statusName="Done", statusReason="Done")],
            [item("jira:RHOAIENG-1234", statusCategory="in_progress",
                  statusName="In Progress")])
        change = self.only(block)
        self.assertEqual(change["kind"], "reopened")
        self.assertEqual((change["from"], change["to"]), ("completed", "open"))
        self.assertEqual(block["counts"]["status-changed"], 0)

    def test_a_reassignment_and_a_reprioritization_are_separate_changes(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", assignee="alice", priority="Normal")],
            [item("jira:RHOAIENG-1234", assignee="bruno", priority="Blocker")])
        self.assertEqual(self.kinds(block), ["reassigned", "reprioritized"])

    def test_a_fix_version_move_is_a_release_target_change(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", fixVersions=["Example 3.7"])],
            [item("jira:RHOAIENG-1234", fixVersions=["Example 3.8"])])
        change = self.only(block)
        self.assertEqual(change["kind"], "fix-version-changed")
        self.assertEqual((change["from"], change["to"]),
                         ("Example 3.7", "Example 3.8"))

    def test_moving_under_a_different_parent_is_reported(self):
        before = [item("jira:RHOAIENG-1234", kind="epic"),
                  item("jira:RHOAIENG-1240", kind="epic"),
                  item("jira:RHOAIENG-1241")]
        block = self.two_runs(
            before, before,
            before_edges=[("jira:RHOAIENG-1234", "jira:RHOAIENG-1241",
                           "parent")],
            after_edges=[("jira:RHOAIENG-1240", "jira:RHOAIENG-1241",
                          "parent")])
        change = self.only(block, "jira:RHOAIENG-1241")
        self.assertEqual(change["kind"], "parent-changed")
        self.assertEqual((change["from"], change["to"]),
                         ("jira:RHOAIENG-1234", "jira:RHOAIENG-1240"))

    def test_a_retitled_item_is_content_changed(self):
        block = self.two_runs([item("jira:RHOAIENG-1234", title="Before")],
                              [item("jira:RHOAIENG-1234", title="After")])
        change = self.only(block)
        self.assertEqual(change["kind"], "content-changed")
        self.assertEqual((change["from"], change["to"]), ("Before", "After"))

    def test_an_unnamed_field_change_is_content_changed_and_says_which(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", contentHash="sha256:a")],
            [item("jira:RHOAIENG-1234", contentHash="sha256:b")])
        change = self.only(block)
        self.assertEqual(change["kind"], "content-changed")
        self.assertIn("issue type", change["detail"])
        # No pair of values to show, and it does not invent one.
        self.assertEqual((change["from"], change["to"]), (None, None))

    def test_a_content_change_a_typed_change_explains_is_not_reported_twice(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", statusCategory="todo",
                  contentHash="sha256:a")],
            [item("jira:RHOAIENG-1234", statusCategory="in_progress",
                  contentHash="sha256:b")])
        self.assertEqual(self.kinds(block), ["status-changed"])

    def test_a_new_child_is_not_a_content_change_on_its_parent(self):
        # The evidence hash covers an item's relationships, so a parent that
        # gained a child has a new one. The content hash does not, and this
        # comparison reads the content hash. The failure the two columns
        # exist to prevent is a content-changed row on every parent in the
        # release every time anyone creates an issue.
        parent = item("jira:RHOAIENG-1234", kind="epic")
        block = self.two_runs(
            [dict(parent, overrides=dict(parent["overrides"],
                                         evidenceHash="sha256:a"))],
            [dict(parent, overrides=dict(parent["overrides"],
                                         evidenceHash="sha256:b")),
             item("jira:RHOAIENG-1241")],
            after_edges=[("jira:RHOAIENG-1234", "jira:RHOAIENG-1241",
                          "parent")])
        self.assertEqual(self.kinds(block), ["added"])

    def test_an_unchanged_item_produces_nothing(self):
        block = self.two_runs([item("jira:RHOAIENG-1234")],
                              [item("jira:RHOAIENG-1234")])
        self.assertEqual(block["changes"], [])
        self.assertEqual(block["total"], 0)

    def test_every_kind_emitted_is_in_the_vocabulary(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", statusCategory="done",
                  statusName="Done", statusReason="Done"),
             item("jira:RHOAIENG-1240", assignee="alice"),
             item("jira:RHOAIENG-1250")],
            [item("jira:RHOAIENG-1234", statusCategory="todo"),
             item("jira:RHOAIENG-1240", assignee="bruno"),
             item("jira:RHOAIENG-1260")])
        for change in block["changes"]:
            self.assertIn(change["kind"], model.CHANGE_KINDS)
        self.assertEqual(sum(block["counts"].values()), block["total"])


# --- materiality ----------------------------------------------------------


class MaterialityTest(CompareTest):
    def two_runs(self, before, after, config=None):
        record(self.store, "run-1", before, started="2026-12-18T09:00:00Z")
        run = record(self.store, "run-2", after, started="2026-12-19T09:00:00Z")
        return self.changes(run, "previous", config=config)

    def test_a_retitle_is_counted_and_not_material_by_default(self):
        block = self.two_runs([item("jira:RHOAIENG-1234", title="Before")],
                              [item("jira:RHOAIENG-1234", title="After")])
        self.assertEqual(block["total"], 1)
        self.assertEqual(block["material"], 0)
        self.assertEqual(block["immaterial"], 1)
        self.assertFalse(block["changes"][0]["material"])

    def test_a_status_move_is_material_by_default(self):
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", statusCategory="todo")],
            [item("jira:RHOAIENG-1234", statusCategory="in_progress")])
        self.assertEqual(block["material"], 1)

    def test_the_configured_threshold_decides_rather_than_the_default(self):
        config = cfg(changeDetection={
            "materiality": {"kinds": ["content-changed"]}})
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", title="Before", statusCategory="todo")],
            [item("jira:RHOAIENG-1234", title="After",
                  statusCategory="in_progress")],
            config=config)
        material = {change["kind"]: change["material"]
                    for change in block["changes"]}
        self.assertEqual(material, {"status-changed": False,
                                    "content-changed": True})
        # Both are still counted. Immaterial is not hidden.
        self.assertEqual(block["total"], 2)

    def test_a_commitment_filter_excludes_without_discarding(self):
        config = cfg(changeDetection={
            "materiality": {"commitments": ["stretch"]}})
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", statusCategory="todo")],
            [item("jira:RHOAIENG-1234", statusCategory="in_progress")],
            config=config)
        self.assertEqual(block["total"], 1)
        self.assertEqual(block["material"], 0)

    def test_an_empty_kind_list_means_nothing_is_material(self):
        config = cfg(changeDetection={"materiality": {"kinds": []}})
        block = self.two_runs(
            [item("jira:RHOAIENG-1234", statusCategory="todo")],
            [item("jira:RHOAIENG-1234", statusCategory="in_progress")],
            config=config)
        self.assertEqual((block["total"], block["material"]), (1, 0))


# --- what the comparison admits about itself ------------------------------


class CaveatTest(CompareTest):
    def test_a_partial_baseline_is_carried_into_the_comparison(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z", completeness="partial")
        run = record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z")
        block = self.changes(run, "previous")
        self.assertEqual(block["baseline"]["run"]["completeness"], "partial")
        self.assertTrue(any("The baseline run run-1 was partial" in caveat
                            for caveat in block["caveats"]))

    def test_a_configuration_change_between_the_runs_is_declared(self):
        record(self.store, "run-1", [item("jira:RHOAIENG-1234")],
               started="2026-12-18T09:00:00Z", config_version="sha256:one")
        run = record(self.store, "run-2", [item("jira:RHOAIENG-1234")],
                     started="2026-12-19T09:00:00Z", config_version="sha256:two")
        block = self.changes(run, "previous")
        self.assertTrue(any("configuration changed" in caveat
                            for caveat in block["caveats"]))


# --- configuration --------------------------------------------------------


class ConfigTest(unittest.TestCase):
    def test_an_unusable_baseline_is_refused_at_load(self):
        from edi.errors import ConfigError

        with self.assertRaises(ConfigError) as caught:
            cfg(changeDetection={"baseline": "whenever"})
        self.assertIn("changeDetection.baseline", str(caught.exception))

    def test_an_unknown_change_kind_is_refused_at_load(self):
        from edi.errors import ConfigError

        with self.assertRaises(ConfigError) as caught:
            cfg(changeDetection={"materiality": {"kinds": ["vibes"]}})
        self.assertIn("kinds[0]", str(caught.exception))

    def test_an_unknown_materiality_dimension_is_refused(self):
        from edi.errors import ConfigError

        with self.assertRaises(ConfigError) as caught:
            cfg(changeDetection={"materiality": {"teams": ["platform"]}})
        self.assertIn("materiality.teams", str(caught.exception))

    def test_every_named_baseline_validates(self):
        for name in model.BASELINE_NAMES + ("14-days", "2026-12-01",
                                            "run-20261219T090000Z-ab12"):
            self.assertIsNotNone(model.baseline_kind(name), name)
            cfg(changeDetection={"baseline": name})

    def test_an_unset_block_defaults_to_the_previous_run(self):
        detection = cfg().change_detection
        self.assertEqual(detection["baseline"], "previous")
        self.assertEqual(detection["materiality"],
                         {"kinds": None, "roles": None, "commitments": None})


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
