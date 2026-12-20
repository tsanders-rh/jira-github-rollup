#!/usr/bin/env python3
"""The finding lifecycle: what survives a run, and what a run may not conclude.

Every assertion here is about the same thing from a different angle — the
difference between *this problem is gone* and *this run could not see it*. A
platform that confuses the two tells a director that four risks cleared
overnight when what actually happened was a credential expiring.

Five properties, each tested directly rather than inferred:

- **Re-detection does not duplicate.** One identity, one row, a duration that
  grows.
- **A `failed` run resolves nothing at all.** Not one finding, not under any
  other condition.
- **A finding is resolved only when the run looked.** Complete run, rule
  evaluated, subject readable. Each of the three is removed on its own and
  the finding parks at `unobservable` with its duration intact.
- **A resolved finding that recurs is the same finding.** Same id, reopened,
  and the duration restarts rather than counting the months it was fixed.
- **A carried finding reaches the page.** It is absent from the risk table
  because nothing detected it, and absent for that reason must not render
  like absent because somebody fixed it.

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

from edi import config as config_mod, lifecycle, model  # noqa: E402
from edi._jgr import util as jgr_util  # noqa: E402
from edi.report import assemble as assemble_mod  # noqa: E402
from edi.report import findings as findings_mod  # noqa: E402
from edi.report import render as render_mod  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_sources import minimal_document  # noqa: E402
from test_edi_store import collection, membership, node, state  # noqa: E402

#: The rule every scenario below leans on. It takes a per-item subject, which
#: is what makes the readable-subject condition testable, and it is switched
#: off by an epic acquiring a GitHub link — a realistic way for a finding to
#: be genuinely resolved rather than merely unobserved.
RULE = "committed-without-observable-execution"

EPIC = "jira:RHOAIENG-1000"


def cfg(**overrides):
    overrides.setdefault("ownership", {"releaseOwner": "director@example.com"})
    return config_mod.validate(minimal_document(**overrides))


def moment(text):
    return jgr_util.parse_iso(text)


# --- the state machine, with no store at all ------------------------------


class StateMachineTest(unittest.TestCase):
    def test_a_finding_nobody_has_seen_before_opens(self):
        self.assertEqual(
            lifecycle.next_state(None, detected=True, resolvable=False),
            "open")

    def test_re_detection_leaves_an_open_finding_open(self):
        self.assertEqual(
            lifecycle.next_state("open", detected=True, resolvable=False),
            "open")

    def test_re_detection_does_not_un_acknowledge(self):
        # Nothing sets `acknowledged` yet. The transition is here so that the
        # command that will set it cannot be undone by the next morning's
        # collection, which would put the finding back at the top of a
        # briefing the director has already dealt with.
        self.assertEqual(
            lifecycle.next_state("acknowledged", detected=True,
                                 resolvable=False),
            "acknowledged")

    def test_seeing_an_unobservable_finding_again_makes_it_open(self):
        self.assertEqual(
            lifecycle.next_state("unobservable", detected=True,
                                 resolvable=False),
            "open")

    def test_a_resolved_finding_detected_again_reopens(self):
        self.assertEqual(
            lifecycle.next_state("resolved", detected=True, resolvable=False),
            "reopened")

    def test_absence_resolves_only_when_the_run_was_entitled_to_look(self):
        self.assertEqual(
            lifecycle.next_state("open", detected=False, resolvable=True),
            "resolved")
        self.assertEqual(
            lifecycle.next_state("open", detected=False, resolvable=False),
            "unobservable")

    def test_an_already_resolved_finding_is_not_reopened_by_silence(self):
        self.assertEqual(
            lifecycle.next_state("resolved", detected=False, resolvable=False),
            "resolved")

    def test_every_state_it_can_return_is_a_declared_one(self):
        for previous in (None,) + model.FINDING_STATES:
            for detected in (True, False):
                for resolvable in (True, False):
                    self.assertIn(
                        lifecycle.next_state(previous, detected, resolvable),
                        model.FINDING_STATES)


# --- the three conditions on resolution -----------------------------------


def row(**overrides):
    base = {"finding_id": "sha256:f1", "rule_id": RULE,
            "subject_id": EPIC, "subject": "RHOAIENG-1000"}
    base.update(overrides)
    return base


def run_row(completeness="complete", run_id="run-2",
            started="2026-12-19T09:00:00Z"):
    return {"run_id": run_id, "completeness": completeness,
            "started_at": started}


class ResolutionConditionTest(unittest.TestCase):
    def test_a_complete_run_with_the_rule_run_and_the_subject_read_may_close(self):
        self.assertIsNone(lifecycle.resolution_block(
            run_row(), row(), evaluated={RULE}, readable={EPIC}))

    def test_a_failed_run_may_not_close_anything(self):
        reason = lifecycle.resolution_block(
            run_row("failed"), row(), evaluated={RULE}, readable={EPIC})
        self.assertIn("failed", reason)
        self.assertIn("not evidence", reason)

    def test_a_partial_run_may_not_close_anything(self):
        reason = lifecycle.resolution_block(
            run_row("partial"), row(), evaluated={RULE}, readable={EPIC})
        self.assertIn("partial", reason)

    def test_a_rule_that_did_not_run_closes_nothing_it_found_before(self):
        reason = lifecycle.resolution_block(
            run_row(), row(), evaluated=set(), readable={EPIC})
        self.assertIn(RULE, reason)
        self.assertIn("nothing looked", reason)

    def test_an_unreadable_subject_closes_nothing(self):
        reason = lifecycle.resolution_block(
            run_row(), row(), evaluated={RULE}, readable=set())
        self.assertIn("RHOAIENG-1000", reason)
        self.assertIn("not an observation", reason)

    def test_a_finding_with_no_subject_needs_only_the_first_two(self):
        # "3 committed items have no owner" names no single item. There is no
        # subject to check the readability of, and demanding one would park
        # every aggregate finding at `unobservable` forever.
        self.assertIsNone(lifecycle.resolution_block(
            run_row(), row(subject_id=None, subject=None),
            evaluated={RULE}, readable=set()))


# --- planning, with no store either ---------------------------------------


def finding(subject_id=EPIC, rule_version="sha256:v1", variant=None,
            title="An invented finding"):
    return findings_mod.Finding(
        "planning-gap", "medium", "high", title,
        "What the collection saw.", "the field it saw it in",
        "Do something about it.", owner="director@example.com",
        subject_id=subject_id, subject="RHOAIENG-1000",
        rule_id=RULE, rule_version=rule_version, variant=variant)


def stored(found, state="open", opened="2026-12-01T09:00:00Z",
           rules_version="sha256:v1", **overrides):
    body = found.as_dict()
    base = {
        "finding_id": found.finding_id, "release_id": "example-3.7",
        "rule_id": found.rule_id, "rules_version": rules_version,
        "category": body["category"], "severity": body["severity"],
        "confidence": body["confidence"], "subject_id": found.subject_id,
        "subject": found.subject, "subject_url": None,
        "variant": found.variant, "title": found.title,
        "detail": found.detail, "evidence": found.provenance,
        "action": found.action, "owner": body["owner"], "state": state,
        "first_run_id": "run-1", "last_run_id": "run-1",
        "opened_at": opened, "changed_at": opened, "resolved_at": None,
    }
    base.update(overrides)
    return base


class PlanTest(unittest.TestCase):
    """`plan` is pure, so the awkward cases are cheap to state here."""

    def plan(self, stored_rows, found, **kwargs):
        kwargs.setdefault("run", run_row())
        kwargs.setdefault("evaluated", {RULE})
        kwargs.setdefault("readable", {EPIC})
        kwargs.setdefault("stamp", "2026-12-19T09:00:00Z")
        return lifecycle.plan(
            {entry["finding_id"]: entry for entry in stored_rows},
            list(found), **kwargs)

    def test_a_new_finding_opens_dated_from_this_run(self):
        found = finding()
        rows, observations, summary = self.plan([], [found])
        self.assertEqual(summary["opened"], [found.finding_id])
        self.assertEqual(rows[0]["state"], "open")
        self.assertEqual(rows[0]["opened_at"], "2026-12-19T09:00:00Z")
        self.assertEqual(rows[0]["first_run_id"], "run-2")
        self.assertEqual(len(observations), 1)

    def test_re_detection_keeps_the_original_open_date(self):
        found = finding()
        rows, _, summary = self.plan([stored(found)], [found])
        self.assertEqual(summary["persisting"], [found.finding_id])
        self.assertEqual(summary["opened"], [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["opened_at"], "2026-12-01T09:00:00Z")

    def test_a_resolved_finding_already_closed_is_left_entirely_alone(self):
        # No row and no observation. Writing a sighting every morning for a
        # problem nobody is looking at any more buries the ones that mean
        # something.
        found = finding()
        rows, observations, summary = self.plan(
            [stored(found, state="resolved",
                    resolved_at="2026-12-10T09:00:00Z")], [])
        self.assertEqual(rows, [])
        self.assertEqual(observations, [])
        self.assertEqual(summary["resolved"], [])

    def test_a_reopened_finding_keeps_its_id_and_restarts_its_duration(self):
        found = finding()
        rows, _, summary = self.plan(
            [stored(found, state="resolved",
                    resolved_at="2026-12-10T09:00:00Z")], [found])
        self.assertEqual(summary["reopened"], [found.finding_id])
        self.assertEqual(rows[0]["finding_id"], found.finding_id)
        self.assertEqual(rows[0]["state"], "reopened")
        self.assertIsNone(rows[0]["resolved_at"])
        self.assertEqual(rows[0]["opened_at"], "2026-12-19T09:00:00Z")
        # The first time it happened is still on the record.
        self.assertEqual(rows[0]["first_run_id"], "run-1")

    def test_a_rule_changing_under_a_finding_restarts_it_rather_than_forking(self):
        found = finding(rule_version="sha256:v2")
        rows, _, summary = self.plan(
            [stored(found, rules_version="sha256:v1")], [found])
        self.assertEqual(summary["redefined"], [found.finding_id])
        self.assertEqual(len(rows), 1, "a retuned rule must not fork the finding")
        self.assertEqual(rows[0]["finding_id"], found.finding_id)
        self.assertEqual(rows[0]["rules_version"], "sha256:v2")
        self.assertEqual(rows[0]["opened_at"], "2026-12-19T09:00:00Z")

    def test_two_variants_of_one_rule_are_two_findings(self):
        one = finding(subject_id=None, variant="forbidden")
        other = finding(subject_id=None, variant="rate-limited")
        self.assertNotEqual(one.finding_id, other.finding_id)
        rows, _, summary = self.plan([], [one, other])
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(summary["opened"]), 2)

    def test_an_absent_finding_resolves_when_the_run_was_entitled_to_look(self):
        found = finding()
        rows, observations, summary = self.plan([stored(found)], [])
        self.assertEqual(summary["resolved"], [found.finding_id])
        self.assertEqual(rows[0]["state"], "resolved")
        self.assertEqual(rows[0]["resolved_at"], "2026-12-19T09:00:00Z")
        self.assertEqual(observations[0]["state"], "resolved")

    def test_an_absent_finding_the_run_could_not_check_keeps_its_duration(self):
        found = finding()
        rows, observations, summary = self.plan(
            [stored(found)], [], readable=set())
        self.assertEqual(summary["unobservable"], [found.finding_id])
        self.assertEqual(rows[0]["state"], "unobservable")
        self.assertIsNone(rows[0]["resolved_at"])
        self.assertEqual(rows[0]["opened_at"], "2026-12-01T09:00:00Z")
        self.assertIn("not an observation", observations[0]["detail"])

    def test_a_failed_run_resolves_nothing_at_all(self):
        # The criterion, asserted directly and not through a scenario that
        # happens to produce it: every other condition is satisfied, and the
        # completeness alone is enough to refuse.
        found = finding()
        rows, _, summary = self.plan(
            [stored(found)], [], run=run_row("failed"),
            evaluated={RULE}, readable={EPIC})
        self.assertEqual(summary["resolved"], [])
        self.assertEqual(rows[0]["state"], "unobservable")

    def test_a_partial_run_resolves_nothing_at_all(self):
        found = finding()
        rows, _, summary = self.plan(
            [stored(found)], [], run=run_row("partial"))
        self.assertEqual(summary["resolved"], [])
        self.assertEqual(rows[0]["state"], "unobservable")


# --- through the store ----------------------------------------------------


class StoreLifecycleTest(unittest.TestCase):
    """Two or three collections against one in-memory store."""

    def setUp(self):
        self.config = cfg()
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.register_release(self.config)

    def world(self, tracking="not-established", access="ok", present=True):
        """One epic, in direct scope, with no upstream link.

        `not-established` is the tracking model that makes it a gap rather
        than an unassessable dimension, so `RULE` fires. Switching it to
        `jira-native` is execution becoming visible, which is how the finding
        legitimately goes away.
        """
        if not present:
            return {"nodes": [], "states": {}, "memberships": []}
        return {
            "nodes": [node(EPIC, kind="epic", access=access)],
            "states": {EPIC: state("in_progress", tracking_model=tracking,
                                   title="An invented epic")},
            "memberships": [membership(EPIC, commitment="committed")],
        }

    def record(self, run_id, started, completeness="complete", **kwargs):
        body = collection(run_id, completeness=completeness,
                          release=self.config.release_id, **kwargs)
        body.started_at = started
        body.finished_at = started
        self.store.record(body)
        return self.store.run(run_id)

    def advance(self, run, config=None):
        return lifecycle.advance(self.store, config or self.config, run,
                                 now=moment(run["started_at"]))

    def only_finding(self):
        rows = [entry for entry in self.store.findings(self.config.release_id)
                if entry["rule_id"] == RULE]
        self.assertEqual(len(rows), 1, "the rule should hold exactly one finding")
        return rows[0]


class IdentityTest(StoreLifecycleTest):
    def test_re_running_produces_no_duplicate_and_a_longer_duration(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        opened = self.only_finding()["opened_at"]

        second = self.record("run-2", "2026-12-08T09:00:00Z", **self.world())
        summary = self.advance(second)

        held = self.only_finding()
        self.assertEqual(held["opened_at"], opened)
        self.assertEqual(held["state"], "open")
        self.assertEqual(held["last_run_id"], "run-2")
        # Scoped to this rule rather than the release. Other rules legitimately
        # open on the second run — `stale-open-item` has no history to measure
        # against on the first one, which is the `insufficient-history` status
        # becoming an answer once there are two runs to compare.
        self.assertNotIn(held["finding_id"], summary["opened"])
        self.assertIn(held["finding_id"], summary["persisting"])

        report = assemble_mod.build(self.store, self.config)
        body = [entry for entry in report["findings"]
                if entry["ruleId"] == RULE][0]
        self.assertEqual(body["daysOpen"], 7)
        self.assertEqual(body["firstRunId"], "run-1")

    def test_each_run_records_its_own_sighting(self):
        for index, day in enumerate(("01", "02", "03"), start=1):
            run = self.record(f"run-{index}", f"2026-12-{day}T09:00:00Z",
                              **self.world())
            self.advance(run)
        held = self.only_finding()
        seen = [self.store.finding_observations(f"run-{index}")
                for index in (1, 2, 3)]
        for observations in seen:
            self.assertIn(held["finding_id"],
                          {entry["finding_id"] for entry in observations})

    def test_advancing_the_same_run_twice_changes_nothing(self):
        run = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(run)
        before = self.only_finding()
        self.advance(run)
        self.assertEqual(self.only_finding(), before)

    def test_the_lifecycle_refuses_to_replay_an_older_run(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        second = self.record("run-2", "2026-12-08T09:00:00Z", **self.world())
        self.advance(second)

        summary = self.advance(first)
        self.assertFalse(summary["advanced"])
        self.assertIn("run-2", summary["reason"])
        # Nothing was aged backwards to the older run.
        self.assertEqual(self.only_finding()["last_run_id"], "run-2")


class ResolutionTest(StoreLifecycleTest):
    def test_execution_becoming_visible_resolves_the_finding(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        self.assertEqual(self.only_finding()["state"], "open")

        second = self.record("run-2", "2026-12-08T09:00:00Z",
                             **self.world(tracking="jira-native"))
        summary = self.advance(second)

        held = self.only_finding()
        self.assertEqual(held["state"], "resolved")
        self.assertEqual(held["resolved_at"], "2026-12-08T09:00:00Z")
        self.assertEqual(summary["resolved"], [held["finding_id"]])

    def test_a_failed_collection_resolves_nothing(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        second = self.record("run-2", "2026-12-08T09:00:00Z",
                             completeness="failed", **self.world(present=False))
        summary = self.advance(second)

        held = self.only_finding()
        self.assertEqual(summary["resolved"], [])
        self.assertEqual(held["state"], "unobservable")
        self.assertIsNone(held["resolved_at"])
        self.assertEqual(held["opened_at"], "2026-12-01T09:00:00Z")

    def test_a_subject_that_went_unreadable_parks_rather_than_closes(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        second = self.record("run-2", "2026-12-08T09:00:00Z",
                             **self.world(access="forbidden",
                                          tracking="inaccessible"))
        self.advance(second)

        held = self.only_finding()
        self.assertEqual(held["state"], "unobservable")
        self.assertEqual(held["opened_at"], "2026-12-01T09:00:00Z")
        observed = {entry["finding_id"]: entry for entry
                    in self.store.finding_observations("run-2")}
        self.assertIn("could not be read",
                      observed[held["finding_id"]]["detail"])

    def test_switching_a_rule_off_does_not_close_what_it_found(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)

        silenced = cfg(ownership={"releaseOwner": "director@example.com"},
                       rules=[{"id": RULE, "enabled": False}])
        second = self.record("run-2", "2026-12-08T09:00:00Z", **self.world())
        self.advance(second, config=silenced)

        held = self.only_finding()
        self.assertEqual(held["state"], "unobservable")
        self.assertIn("did not run", self.store.finding_observations("run-2")[0]
                      ["detail"] or "")

    def test_a_resolved_finding_that_recurs_reuses_its_id(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        original = self.only_finding()["finding_id"]

        second = self.record("run-2", "2026-12-08T09:00:00Z",
                             **self.world(tracking="jira-native"))
        self.advance(second)
        self.assertEqual(self.only_finding()["state"], "resolved")

        third = self.record("run-3", "2026-12-15T09:00:00Z", **self.world())
        summary = self.advance(third)

        held = self.only_finding()
        self.assertEqual(held["finding_id"], original)
        self.assertEqual(held["state"], "reopened")
        self.assertIsNone(held["resolved_at"])
        self.assertEqual(held["first_run_id"], "run-1")
        self.assertEqual(held["opened_at"], "2026-12-15T09:00:00Z")
        self.assertEqual(summary["reopened"], [original])


# --- what reaches the page ------------------------------------------------


class ReportLifecycleTest(StoreLifecycleTest):
    def report(self, **kwargs):
        return assemble_mod.build(self.store, self.config, **kwargs)

    def test_a_run_whose_lifecycle_was_never_advanced_says_so(self):
        self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        report = self.report()
        self.assertFalse(report["lifecycle"]["advanced"])
        self.assertIn("not advanced", report["lifecycle"]["reason"])
        for body in report["findings"]:
            self.assertIsNone(body["daysOpen"],
                              "an unrecorded duration is unknown, never zero")
        rendered = assemble_mod.render_all(report)
        self.assertIn("lifecycle was not advanced", rendered["markdown"])

    def test_a_carried_finding_is_named_in_every_prose_format(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        second = self.record("run-2", "2026-12-08T09:00:00Z",
                             completeness="partial", **self.world(present=False))
        self.advance(second)

        report = self.report()
        carried = report["lifecycle"]["carried"]
        self.assertTrue(carried)
        line = render_mod.carried_text(carried[0])
        rendered = assemble_mod.render_all(report)
        self.assertIn(line, rendered["markdown"])
        self.assertIn("unobservable", line)
        self.assertIn("7d", line, "a parked finding keeps its duration")
        # `render_all` cross-checks before returning, so reaching here is the
        # assertion that nothing dropped it; this names the failure.
        self.assertIn(line.split(" — ")[0], rendered["html"])

    def test_a_rendering_that_hides_a_carried_finding_fails_the_cross_check(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        second = self.record("run-2", "2026-12-08T09:00:00Z",
                             completeness="partial", **self.world(present=False))
        self.advance(second)

        report = self.report()
        rendered = assemble_mod.render_all(report)
        entry = report["lifecycle"]["carried"][0]
        hidden = dict(rendered)
        hidden["markdown"] = rendered["markdown"].replace(
            render_mod.carried_text(entry), "")
        problems = render_mod.cross_check(report, hidden)
        self.assertTrue(any("carried finding" in problem
                            for problem in problems), problems)

    def test_the_note_counts_what_the_run_could_not_re_check(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        second = self.record("run-2", "2026-12-08T09:00:00Z",
                             completeness="failed", **self.world(present=False))
        self.advance(second)

        report = self.report()
        note = render_mod.lifecycle_note(report)
        self.assertIn("could not re-check", note)
        self.assertIn("never resolved", note)
        self.assertEqual(report["lifecycle"]["counts"]["resolved"], 0)
        self.assertEqual(len(report["lifecycle"]["carried"]),
                         report["lifecycle"]["counts"]["unobservable"])

    def test_an_older_run_reports_the_durations_of_its_own_day(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        second = self.record("run-2", "2026-12-20T09:00:00Z", **self.world())
        self.advance(second)

        early = self.report(run_id="run-1")
        late = self.report(run_id="run-2")
        key = [entry for entry in late["findings"]
               if entry["ruleId"] == RULE][0]["findingId"]
        self.assertEqual(early["lifecycle"]["byId"][key]["daysOpen"], 0)
        self.assertEqual(late["lifecycle"]["byId"][key]["daysOpen"], 19)

    def test_the_findings_table_carries_the_duration(self):
        first = self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.advance(first)
        second = self.record("run-2", "2026-12-04T09:00:00Z", **self.world())
        self.advance(second)
        rendered = assemble_mod.render_all(self.report())
        self.assertIn("| Category | Severity | Confidence | Open |",
                      rendered["markdown"])
        self.assertIn("| 3d |", rendered["markdown"])

    def test_the_lifecycle_never_reaches_jira(self):
        # Hard constraint 1, kept honest by a grep rather than by review: the
        # skill's comment path was approved separately and nothing in `edi`
        # may reach it.
        source = os.path.join(ROOT, "edi", "lifecycle.py")
        with open(source, "r", encoding="utf-8") as handle:
            text = handle.read()
        for forbidden in ("addOrEditJiraIssueComment", "POST", "requests."):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
