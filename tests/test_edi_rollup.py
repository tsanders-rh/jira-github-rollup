#!/usr/bin/env python3
"""Tests for the hierarchical rollup.

The one that matters most is the property test: over a few hundred generated
hierarchies, every bucket sums to its total at every level. One worked example
proves the example; this proves the arithmetic.

The rest protect distinctions a rollup is prone to losing — closing an item as
not planned is not completing it, an item under two parents is one item, and
an item matching no work-type rule is `unclassified` rather than quietly
bucketed with the features.

Every fixture is synthetic.
"""

from __future__ import annotations

import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from edi import config as config_mod  # noqa: E402
from edi.report import rollup as rollup_mod  # noqa: E402
from test_edi_sources import minimal_document  # noqa: E402


def cfg(**overrides):
    return config_mod.validate(minimal_document(**overrides))


def row(item_id, status_category="todo", access="ok", status_reason=None,
        status_name=None, issue_type=None, labels=None, repo=None,
        system=None, kind="story", estimate=None):
    """One row shaped the way `Store.states` returns them."""
    system = system or ("jira" if item_id.startswith("jira:") else "github")
    key = item_id.split(":", 1)[1]
    if system == "github":
        repo, _, key = key.partition("#")
    import json as _json
    return {
        "item_id": item_id, "system": system, "item_key": key, "repo": repo,
        "kind": kind, "access": access, "title": f"Invented {key}",
        "url": None, "status_name": status_name or status_category,
        "status_category": status_category, "status_reason": status_reason,
        "issue_type": issue_type,
        "labels": _json.dumps(sorted(labels)) if labels else None,
        "tracking_model": "jira-native", "tracking_confidence": "high",
        "assignee": None, "priority": None, "estimate": estimate,
        "depth": 0, "evidence_hash": "sha256:0",
    }


def edge(source, target, kind="parent", state="present"):
    return {"source_id": source, "target_id": target, "kind": kind,
            "provenance": "jira-parent", "state": state, "explicit": 1}


def member(item_id, role="direct", commitment="committed"):
    return {"item_id": item_id, "role": role, "commitment": commitment}


def build(rows, edges=(), members=None, config=None):
    if members is None:
        members = [member(item["item_id"]) for item in rows]
    return rollup_mod.build(rows, members, list(edges), config or cfg())


# --- the property ---------------------------------------------------------


class ReconciliationTest(unittest.TestCase):
    """Buckets sum to the total, at every level, for any shape."""

    STATUSES = ("todo", "in_progress", "done", "not_planned", "unknown")
    REASONS = (None, "completed", "not_planned", "reopened", "Done")
    ACCESS = ("ok", "ok", "ok", "forbidden", "missing")

    def generate(self, rng, size):
        """A random forest over `size` items, with random statuses.

        Edges only ever point from an earlier item to a later one, so the
        generated graph is acyclic by construction — cycles are tested
        separately, deliberately, rather than left to chance.
        """
        ids = [f"jira:RHOAIENG-{1000 + index}" for index in range(size)]
        rows = [row(item_id,
                    status_category=rng.choice(self.STATUSES),
                    access=rng.choice(self.ACCESS),
                    status_reason=rng.choice(self.REASONS),
                    labels=rng.choice([None, ["ux"], ["defect"], ["ux", "defect"]]),
                    issue_type=rng.choice([None, "Bug", "Epic", "Story"]))
                for item_id in ids]
        edges = []
        for index, item_id in enumerate(ids):
            if index == 0:
                continue
            # Some items get no parent (several roots), some get two.
            for _ in range(rng.choice([0, 1, 1, 1, 2])):
                parent = ids[rng.randrange(index)]
                edges.append(edge(parent, item_id,
                                  kind=rng.choice(rollup_mod.CONTAINMENT_KINDS)))
        return rows, edges

    def test_every_generated_hierarchy_reconciles_at_every_level(self):
        config = cfg(workType={"labels": {"defect": "defect", "ux": "design"},
                               "issueTypes": {"Bug": "defect"}})
        rng = random.Random(20261219)
        for trial in range(200):
            rows, edges = self.generate(rng, rng.randrange(1, 25))
            built = build(rows, edges, config=config)
            problems = rollup_mod.reconciliation_problems(built)
            self.assertEqual(problems, [], f"trial {trial}: {problems}")

    def test_every_item_appears_exactly_once_in_the_tree(self):
        rng = random.Random(1234)
        for _ in range(100):
            rows, edges = self.generate(rng, rng.randrange(1, 20))
            built = build(rows, edges)
            seen = []
            stack = list(built["roots"])
            while stack:
                node = stack.pop()
                seen.append(node["itemId"])
                stack.extend(node["children"])
            self.assertEqual(sorted(seen), sorted(item["item_id"] for item in rows))
            self.assertEqual(len(seen), len(set(seen)))


# --- the hierarchy --------------------------------------------------------


class HierarchyTest(unittest.TestCase):
    def test_a_subtree_counts_itself_and_everything_under_it(self):
        rows = [row("jira:RHOAIENG-1234", "in_progress", kind="epic"),
                row("jira:RHOAIENG-1235", "done", status_reason="Done"),
                row("gh:example-org/gateway#412", "done",
                    status_reason="completed"),
                row("gh:example-org/gateway#418", "todo")]
        edges = [edge("jira:RHOAIENG-1234", "jira:RHOAIENG-1235"),
                 edge("jira:RHOAIENG-1234", "gh:example-org/gateway#412",
                      kind="upstream_mapping"),
                 edge("gh:example-org/gateway#412", "gh:example-org/gateway#418",
                      kind="sub_issue")]
        built = build(rows, edges)

        self.assertEqual([node["itemId"] for node in built["roots"]],
                         ["jira:RHOAIENG-1234"])
        epic = built["nodes"]["jira:RHOAIENG-1234"]
        self.assertEqual(epic["subtree"]["total"], 4)
        self.assertEqual(epic["subtree"]["byCompletion"]["completed"], 2)
        upstream = built["nodes"]["gh:example-org/gateway#412"]
        self.assertEqual(upstream["subtree"]["total"], 2)
        self.assertEqual(rollup_mod.reconciliation_problems(built), [])

    def test_an_item_under_two_parents_is_counted_once_and_says_so(self):
        rows = [row("jira:RHOAIENG-1234", kind="epic"),
                row("jira:RHOAIENG-1240", kind="epic"),
                row("jira:RHOAIENG-1241")]
        edges = [edge("jira:RHOAIENG-1234", "jira:RHOAIENG-1241"),
                 edge("jira:RHOAIENG-1240", "jira:RHOAIENG-1241",
                      kind="task_list")]
        built = build(rows, edges)

        self.assertEqual(built["release"]["total"], 3)
        self.assertEqual(
            built["nodes"]["jira:RHOAIENG-1234"]["subtree"]["total"], 2)
        self.assertEqual(
            built["nodes"]["jira:RHOAIENG-1240"]["subtree"]["total"], 1)
        # The second edge is not discarded; it is reported.
        self.assertEqual(built["multiParent"],
                         [{"item": "jira:RHOAIENG-1241",
                           "alsoUnder": ["jira:RHOAIENG-1240"]}])
        self.assertEqual(rollup_mod.reconciliation_problems(built), [])

    def test_a_stronger_edge_kind_wins_the_primary_parent(self):
        rows = [row("jira:RHOAIENG-1234", kind="epic"),
                row("jira:RHOAIENG-1240", kind="epic"),
                row("jira:RHOAIENG-1241")]
        # The upstream mapping sorts first by item id and loses anyway: a Jira
        # parent says what contains the item, an upstream mapping says where
        # its implementation lives.
        edges = [edge("jira:RHOAIENG-1234", "jira:RHOAIENG-1241",
                      kind="upstream_mapping"),
                 edge("jira:RHOAIENG-1240", "jira:RHOAIENG-1241",
                      kind="parent")]
        built = build(rows, edges)
        self.assertEqual(
            built["nodes"]["jira:RHOAIENG-1240"]["subtree"]["total"], 2)

    def test_a_containment_cycle_is_broken_deterministically_and_recorded(self):
        rows = [row("jira:RHOAIENG-1234"), row("jira:RHOAIENG-1235")]
        edges = [edge("jira:RHOAIENG-1234", "jira:RHOAIENG-1235"),
                 edge("jira:RHOAIENG-1235", "jira:RHOAIENG-1234")]
        built = build(rows, edges)

        self.assertEqual(built["release"]["total"], 2)
        self.assertEqual(len(built["cyclesBroken"]), 1)
        self.assertEqual(built["cyclesBroken"][0]["item"], "jira:RHOAIENG-1235")
        self.assertEqual(rollup_mod.reconciliation_problems(built), [])

    def test_an_edge_that_was_not_observed_this_run_does_not_nest(self):
        rows = [row("jira:RHOAIENG-1234"), row("jira:RHOAIENG-1235")]
        edges = [edge("jira:RHOAIENG-1234", "jira:RHOAIENG-1235",
                      state="unobservable")]
        built = build(rows, edges)
        self.assertEqual(len(built["roots"]), 2)

    def test_an_edge_to_an_item_this_run_never_read_does_not_nest(self):
        rows = [row("jira:RHOAIENG-1234")]
        edges = [edge("jira:RHOAIENG-1234", "jira:RHOAIENG-9999")]
        built = build(rows, edges)
        self.assertEqual(built["release"]["total"], 1)
        self.assertEqual(rollup_mod.reconciliation_problems(built), [])


# --- completion -----------------------------------------------------------


class CompletionTest(unittest.TestCase):
    def state_of(self, **kwargs):
        return rollup_mod.completion_state(row("jira:RHOAIENG-1234", **kwargs))

    def test_closing_as_not_planned_is_not_completion(self):
        self.assertEqual(self.state_of(status_category="not_planned"),
                         "not-planned")

    def test_closed_with_no_reason_recorded_is_not_completion(self):
        self.assertEqual(self.state_of(status_category="done"),
                         "no-reason-recorded")

    def test_closed_with_a_recorded_reason_is_completion(self):
        self.assertEqual(
            self.state_of(status_category="done", status_reason="completed"),
            "completed")

    def test_a_reopened_item_is_distinguished_from_a_merely_open_one(self):
        self.assertEqual(self.state_of(status_category="todo"), "open")
        self.assertEqual(
            self.state_of(status_category="todo", status_reason="reopened"),
            "reopened")
        self.assertEqual(
            self.state_of(status_category="in_progress",
                          status_name="Reopened"),
            "reopened")

    def test_an_unreadable_item_is_never_open_and_never_completed(self):
        self.assertEqual(self.state_of(access="forbidden",
                                       status_category="unknown"),
                         "unreadable")
        # Read, but its workflow did not map to a bucket. Still not a claim
        # about whether it is finished.
        self.assertEqual(self.state_of(status_category="unknown"), "unreadable")

    def test_the_six_states_are_disjoint_and_cover_every_item(self):
        rows = [row("jira:RHOAIENG-1230", "done", status_reason="Done"),
                row("jira:RHOAIENG-1231", "done"),
                row("jira:RHOAIENG-1232", "not_planned"),
                row("jira:RHOAIENG-1233", "todo"),
                row("jira:RHOAIENG-1234", "in_progress",
                    status_reason="reopened"),
                row("jira:RHOAIENG-1235", "unknown", access="forbidden")]
        built = build(rows)
        self.assertEqual(
            built["direct"]["byCompletion"],
            {"completed": 1, "no-reason-recorded": 1, "not-planned": 1,
             "open": 1, "reopened": 1, "unreadable": 1})
        self.assertEqual(sorted(built["direct"]["byCompletion"]),
                         sorted(rollup_mod.COMPLETION_STATES))

    def test_an_unreachable_subtree_becomes_unknown_and_still_reconciles(self):
        rows = [row("jira:RHOAIENG-1234", "in_progress", kind="epic"),
                row("jira:RHOAIENG-1235", "unknown", access="forbidden"),
                row("jira:RHOAIENG-1236", "unknown", access="forbidden")]
        edges = [edge("jira:RHOAIENG-1234", "jira:RHOAIENG-1235"),
                 edge("jira:RHOAIENG-1235", "jira:RHOAIENG-1236")]
        built = build(rows, edges)
        subtree = built["nodes"]["jira:RHOAIENG-1234"]["subtree"]
        self.assertEqual(subtree["byStatus"]["unknown"], 2)
        self.assertEqual(subtree["byStatus"]["todo"], 0)
        self.assertEqual(subtree["unreadable"], 2)
        self.assertEqual(rollup_mod.reconciliation_problems(built), [])


# --- ratios ---------------------------------------------------------------


class RatioTest(unittest.TestCase):
    def test_the_three_states_come_from_the_skill_unchanged(self):
        from edi._jgr import metrics as jgr_metrics

        observed = rollup_mod.count_ratio(1, 2)
        skill = jgr_metrics.ratio(1, 2)
        for field in ("state", "numerator", "denominator", "pct", "pctDisplay"):
            self.assertEqual(observed[field], skill[field])
        self.assertEqual(
            (rollup_mod.UNKNOWN, rollup_mod.OBSERVED, rollup_mod.NOT_APPLICABLE),
            (jgr_metrics.UNKNOWN, jgr_metrics.OBSERVED,
             jgr_metrics.NOT_APPLICABLE))

    def test_every_ratio_declares_its_methodology(self):
        self.assertEqual(rollup_mod.count_ratio(1, 2)["methodology"],
                         "count-based")

    def test_nothing_to_count_is_not_applicable_with_a_reason(self):
        value = rollup_mod.count_ratio(0, 0, reason="no items in the release")
        self.assertEqual(value["state"], rollup_mod.NOT_APPLICABLE)
        self.assertEqual(value["reason"], "no items in the release")
        self.assertIsNone(value["pct"])

    def test_nothing_readable_is_unknown_with_a_reason(self):
        value = rollup_mod.count_ratio(0, 0, observed=False,
                                       reason="nothing could be read")
        self.assertEqual(value["state"], rollup_mod.UNKNOWN)
        self.assertIsNone(value["numerator"])
        self.assertEqual(value["reason"], "nothing could be read")

    def test_a_subtree_of_unreadable_items_is_unknown_not_zero_percent(self):
        rows = [row("jira:RHOAIENG-1234", "unknown", access="forbidden")]
        ratio = build(rows)["direct"]["completedOfReadable"]
        self.assertEqual(ratio["state"], rollup_mod.UNKNOWN)
        self.assertIsNone(ratio["pct"])

    def test_estimate_based_progress_is_unavailable_and_never_zero(self):
        rows = [row("jira:RHOAIENG-1234", "done", status_reason="Done",
                    estimate=8.0),
                row("jira:RHOAIENG-1235", "todo")]
        estimate = build(rows)["direct"]["byEstimate"]
        self.assertEqual(estimate["state"], "unavailable")
        self.assertEqual(estimate["methodology"], "estimate-based")
        self.assertNotIn("pct", estimate)
        self.assertIn("partial credit", estimate["reason"])


# --- work type ------------------------------------------------------------


class WorkTypeTest(unittest.TestCase):
    CONFIG = {"labels": {"kind/bug": "defect", "kind/docs": "documentation"},
              "issueTypes": {"Bug": "defect", "Epic": "feature"},
              "repositories": {"example-org/docs": "documentation"}}

    def classify(self, **kwargs):
        return rollup_mod.work_type(row("jira:RHOAIENG-1234", **kwargs),
                                    cfg(workType=self.CONFIG).work_types)

    def test_an_item_matching_no_rule_is_unclassified(self):
        self.assertEqual(self.classify(), "unclassified")
        self.assertEqual(self.classify(issue_type="Spike"), "unclassified")

    def test_a_label_beats_an_issue_type(self):
        self.assertEqual(self.classify(labels=["kind/docs"], issue_type="Bug"),
                         "documentation")

    def test_an_issue_type_beats_a_repository(self):
        self.assertEqual(
            rollup_mod.work_type(
                row("gh:example-org/docs#5", issue_type="Bug"),
                cfg(workType=self.CONFIG).work_types),
            "defect")

    def test_a_repository_rule_classifies_what_carries_no_label_or_type(self):
        self.assertEqual(
            rollup_mod.work_type(row("gh:example-org/docs#5"),
                                 cfg(workType=self.CONFIG).work_types),
            "documentation")

    def test_two_matching_labels_resolve_in_the_configured_order(self):
        # Not alphabetical, and not whichever the item happens to list first:
        # the order the release author wrote, so it is their decision.
        first = cfg(workType={"labels": {"kind/bug": "defect",
                                         "kind/docs": "documentation"}})
        second = cfg(workType={"labels": {"kind/docs": "documentation",
                                          "kind/bug": "defect"}})
        item = row("jira:RHOAIENG-1234", labels=["kind/bug", "kind/docs"])
        self.assertEqual(rollup_mod.work_type(item, first.work_types), "defect")
        self.assertEqual(rollup_mod.work_type(item, second.work_types),
                         "documentation")

    def test_unclassified_items_are_a_visible_bucket(self):
        rows = [row("jira:RHOAIENG-1234", labels=["kind/bug"]),
                row("jira:RHOAIENG-1235")]
        built = build(rows, config=cfg(workType=self.CONFIG))
        self.assertEqual(built["direct"]["byWorkType"]["defect"], 1)
        self.assertEqual(built["direct"]["byWorkType"]["unclassified"], 1)

    def test_an_unconfigured_release_classifies_nothing_rather_than_guessing(self):
        rows = [row("jira:RHOAIENG-1234", issue_type="Bug",
                    labels=["kind/bug"])]
        built = build(rows)
        self.assertEqual(built["direct"]["byWorkType"], {"unclassified": 1})

    def test_a_rule_may_not_assign_the_unclassified_bucket(self):
        from edi.errors import ConfigError

        with self.assertRaises(ConfigError) as caught:
            cfg(workType={"labels": {"kind/bug": "unclassified"}})
        self.assertIn("unclassified", str(caught.exception))

    def test_an_unrecognized_dimension_is_refused_rather_than_ignored(self):
        from edi.errors import ConfigError

        with self.assertRaises(ConfigError) as caught:
            cfg(workType={"components": {"api": "feature"}})
        self.assertIn("workType.components", str(caught.exception))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
