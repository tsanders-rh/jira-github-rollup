"""The rule engine: what it refuses to load, and what it refuses to leave out.

Five properties these tests exist to hold down, all of them things that fail
silently rather than loudly:

- **A rule that cannot fire is rejected at load.** An unknown predicate is an
  error, not a check nobody notices never ran.
- **A rule with no owner or no action is rejected at load.** Both were in the
  acceptance criteria for a reason: a finding with neither is a complaint.
- **A rule that could not run says so.** `unobservable` and
  `insufficient-history` are outputs with reasons, never suppression, and both
  reach every prose rendering.
- **Prohibited subjects are refused.** Capacity, utilization, velocity,
  individual productivity, commit counts and lines of code, scanned across the
  whole rule document rather than just the predicate.
- **Every finding names the rule and the version that produced it.**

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

from edi import config as config_mod, model, rules  # noqa: E402
from edi.errors import ConfigError  # noqa: E402
from edi.report import assemble as assemble_mod  # noqa: E402
from edi.report import findings as findings_mod  # noqa: E402
from edi.report import render as render_mod  # noqa: E402
from edi.rules import catalog, engine, predicates  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_sources import minimal_document  # noqa: E402
from test_edi_store import collection, membership, node, state  # noqa: E402


def cfg(**overrides):
    overrides.setdefault("ownership", {"releaseOwner": "director@example.com"})
    return config_mod.validate(minimal_document(**overrides))


def rule(**overrides):
    """A rule document that validates, so a test can break one field."""
    document = {
        "id": "an-invented-rule",
        "category": "planning-gap",
        "severity": "medium",
        "confidenceBasis": "direct-observation",
        "owner": "releaseOwner",
        "action": "Do the thing the finding describes.",
        "predicate": {"name": "work-item-unassigned"},
    }
    document.update(overrides)
    return document


def built(*documents):
    return catalog.validate(list(documents), predicates.names())


def paths_of(exc):
    return [problem.path for problem in exc.problems]


def messages_of(exc):
    return " ".join(f"{problem.path} {problem.message} {problem.hint or ''}"
                    for problem in exc.problems)


# --- the schema -----------------------------------------------------------


class RuleSchemaTest(unittest.TestCase):
    def test_a_rule_with_no_owner_is_rejected_at_load(self):
        with self.assertRaises(ConfigError) as caught:
            built(rule(owner=None))
        self.assertIn("rules[0].owner", paths_of(caught.exception))
        self.assertIn("nobody owns", messages_of(caught.exception))

    def test_a_rule_with_no_action_is_rejected_at_load(self):
        with self.assertRaises(ConfigError) as caught:
            built(rule(action="   "))
        self.assertIn("rules[0].action", paths_of(caught.exception))

    def test_an_unknown_predicate_is_an_error_and_not_a_rule_that_never_fires(self):
        with self.assertRaises(ConfigError) as caught:
            built(rule(predicate={"name": "epics-that-feel-wrong"}))
        self.assertIn("rules[0].predicate.name", paths_of(caught.exception))
        # And it says what a new kind of question actually costs.
        self.assertIn("code change", messages_of(caught.exception))

    def test_every_problem_in_a_rule_is_reported_at_once(self):
        with self.assertRaises(ConfigError) as caught:
            built(rule(severity="urgent", category="vibes",
                       confidenceBasis="a hunch"))
        self.assertEqual(
            sorted(paths_of(caught.exception)),
            ["rules[0].category", "rules[0].confidenceBasis",
             "rules[0].severity"])

    def test_confidence_is_derived_from_the_basis_and_never_declared(self):
        ruleset = built(rule(confidenceBasis="observed-absence"),
                        rule(id="another", confidenceBasis="partial-observation"))
        self.assertEqual(ruleset.by_id("an-invented-rule").confidence, "medium")
        self.assertEqual(ruleset.by_id("another").confidence, "low")
        # Declaring one directly is not a field the rule document has.
        self.assertNotIn("confidence", catalog.REQUIRED)

    def test_two_rules_cannot_share_an_id(self):
        with self.assertRaises(ConfigError) as caught:
            built(rule(), rule())
        self.assertIn("rules[1].id", paths_of(caught.exception))

    def test_a_rule_version_moves_when_its_definition_does(self):
        one = built(rule()).by_id("an-invented-rule")
        other = built(rule(severity="low")).by_id("an-invented-rule")
        self.assertNotEqual(one.version, other.version)

    def test_retuning_one_rule_does_not_reversion_the_others(self):
        before = built(rule(), rule(id="other"))
        after = built(rule(severity="low"), rule(id="other"))
        self.assertEqual(before.by_id("other").version,
                         after.by_id("other").version)
        self.assertNotEqual(before.version, after.version)

    def test_switching_a_rule_off_changes_the_rule_set_version(self):
        on = built(rule())
        off = built(rule(enabled=False))
        self.assertNotEqual(on.version, off.version)
        self.assertEqual(len(off), 1)
        self.assertEqual(off.enabled, [])


class ProhibitedSubjectTest(unittest.TestCase):
    def refused(self, **overrides):
        with self.assertRaises(ConfigError) as caught:
            built(rule(**overrides))
        return messages_of(caught.exception)

    def test_a_rule_deriving_capacity_is_refused(self):
        self.assertIn("'capacity'", self.refused(
            description="Flags a team over its capacity for the sprint."))

    def test_a_rule_counting_commits_is_refused(self):
        self.assertIn("'commit count'", self.refused(
            action="Compare the commit count against the previous week."))

    def test_a_rule_measuring_an_individual_is_refused(self):
        self.assertIn("'productivity'", self.refused(
            id="assignee-productivity",
            action="Review the assignee's productivity with their manager."))

    def test_a_rule_forecasting_is_refused(self):
        self.assertIn("'forecast'", self.refused(
            action="Forecast the completion date from the last four weeks."))

    def test_the_term_is_quoted_back_with_why_it_is_refused(self):
        message = self.refused(description="Tracks velocity across the release.")
        self.assertIn("'velocity'", message)
        self.assertIn("forecast in disguise", message)

    def test_the_whole_document_is_scanned_and_not_only_the_predicate(self):
        for field in ("description", "action"):
            with self.subTest(field=field):
                self.assertIn("'lines of code'",
                              self.refused(**{field: "Count lines of code."}))

    def test_a_rule_naming_a_forecast_in_its_parameters_is_refused(self):
        with self.assertRaises(ConfigError) as caught:
            built(rule(predicate={"name": "work-item-unassigned",
                                  "params": {"note": "projected date"}}))
        self.assertIn("'projected date'", messages_of(caught.exception))

    def test_an_ordinary_word_containing_a_banned_one_is_not_refused(self):
        # These would all match a naive substring scan. The guard is a
        # whole-word one, because a guard that cries wolf gets switched off.
        built(rule(description="Capacitors, velocityless and forecasts."))


# --- the shipped set ------------------------------------------------------


class DefaultRuleSetTest(unittest.TestCase):
    def setUp(self):
        self.ruleset = rules.build()

    def test_the_shipped_rules_validate(self):
        self.assertTrue(len(self.ruleset))
        for entry in self.ruleset:
            self.assertIn(entry.category, model.FINDING_CATEGORIES)
            self.assertTrue(entry.action)
            self.assertTrue(entry.owner)

    def test_the_shipped_rules_name_nobody(self):
        """A rule file in a public repository must not carry a person."""
        for entry in self.ruleset:
            self.assertEqual(entry.owner, engine.RELEASE_OWNER, entry.id)

    def test_every_predicate_this_build_implements_is_reachable(self):
        """A predicate no rule names is code nobody can run."""
        named = {entry.predicate for entry in self.ruleset}
        self.assertEqual(named, set(predicates.names()))

    def test_the_shipped_rules_cover_the_minimum_set(self):
        named = {entry.predicate for entry in self.ruleset}
        for predicate in ("upstream-milestone-after-release",
                          "committed-without-observable-execution",
                          "work-item-unassigned",
                          "item-without-estimate",
                          "contradictory-status",
                          "stale-open-item",
                          "scope-changed-since-baseline"):
            self.assertIn(predicate, named)

    def test_the_three_sections_are_all_populated_by_the_shipped_set(self):
        categories = {entry.category for entry in self.ruleset}
        self.assertTrue(categories & set(render_mod.RISK_CATEGORIES))
        self.assertIn("planning-gap", categories)
        self.assertIn("data-quality", categories)

    def test_no_shipped_rule_names_a_prohibited_subject(self):
        for document in rules.defaults():
            self.assertEqual(
                catalog.prohibited_problems(document, document["id"]), [],
                document["id"])


# --- laying a release's own rules over them -------------------------------


class MergeTest(unittest.TestCase):
    def build(self, *overrides):
        return rules.build(list(overrides))

    def test_one_parameter_can_be_retuned_without_restating_the_rule(self):
        ruleset = self.build({"id": "stale-open-item",
                              "predicate": {"params": {"days": 30}}})
        tuned = ruleset.by_id("stale-open-item")
        self.assertEqual(tuned.params["days"], 30)
        # The parameters it did not mention survive.
        self.assertEqual(tuned.params["minimumCollections"], 2)
        self.assertEqual(tuned.predicate, "stale-open-item")

    def test_a_disabled_rule_stays_in_the_set_and_is_reported(self):
        ruleset = self.build({"id": "collection-gaps", "enabled": False})
        self.assertIsNotNone(ruleset.by_id("collection-gaps"))
        self.assertNotIn("collection-gaps",
                         [entry.id for entry in ruleset.enabled])

    def test_a_new_rule_must_be_complete(self):
        with self.assertRaises(ConfigError) as caught:
            self.build({"id": "something-new", "severity": "high"})
        self.assertIn("rules[0].owner", paths_of(caught.exception))

    def test_a_problem_in_a_release_s_rule_is_reported_against_its_own_path(self):
        with self.assertRaises(ConfigError) as caught:
            self.build({"id": "contradictory-status", "severity": "urgent"})
        self.assertEqual(paths_of(caught.exception), ["rules[0].severity"])

    def test_an_entry_with_no_id_cannot_be_matched_to_anything(self):
        with self.assertRaises(ConfigError) as caught:
            self.build({"severity": "high"})
        self.assertIn("rules[0].id", paths_of(caught.exception))

    def test_overriding_a_rule_into_a_prohibited_subject_is_refused(self):
        with self.assertRaises(ConfigError):
            self.build({"id": "stale-open-item",
                        "action": "Check the assignee's velocity."})

    def test_a_release_s_rules_are_validated_when_the_config_is(self):
        with self.assertRaises(ConfigError) as caught:
            config_mod.validate(minimal_document(
                rules=[{"id": "stale-open-item", "category": "vibes"}]))
        self.assertIn("rules[0].category", paths_of(caught.exception))

    def test_config_problems_and_rule_problems_are_reported_together(self):
        with self.assertRaises(ConfigError) as caught:
            config_mod.validate(minimal_document(
                milestones=[{"name": "ga", "target": "soon"}],
                rules=[{"id": "stale-open-item", "severity": "urgent"}]))
        self.assertEqual(sorted(paths_of(caught.exception)),
                         ["milestones[0].target", "rules[0].severity"])


# --- evaluation -----------------------------------------------------------


def row(item_id, **overrides):
    """One stored state, in the shape `Store.states` hands back."""
    key = item_id.split(":", 1)[1]
    base = {"item_id": item_id, "system": "jira", "item_key": key,
            "repo": None, "kind": "story", "access": "ok",
            "title": "An invented issue", "url": None,
            "status_name": "To Do", "status_category": "todo",
            "tracking_model": "jira-native", "tracking_confidence": "high",
            "assignee": None, "priority": None, "estimate": None,
            "milestone_due": None, "content_hash": "sha256:content-0",
            "evidence_hash": "sha256:0"}
    base.update(overrides)
    return base


def member(item_id, role="direct", commitment="committed"):
    """One release membership, in the shape `Store.memberships` hands back."""
    return {"item_id": item_id, "role": role, "commitment": commitment,
            "provenance": "seed-query", "seed_id": "release-scope"}


def no_changes(state=model.NO_BASELINE):
    return {"baseline": {"requested": "previous", "state": state,
                         "reason": "an invented reason", "run": None},
            "changes": [], "counts": {}, "total": 0, "notAssessed": []}


def context(states=(), memberships=None, relationships=(), gaps=(),
            changes=None, history=(), config=None,
            started="2026-12-19T09:00:00Z"):
    rows = list(states)
    return engine.Context(
        config or cfg(),
        {"run_id": "run-1", "release_id": "example-3.7",
         "started_at": started, "completeness": "complete",
         "config_version": "sha256:config"},
        rows,
        memberships if memberships is not None
        else [member(entry["item_id"]) for entry in rows],
        relationships, gaps, changes or no_changes(), history=history)


class RuleRunner:
    """Shared machinery. Not a `TestCase`, so nothing inherits scenarios."""

    def run_rules(self, ctx, *overrides):
        return engine.evaluate(rules.build(list(overrides)), ctx)

    def status(self, statuses, rule_id):
        for entry in statuses:
            if entry["id"] == rule_id:
                return entry
        raise AssertionError(f"{rule_id} is not in the rule statuses")

    def fired(self, ctx, rule_id, *overrides):
        found, _ = self.run_rules(ctx, *overrides)
        return [finding for finding in found if finding.rule_id == rule_id]


class EvaluationTest(RuleRunner, unittest.TestCase):
    def test_every_rule_is_reported_whether_or_not_it_fired(self):
        _, statuses = self.run_rules(context([row("jira:RHOAIENG-1000")]))
        self.assertEqual(len(statuses), len(rules.build()))
        for entry in statuses:
            self.assertIn(entry["status"],
                          predicates.STATUSES + (engine.DISABLED,))

    def test_every_finding_names_the_rule_and_version_that_produced_it(self):
        found, _ = self.run_rules(context([row("jira:RHOAIENG-1000")]))
        self.assertTrue(found)
        ruleset = rules.build()
        for finding in found:
            self.assertIsNotNone(finding.rule_id)
            self.assertEqual(finding.rule_version,
                             ruleset.by_id(finding.rule_id).version)

    def test_a_disabled_rule_produces_no_finding_and_is_still_listed(self):
        ctx = context([row("jira:RHOAIENG-1000")])
        found, statuses = self.run_rules(
            ctx, {"id": "committed-item-without-estimate", "enabled": False})
        entry = self.status(statuses, "committed-item-without-estimate")
        self.assertEqual(entry["status"], engine.DISABLED)
        self.assertIn("switched off", entry["reason"])
        self.assertEqual(
            [f for f in found if f.rule_id == "committed-item-without-estimate"],
            [])

    def test_a_rule_resolves_release_owner_against_the_configuration(self):
        found, _ = self.run_rules(context([row("jira:RHOAIENG-1000")]))
        self.assertTrue(found)
        for finding in found:
            self.assertEqual(finding.owner, "director@example.com")

    def test_an_item_owner_in_the_config_beats_the_rule_s_owner(self):
        config = cfg(ownership={
            "releaseOwner": "director@example.com",
            "items": {"jira:RHOAIENG-1000": "lead@example.com"}})
        ctx = context([row("jira:RHOAIENG-1000", kind="epic",
                           tracking_model="not-established")], config=config)
        found = self.fired(ctx, "committed-without-observable-execution")
        self.assertTrue(found)
        self.assertEqual(found[0].owner, "lead@example.com")

    def test_a_rule_may_raise_severity_for_one_variant_of_its_condition(self):
        ctx = context(
            [row("jira:RHOAIENG-1000", access="forbidden",
                 tracking_model="inaccessible"),
             row("jira:RHOAIENG-1001", access="not-configured",
                 tracking_model="inaccessible")])
        by_variant = {f.variant: f for f in self.fired(ctx, "unreadable-items")}
        self.assertEqual(by_variant["forbidden"].severity, "high")
        self.assertEqual(by_variant["not-configured"].severity, "low")

    def test_the_severity_map_is_configuration_and_can_be_retuned(self):
        ctx = context([row("jira:RHOAIENG-1000", access="forbidden",
                           tracking_model="inaccessible")])
        found = self.fired(
            ctx, "unreadable-items",
            {"id": "unreadable-items",
             "predicate": {"params": {"severityByVariant":
                                      {"forbidden": "critical"}}}})
        self.assertEqual(found[0].severity, "critical")

    def test_findings_come_back_most_severe_first(self):
        ctx = context([row("jira:RHOAIENG-1000", access="forbidden",
                           tracking_model="inaccessible"),
                       row("jira:RHOAIENG-1001")],
                      gaps=[{"reason": "depth-ceiling",
                             "subject": "jira:RHOAIENG-1001"}])
        found, _ = self.run_rules(ctx)
        self.assertGreater(len(found), 1)
        order = [findings_mod.SEVERITY_ORDER[f.severity] for f in found]
        self.assertEqual(order, sorted(order))


class UnrunRuleTest(RuleRunner, unittest.TestCase):
    """The two statuses that are outputs rather than silence."""

    def setUp(self):
        _, self.statuses = self.run_rules(context([row("jira:RHOAIENG-1000")]))

    def test_a_history_dependent_rule_says_how_many_collections_it_needs(self):
        entry = self.status(self.statuses, "stale-open-item")
        self.assertEqual(entry["status"], "insufficient-history")
        self.assertEqual(entry["needs"], 2)
        self.assertEqual(entry["have"], 0)
        self.assertIn("not suppressed", entry["reason"])

    def test_insufficient_history_produces_no_finding_either_way(self):
        self.assertEqual(
            self.fired(context([row("jira:RHOAIENG-1000")]), "stale-open-item"),
            [])

    def test_a_rule_needing_data_this_build_does_not_collect_is_unobservable(self):
        entry = self.status(self.statuses, "merged-upstream-work")
        self.assertEqual(entry["status"], "unobservable")
        self.assertIn("pull requests are not collected", entry["reason"])
        # And it is explicit that the alternative would have been a lie.
        self.assertIn("zero", entry["reason"])

    def test_a_milestone_with_no_agreed_date_is_unobservable_not_a_deadline(self):
        entry = self.status(self.statuses, "upstream-milestone-after-release")
        self.assertEqual(entry["status"], "unobservable")
        self.assertIn("code-freeze", entry["reason"])

    def test_scope_change_needs_a_baseline_before_it_says_anything(self):
        entry = self.status(self.statuses, "committed-scope-changed")
        self.assertEqual(entry["status"], "insufficient-history")

    def test_an_unavailable_baseline_is_unobservable_not_insufficient_history(self):
        ctx = context([row("jira:RHOAIENG-1000")],
                      changes=no_changes(model.BASELINE_UNAVAILABLE))
        _, statuses = self.run_rules(ctx)
        self.assertEqual(
            self.status(statuses, "committed-scope-changed")["status"],
            "unobservable")


class PredicateTest(RuleRunner, unittest.TestCase):
    def test_an_upstream_milestone_after_the_release_one_is_a_risk(self):
        config = cfg(milestones=[{"name": "code-freeze", "target": "2027-02-01"}])
        ctx = context([row("gh:example-org/alpha#7", system="github",
                           item_key="7", repo="example-org/alpha",
                           milestone_due="2027-03-01"),
                       row("gh:example-org/alpha#8", system="github",
                           item_key="8", repo="example-org/alpha",
                           milestone_due="2027-01-15")],
                      config=config)
        found = self.fired(ctx, "upstream-milestone-after-release")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].subject, "example-org/alpha#7")
        self.assertIn("2027-03-01", found[0].detail)
        # Neither date is this build's own.
        self.assertIn("recorded by someone else", found[0].detail)

    def test_an_epic_tracked_in_jira_is_not_a_traceability_gap(self):
        ctx = context([row("jira:RHOAIENG-1000", kind="epic",
                           tracking_model="jira-native")])
        self.assertEqual(
            self.fired(ctx, "committed-without-observable-execution"), [])

    def test_an_epic_with_no_link_and_nothing_moving_is_a_gap(self):
        ctx = context([row("jira:RHOAIENG-1000", kind="epic",
                           tracking_model="not-established")])
        found = self.fired(ctx, "committed-without-observable-execution")
        self.assertEqual(len(found), 1)
        self.assertIn("not a claim", found[0].detail)

    def test_an_unreadable_item_is_not_reported_as_an_ownership_failure(self):
        ctx = context([row("jira:RHOAIENG-1000", access="forbidden",
                           tracking_model="inaccessible")])
        self.assertEqual(self.fired(ctx, "committed-item-unassigned"), [])
        self.assertTrue(self.fired(ctx, "unreadable-items"))

    def test_a_rule_scoped_to_committed_work_says_so_in_its_own_title(self):
        ctx = context([row("jira:RHOAIENG-1000")])
        found = self.fired(ctx, "committed-item-unassigned")
        self.assertIn("committed item(s) have no owner", found[0].title)

    def test_an_item_outside_the_rule_s_commitment_filter_is_not_counted(self):
        ctx = context([row("jira:RHOAIENG-1000")],
                      memberships=[member("jira:RHOAIENG-1000",
                                          commitment="out-of-scope")])
        self.assertEqual(self.fired(ctx, "committed-item-unassigned"), [])

    def test_missing_estimates_never_imply_a_date(self):
        found = self.fired(context([row("jira:RHOAIENG-1000")]),
                           "committed-item-without-estimate")
        self.assertEqual(found[0].category, "planning-gap")
        self.assertEqual(found[0].severity, "low")
        self.assertIn("not evidence of schedule risk", found[0].detail)

    def test_a_parent_done_over_a_descoped_child_is_not_a_contradiction(self):
        for category, expected in (("not_planned", 0), ("in_progress", 1)):
            with self.subTest(category=category):
                ctx = context(
                    [row("jira:RHOAIENG-1000", kind="epic",
                         status_category="done"),
                     row("jira:RHOAIENG-1001", status_category=category)],
                    relationships=[{"source_id": "jira:RHOAIENG-1000",
                                    "target_id": "jira:RHOAIENG-1001",
                                    "kind": "parent", "state": "present",
                                    "provenance": "jira-parent"}])
                self.assertEqual(
                    len(self.fired(ctx, "contradictory-status")), expected)

    def test_one_parent_contradicted_by_two_children_is_two_findings(self):
        ctx = context(
            [row("jira:RHOAIENG-1000", kind="epic", status_category="done"),
             row("jira:RHOAIENG-1001", status_category="todo"),
             row("jira:RHOAIENG-1002", status_category="in_progress")],
            relationships=[{"source_id": "jira:RHOAIENG-1000",
                            "target_id": target, "kind": "parent",
                            "state": "present", "provenance": "jira-parent"}
                           for target in ("jira:RHOAIENG-1001",
                                          "jira:RHOAIENG-1002")])
        found = self.fired(ctx, "contradictory-status")
        self.assertEqual(len(found), 2)
        # Same rule, same subject: only the variant keeps them apart.
        self.assertEqual(len({finding.finding_id for finding in found}), 2)

    def test_a_relationship_this_run_could_not_see_proves_no_contradiction(self):
        ctx = context(
            [row("jira:RHOAIENG-1000", kind="epic", status_category="done"),
             row("jira:RHOAIENG-1001", status_category="todo")],
            relationships=[{"source_id": "jira:RHOAIENG-1000",
                            "target_id": "jira:RHOAIENG-1001",
                            "kind": "parent", "state": "unobservable",
                            "provenance": "jira-parent"}])
        self.assertEqual(self.fired(ctx, "contradictory-status"), [])

    def test_a_gap_finding_names_what_to_do_about_that_particular_reason(self):
        ctx = context([row("jira:RHOAIENG-1000")],
                      gaps=[{"reason": "depth-ceiling",
                             "subject": "jira:RHOAIENG-1000"}])
        found = self.fired(ctx, "collection-gaps")
        self.assertIn("maxDepth", found[0].detail)
        self.assertIn("unobserved, not empty", found[0].detail)

    def test_an_undetermined_tracking_model_is_unknown_and_not_unstarted(self):
        ctx = context([row("jira:RHOAIENG-1000", tracking_model="unknown")])
        found = self.fired(ctx, "undetermined-tracking-model")
        self.assertIn("not as unstarted", found[0].detail)


class HistoryTest(RuleRunner, unittest.TestCase):
    """`stale-open-item`, the one rule that reads earlier runs."""

    def window(self, *entries):
        return [{"runId": f"run-{index}", "startedAt": started,
                 "states": {entry["item_id"]: entry for entry in states}}
                for index, (started, states) in enumerate(entries)]

    def stale(self, ctx, *overrides):
        return self.fired(ctx, "stale-open-item", *overrides)

    def test_an_item_unchanged_across_the_window_is_reported(self):
        today = row("jira:RHOAIENG-1000", status_category="in_progress")
        ctx = context([today], history=self.window(
            ("2026-12-10T09:00:00Z", [dict(today)]),
            ("2026-12-19T09:00:00Z", [dict(today)])))
        found = self.stale(ctx)
        self.assertEqual(len(found), 1)
        self.assertIn("2026-12-10", found[0].detail)
        # And it does not claim the work stopped, only that the record did.
        self.assertIn("not about the work", found[0].detail)

    def test_a_change_to_the_item_s_own_fields_clears_it(self):
        today = row("jira:RHOAIENG-1000", status_category="in_progress")
        before = dict(today, content_hash="sha256:content-1")
        ctx = context([today], history=self.window(
            ("2026-12-10T09:00:00Z", [before]),
            ("2026-12-19T09:00:00Z", [dict(today)])))
        self.assertEqual(self.stale(ctx), [])

    def test_a_new_child_on_a_quiet_epic_does_not_clear_it(self):
        """The evidence hash moves when a child appears; the content hash does
        not, and an epic is not un-stalled by somebody filing a ticket."""
        today = row("jira:RHOAIENG-1000", kind="epic",
                    status_category="in_progress", evidence_hash="sha256:b")
        before = dict(today, evidence_hash="sha256:a")
        ctx = context([today], history=self.window(
            ("2026-12-10T09:00:00Z", [before]),
            ("2026-12-19T09:00:00Z", [dict(today)])))
        self.assertEqual(len(self.stale(ctx)), 1)

    def test_a_closed_item_is_not_stale_it_is_finished(self):
        today = row("jira:RHOAIENG-1000", status_category="done")
        ctx = context([today], history=self.window(
            ("2026-12-10T09:00:00Z", [dict(today)]),
            ("2026-12-19T09:00:00Z", [dict(today)])))
        self.assertEqual(self.stale(ctx), [])

    def test_an_item_not_in_scope_at_the_start_of_the_window_is_not_stale(self):
        today = row("jira:RHOAIENG-1000", status_category="in_progress")
        ctx = context([today], history=self.window(
            ("2026-12-10T09:00:00Z", []),
            ("2026-12-19T09:00:00Z", [dict(today)])))
        self.assertEqual(self.stale(ctx), [])

    def test_a_run_outside_the_window_does_not_count_toward_the_minimum(self):
        today = row("jira:RHOAIENG-1000", status_category="in_progress")
        ctx = context([today], history=self.window(
            ("2026-11-01T09:00:00Z", [dict(today)]),
            ("2026-12-19T09:00:00Z", [dict(today)])))
        _, statuses = self.run_rules(ctx)
        entry = self.status(statuses, "stale-open-item")
        self.assertEqual(entry["status"], "insufficient-history")
        self.assertEqual(entry["have"], 1)

    def test_the_window_is_the_rule_s_own_parameter(self):
        today = row("jira:RHOAIENG-1000", status_category="in_progress")
        ctx = context([today], history=self.window(
            ("2026-11-01T09:00:00Z", [dict(today)]),
            ("2026-12-19T09:00:00Z", [dict(today)])))
        found = self.stale(ctx, {"id": "stale-open-item",
                                 "predicate": {"params": {"days": 90}}})
        self.assertEqual(len(found), 1)
        self.assertIn("90 days", found[0].title)


class HistoryWindowTest(unittest.TestCase):
    def test_how_far_back_to_read_comes_from_the_rule_set(self):
        self.assertEqual(engine.history_days(rules.build()), 14)
        self.assertEqual(
            engine.history_days(rules.build(
                [{"id": "stale-open-item",
                  "predicate": {"params": {"days": 45}}}])),
            45)

    def test_a_set_with_no_history_dependent_rule_reads_nothing(self):
        ruleset = rules.build([{"id": rule_id, "enabled": False}
                               for rule_id in ("stale-open-item",
                                               "committed-scope-changed")])
        self.assertEqual(engine.history_days(ruleset), 0)


# --- through the whole report ---------------------------------------------


class ReportIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.config = cfg()
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.register_release(self.config)

    def record(self, run_id="run-1", started="2026-12-19T09:00:00Z", **kwargs):
        kwargs.setdefault("release", self.config.release_id)
        run = collection(run_id, **kwargs)
        run.started_at = started
        run.finished_at = started
        self.store.record(run)

    def populate(self, **overrides):
        base = dict(
            nodes=[node("jira:RHOAIENG-1000", kind="epic"),
                   node("jira:RHOAIENG-1001"),
                   node("jira:RHOAIENG-1002", access="forbidden")],
            states={"jira:RHOAIENG-1000": state("in_progress"),
                    "jira:RHOAIENG-1001": state("todo"),
                    "jira:RHOAIENG-1002": state("unknown",
                                                trackingModel="inaccessible")},
            memberships=[membership(f"jira:RHOAIENG-100{n}",
                                    commitment="committed")
                         for n in (0, 1, 2)],
            gaps=[{"reason": "forbidden", "subject": "jira:RHOAIENG-1002",
                   "detail": "403"}],
        )
        base.update(overrides)
        self.record(**base)

    def only_the_epic(self, run_id, started, completeness="complete"):
        self.record(run_id=run_id, started=started, completeness=completeness,
                    nodes=[node("jira:RHOAIENG-1000", kind="epic")],
                    states={"jira:RHOAIENG-1000": state("in_progress")},
                    memberships=[membership("jira:RHOAIENG-1000",
                                            commitment="committed")])

    def build(self, **kwargs):
        return assemble_mod.build(self.store, self.config, **kwargs)

    def test_the_report_lists_every_rule_and_its_evaluation_status(self):
        self.populate()
        block = self.build()["rules"]
        self.assertEqual(len(block["rules"]), len(rules.build()))
        self.assertEqual(sum(block["counts"].values()), len(block["rules"]))
        self.assertEqual(block["version"], rules.build().version)

    def test_the_renderings_refuse_to_drop_a_rule_that_could_not_run(self):
        self.populate()
        report = self.build()
        rendered = assemble_mod.render_all(report)
        self.assertTrue(render_mod.unrun_rules(report))
        for entry in render_mod.unrun_rules(report):
            self.assertIn(entry["id"], rendered["markdown"])

    def test_a_rendering_that_hides_an_unrun_rule_fails_the_cross_check(self):
        self.populate()
        report = self.build()
        rendered = assemble_mod.render_all(report)
        unrun = render_mod.unrun_rules(report)[0]
        broken = dict(rendered)
        broken["markdown"] = rendered["markdown"].replace(
            render_mod.rule_status_text(unrun), "")
        problems = render_mod.cross_check(report, broken)
        self.assertTrue(any(unrun["id"] in problem for problem in problems))

    def test_risk_and_data_confidence_stay_in_separate_sections(self):
        self.populate()
        markdown = assemble_mod.render_all(self.build())["markdown"]
        risk = markdown.index("## 2.")
        confidence = markdown.index("## 3.")
        quality = markdown.index("### Planning gaps and data quality")
        self.assertLess(risk, confidence)
        self.assertLess(confidence, quality)

    def test_there_is_still_no_composite_score(self):
        self.populate()
        for name, text in assemble_mod.render_all(self.build()).items():
            lowered = text.lower()
            for banned in ("health score", "overall score", "risk score"):
                self.assertNotIn(banned, lowered, f"{name}: {banned}")

    def test_a_second_collection_lets_the_history_dependent_rule_run(self):
        self.populate()
        self.only_the_epic("run-2", "2026-12-19T17:00:00Z")
        block = self.build(run_id="run-2")["rules"]
        entry = [item for item in block["rules"]
                 if item["id"] == "stale-open-item"][0]
        self.assertEqual(entry["status"], "evaluated")

    def test_the_risk_section_and_the_change_section_agree_about_scope(self):
        """The rule reads the comparison rather than recomputing it."""
        self.populate()
        self.only_the_epic("run-2", "2026-12-19T17:00:00Z")
        report = self.build(run_id="run-2", baseline="run-1")
        removed = report["changes"]["counts"].get("removed", 0)
        self.assertTrue(removed)
        finding = [item for item in report["findings"]
                   if item["ruleId"] == "committed-scope-changed"
                   and item["variant"] == "removed"][0]
        self.assertIn(f"{removed} item(s) removed", finding["title"])

    def test_a_partial_run_retires_nothing_and_so_reports_no_scope_loss(self):
        """A failed collection must never read as a problem going away."""
        self.populate()
        self.only_the_epic("run-2", "2026-12-19T17:00:00Z",
                           completeness="partial")
        report = self.build(run_id="run-2", baseline="run-1")
        self.assertEqual(report["changes"]["baseline"]["state"],
                         model.BASELINE_AVAILABLE)
        self.assertEqual(report["changes"]["counts"].get("removed", 0), 0)
        self.assertEqual(
            [item for item in report["findings"]
             if item["ruleId"] == "committed-scope-changed"
             and item["variant"] == "removed"], [])
        # The two items are named as unassessed rather than dropped.
        self.assertEqual(
            sorted(item["itemId"] for item in report["changes"]["notAssessed"]),
            ["jira:RHOAIENG-1001", "jira:RHOAIENG-1002"])

    def test_turning_a_rule_off_changes_the_report_s_rule_set_version(self):
        self.populate()
        before = self.build()["rules"]["version"]
        self.config = cfg(rules=[{"id": "collection-gaps", "enabled": False}])
        report = self.build()
        self.assertNotEqual(before, report["rules"]["version"])
        self.assertEqual(report["rules"]["counts"]["disabled"], 1)
        self.assertEqual(
            [item for item in report["findings"]
             if item["ruleId"] == "collection-gaps"], [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
