#!/usr/bin/env python3
"""Observable blockers: what was read, how sure we are, and what is refused.

The whole layer exists to carry one distinction from a Jira field to a
director's page intact: somebody *chose* a link type that says "is blocked
by", or somebody *wrote a sentence*. Both are worth reporting. Presenting the
second as the first is the failure, and it is the one most of these tests are
about.

Properties tested directly rather than inferred:

- **Confidence follows provenance and cannot be overstated.** It is a
  property, not an argument, and the three sources land on three rungs.
- **Nothing is inferred from a title.** No similarity, no near-match; a
  reference or no dependency.
- **An unresolvable target is kept.** A blockage on something outside the
  collection is still a blockage, and dropping it is what makes a blocker
  report quietly optimistic.
- **Only `done` clears a blockage.** Not `not_planned`, and never an
  unreadable target.
- **The renderings say which kind each one is**, and `cross_check` refuses a
  rendering that drops one.

Every fixture is invented.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakejira  # noqa: E402
from edi import collect as collect_mod  # noqa: E402
from edi import config as config_mod, depend, model, traverse  # noqa: E402
from edi import rules as rules_mod  # noqa: E402
from edi.report import assemble as assemble_mod  # noqa: E402
from edi.report import render as render_mod  # noqa: E402
from edi.report import tally as tally_mod  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_sources import minimal_document  # noqa: E402
from test_edi_store import (SEED_JQL, CollectorHarness, collection,  # noqa: E402
                            membership, node, state)

EPIC = "jira:RHOAIENG-1000"
OTHER = "jira:RHOAIENG-2000"


def cfg(**overrides):
    overrides.setdefault("ownership", {"releaseOwner": "director@example.com"})
    return config_mod.validate(minimal_document(**overrides))


def link(key, type_name, outward=None, inward=None):
    """One Jira issue-link payload, in the shape the REST API returns."""
    body = {"type": {"name": "Blocks", "outward": None, "inward": None}}
    body["type"]["outward" if outward else "inward"] = type_name
    body["outwardIssue" if outward else "inwardIssue"] = {"key": key}
    return body


# --- the confidence ladder ------------------------------------------------


class ProvenanceTest(unittest.TestCase):
    def test_the_three_sources_land_on_three_rungs(self):
        self.assertEqual(
            [model.dependency_confidence(name)
             for name in model.DEPENDENCY_PROVENANCE],
            ["high", "medium", "low"])

    def test_only_a_jira_link_type_counts_as_declared(self):
        declared = [name for name in model.DEPENDENCY_PROVENANCE
                    if model.dependency_declared(name)]
        self.assertEqual(declared, ["jira-issue-link"])

    def test_an_unknown_provenance_raises_rather_than_defaulting(self):
        with self.assertRaises(ValueError):
            model.dependency_confidence("someone-said-so")

    def test_confidence_cannot_be_passed_in(self):
        """It is derived, so there is no argument that could overstate it."""
        edge = depend.Dependency(EPIC, OTHER, "blocked_by", "jira-text")
        self.assertEqual(edge.confidence, "low")
        self.assertFalse(edge.declared)
        with self.assertRaises(TypeError):
            depend.Dependency(EPIC, OTHER, "blocked_by", "jira-text",
                              confidence="high")

    def test_a_dependency_needs_a_known_direction_and_provenance(self):
        for kwargs in ({"direction": "slows"}, {"provenance": "a-hunch"}):
            body = {"direction": "blocked_by", "provenance": "jira-text"}
            body.update(kwargs)
            with self.assertRaises(depend.DependencyError):
                depend.Dependency(EPIC, OTHER, **body)

    def test_an_item_cannot_block_itself(self):
        with self.assertRaises(depend.DependencyError):
            depend.Dependency(EPIC, EPIC, "blocked_by", "jira-issue-link",
                              target_id=EPIC)


# --- extraction -----------------------------------------------------------


class JiraLinkTest(unittest.TestCase):
    def issue(self, *links):
        return {"key": "RHOAIENG-1000", "fields": {"issuelinks": list(links)}}

    def test_a_blocking_link_type_becomes_a_declared_dependency(self):
        found = list(depend.from_jira_issue_links(
            self.issue(link("RHOAIENG-2000", "is blocked by", inward=True))))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].direction, "blocked_by")
        self.assertEqual(found[0].target_ref, OTHER)
        self.assertTrue(found[0].declared)
        self.assertEqual(found[0].confidence, "high")

    def test_the_other_direction_is_kept_as_the_other_direction(self):
        found = list(depend.from_jira_issue_links(
            self.issue(link("RHOAIENG-2000", "blocks", outward=True))))
        self.assertEqual(found[0].direction, "blocks")

    def test_a_link_type_that_is_not_a_dependency_produces_nothing(self):
        """`relates to` is a relationship. Promoting it would invent one."""
        found = list(depend.from_jira_issue_links(
            self.issue(link("RHOAIENG-2000", "relates to", outward=True))))
        self.assertEqual(found, [])

    def test_an_unrecognized_link_type_produces_nothing(self):
        found = list(depend.from_jira_issue_links(
            self.issue(link("RHOAIENG-2000", "is sequenced after",
                            outward=True))))
        self.assertEqual(found, [])


class GithubBodyTest(unittest.TestCase):
    def found(self, body, repo="example-org/platform", number="12"):
        return list(depend.from_github_body(repo, number, body))

    def test_a_qualified_reference_in_a_blocking_clause_is_medium(self):
        found = self.found("Blocked by example-org/runtime#7 landing first.")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].target_ref, "gh:example-org/runtime#7")
        self.assertEqual(found[0].confidence, "medium")
        self.assertFalse(found[0].declared)

    def test_a_bare_reference_resolves_against_its_own_repository(self):
        found = self.found("Depends on #9.")
        self.assertEqual(found[0].target_ref, "gh:example-org/platform#9")

    def test_a_reference_in_a_fenced_block_is_not_a_blocker(self):
        self.assertEqual(
            self.found("Blocked by nothing.\n```\ngit log #7\n```\n"), [])

    def test_a_reference_in_inline_code_is_not_a_blocker(self):
        self.assertEqual(self.found("Blocked on `git rebase #42` only."), [])

    def test_a_reference_with_no_cue_word_is_not_a_blocker(self):
        """A mention is a cross-reference; `relate` records those."""
        self.assertEqual(self.found("See example-org/runtime#7 for context."),
                         [])

    def test_an_issue_does_not_block_itself(self):
        self.assertEqual(self.found("Blocked by example-org/platform#12."), [])


class JiraTextTest(unittest.TestCase):
    def found(self, text, key="RHOAIENG-1000", where="description"):
        return list(depend.from_jira_text(key, text, where))

    def test_a_key_in_a_blocking_clause_is_low_confidence(self):
        found = self.found("This is blocked on PLATFORM-901.")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].target_ref, "jira:PLATFORM-901")
        self.assertEqual(found[0].confidence, "low")
        self.assertFalse(found[0].declared)

    def test_the_field_it_was_read_from_reaches_the_detail(self):
        found = self.found("Blocked on PLATFORM-901.", where="field cf[1]")
        self.assertTrue(found[0].detail.startswith("field cf[1]: "))

    def test_a_key_in_a_different_clause_is_not_attached(self):
        """The window is one clause. Two sentences are two claims."""
        self.assertEqual(
            self.found("This needs review. See PLATFORM-901 for background."),
            [])

    def test_a_clause_whose_cues_disagree_is_skipped_not_guessed(self):
        self.assertEqual(
            self.found("PLATFORM-1 blocks us and we are blocked by "
                       "PLATFORM-2"),
            [])

    def test_a_standard_name_shaped_like_a_key_is_not_one(self):
        self.assertEqual(self.found("Blocked by UTF-8 encoding problems."), [])
        self.assertEqual(self.found("Blocked on CVE-2024-1234."), [])

    def test_a_similar_title_produces_no_dependency(self):
        """The Phase 0 ban: no similarity, anywhere, ever."""
        self.assertEqual(
            self.found("Blocked by the model registry work in the platform "
                       "team's epic"),
            [])

    def test_a_bullet_list_of_blockers_is_several_claims(self):
        found = self.found("Blocked by:\n- blocked on PLATFORM-1\n"
                           "- blocked on PLATFORM-2\n")
        self.assertEqual(sorted(edge.target_ref for edge in found),
                         ["jira:PLATFORM-1", "jira:PLATFORM-2"])

    def test_the_quoted_clause_is_trimmed_to_one_line(self):
        found = self.found("Blocked on PLATFORM-901\n  until the platform "
                           "team ships")
        self.assertNotIn("\n", found[0].detail)


# --- the set --------------------------------------------------------------


class DependencySetTest(unittest.TestCase):
    def setUp(self):
        self.deps = depend.DependencySet()

    def test_the_same_claim_twice_is_one_dependency(self):
        for _ in range(2):
            self.deps.record(EPIC, OTHER, "blocked_by", "jira-issue-link")
        self.assertEqual(len(self.deps), 1)

    def test_the_same_blockage_from_two_sources_is_two_rows(self):
        """Corroboration. One declared and one written down is worth saying."""
        self.deps.record(EPIC, OTHER, "blocked_by", "jira-issue-link")
        self.deps.record(EPIC, OTHER, "blocked_by", "jira-text")
        self.assertEqual(len(self.deps), 2)

    def test_resolving_a_target_does_not_make_it_a_new_claim(self):
        self.deps.record(EPIC, OTHER, "blocked_by", "jira-text")
        self.deps.resolve({OTHER})
        self.assertEqual(len(self.deps), 1)
        self.assertEqual(list(self.deps)[0].target_id, OTHER)

    def test_an_unresolvable_target_is_kept_with_its_raw_reference(self):
        self.deps.record(EPIC, "jira:PLATFORM-901", "blocked_by", "jira-text")
        self.deps.resolve({EPIC})
        edge = list(self.deps)[0]
        self.assertEqual(len(self.deps), 1)
        self.assertIsNone(edge.target_id)
        self.assertFalse(edge.resolved)
        self.assertEqual(edge.target_ref, "jira:PLATFORM-901")

    def test_blocking_reads_both_directions_from_the_right_end(self):
        self.deps.record(EPIC, OTHER, "blocked_by", "jira-issue-link")
        self.deps.record("jira:RHOAIENG-3000", EPIC, "blocks",
                         "jira-issue-link", target_id=EPIC)
        self.assertEqual(len(self.deps.blocking(EPIC)), 2)


# --- collection -----------------------------------------------------------


class CollectionTextTest(unittest.TestCase):
    """The ADF flattener. A description arrives as a document, not a string."""

    def test_paragraphs_become_clause_boundaries(self):
        adf = {"type": "doc", "content": [
            {"type": "paragraph", "content": [
                {"type": "text", "text": "This needs review"}]},
            {"type": "paragraph", "content": [
                {"type": "text", "text": "See PLATFORM-901"}]},
        ]}
        text = collect_mod._text(adf)
        self.assertEqual(list(depend.from_jira_text("RHOAIENG-1", text, "d")),
                         [])

    def test_a_blocking_paragraph_is_read(self):
        adf = {"type": "doc", "content": [
            {"type": "paragraph", "content": [
                {"type": "text", "text": "Blocked on PLATFORM-901"}]},
        ]}
        found = list(depend.from_jira_text(
            "RHOAIENG-1", collect_mod._text(adf), "description"))
        self.assertEqual(found[0].target_ref, "jira:PLATFORM-901")

    def test_a_plain_string_description_is_read_unchanged(self):
        self.assertEqual(collect_mod._text("Blocked on PLATFORM-901."),
                         "Blocked on PLATFORM-901.")


# --- the store ------------------------------------------------------------


class DependencyStoreTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.config = cfg()
        self.store.register_release(self.config)

    def record(self, run_id, deps, access="ok"):
        body = collection(
            run_id,
            nodes=[node(EPIC, kind="epic", access=access),
                   node(OTHER, kind="epic")],
            states={EPIC: state("in_progress"), OTHER: state("todo")},
            memberships=[membership(EPIC, commitment="committed"),
                         membership(OTHER, role="contributing")],
            dependencies=deps,
            release=self.config.release_id)
        self.store.record(body)
        return self.store.run(run_id)

    def deps(self, *records):
        out = depend.DependencySet()
        for args in records:
            out.record(*args)
        return out

    def test_a_dependency_round_trips_without_a_confidence_column(self):
        self.record("run-1", self.deps(
            (EPIC, OTHER, "blocked_by", "jira-issue-link")))
        row = self.store.dependencies("run-1")[0]
        self.assertEqual(row["state"], "present")
        self.assertEqual(row["declared"], 1)
        self.assertNotIn("confidence", row)
        self.assertEqual(model.dependency_confidence(row["provenance"]),
                         "high")

    def test_an_unresolved_target_is_stored_as_present_not_absent(self):
        self.record("run-1", self.deps(
            (EPIC, "jira:PLATFORM-901", "blocked_by", "jira-text")))
        row = self.store.dependencies("run-1")[0]
        self.assertEqual(row["state"], "present")
        self.assertIsNone(row["target_id"])

    def test_a_claim_taken_out_of_a_readable_field_is_absent(self):
        self.record("run-1", self.deps(
            (EPIC, OTHER, "blocked_by", "jira-text")))
        self.record("run-2", self.deps())
        self.assertEqual(self.store.dependencies("run-2")[0]["state"],
                         "absent")

    def test_a_claim_whose_source_could_not_be_read_is_unobservable(self):
        self.record("run-1", self.deps(
            (EPIC, OTHER, "blocked_by", "jira-text")))
        self.record("run-2", self.deps(), access="forbidden")
        self.assertEqual(self.store.dependencies("run-2")[0]["state"],
                         "unobservable")

    def test_a_target_that_resolves_later_is_the_same_dependency(self):
        self.record("run-1", self.deps(
            (EPIC, OTHER, "blocked_by", "jira-text")))
        later = self.deps()
        later.record(EPIC, OTHER, "blocked_by", "jira-text", target_id=OTHER)
        self.record("run-2", later)
        self.assertEqual(len(self.store.dependencies()), 1)
        self.assertEqual(self.store.dependencies("run-2")[0]["target_id"],
                         OTHER)

    def test_re_recording_a_run_leaves_the_other_runs_alone(self):
        self.record("run-1", self.deps(
            (EPIC, OTHER, "blocked_by", "jira-text")))
        self.record("run-2", self.deps())
        self.record("run-2", self.deps())
        self.assertEqual(len(self.store.dependencies("run-1")), 1)
        self.assertEqual(len(self.store.dependencies("run-2")), 1)


# --- counting -------------------------------------------------------------


def row(target_id=OTHER, direction="blocked_by", provenance="jira-issue-link",
        source=EPIC, state_name="present", detail=None, target_ref=None):
    return {"source_id": source, "target_ref": target_ref or target_id or "x",
            "target_id": target_id, "direction": direction,
            "provenance": provenance,
            "declared": 1 if model.dependency_declared(provenance) else 0,
            "state": state_name, "detail": detail}


def item(item_id, status="todo", access="ok", title="An invented item"):
    return {"item_id": item_id, "system": item_id.split(":", 1)[0],
            "item_key": item_id.split(":", 1)[1], "repo": None,
            "status_category": status, "access": access,
            "title": title, "url": None}


class BlockerTallyTest(unittest.TestCase):
    def tally(self, rows, items=None, direct=(EPIC,)):
        by_item = {entry["item_id"]: entry for entry in
                   (items or [item(EPIC), item(OTHER)])}
        roles = {name: {"direct"} for name in direct}
        return tally_mod.blockers(rows, by_item, list(direct), roles)

    def test_an_unfinished_target_is_a_live_blockage(self):
        counted = self.tally([row()])
        self.assertEqual(counted["byState"]["live"], 1)
        self.assertEqual(counted["blockedDirect"], 1)

    def test_a_done_target_clears_it(self):
        counted = self.tally([row()],
                             items=[item(EPIC), item(OTHER, status="done")])
        self.assertEqual(counted["byState"]["cleared"], 1)
        self.assertEqual(counted["blockedDirect"], 0)
        self.assertEqual(counted["items"], [])

    def test_a_target_closed_as_not_planned_does_not_clear_it(self):
        """The thing being waited on is now never arriving."""
        counted = self.tally(
            [row()], items=[item(EPIC), item(OTHER, status="not_planned")])
        self.assertEqual(counted["byState"]["live"], 1)

    def test_an_unreadable_target_is_unknown_never_cleared(self):
        counted = self.tally(
            [row()], items=[item(EPIC), item(OTHER, access="forbidden")])
        self.assertEqual(counted["byState"]["unknown"], 1)
        self.assertEqual(counted["unknownDirect"], 1)

    def test_an_unresolved_target_is_counted_and_unknown(self):
        counted = self.tally([row(target_id=None,
                                  target_ref="jira:PLATFORM-901")])
        self.assertEqual(counted["unresolvedTargets"], 1)
        self.assertEqual(counted["byState"]["unknown"], 1)

    def test_an_absent_claim_is_not_a_current_blockage(self):
        counted = self.tally([row(state_name="absent")])
        self.assertEqual(counted["observed"], 0)

    def test_an_unobservable_claim_is_not_a_current_blockage(self):
        counted = self.tally([row(state_name="unobservable")])
        self.assertEqual(counted["observed"], 0)

    def test_declared_and_mentioned_are_counted_apart(self):
        counted = self.tally([row(), row(provenance="jira-text",
                                         target_ref="jira:X-1",
                                         target_id=None)])
        self.assertEqual((counted["declared"], counted["mentioned"]), (1, 1))
        self.assertEqual(counted["byConfidence"],
                         {"high": 1, "medium": 0, "low": 1})

    def test_a_blocks_claim_is_the_same_fact_from_the_other_end(self):
        counted = self.tally([row(source=OTHER, target_id=EPIC,
                                  direction="blocks")],
                             items=[item(EPIC), item(OTHER)])
        self.assertEqual([entry["itemId"] for entry in counted["items"]],
                         [EPIC])

    def test_contributing_work_is_counted_and_exported_not_listed(self):
        counted = self.tally([row(source=OTHER, target_id=EPIC)],
                             direct=(EPIC,))
        self.assertEqual(counted["observed"], 1)
        self.assertEqual(counted["items"], [])
        self.assertIn(OTHER, counted["byItem"])


# --- the rule -------------------------------------------------------------


class BlockedRuleTest(unittest.TestCase):
    """The shipped rule, its variants, and what it refuses to conclude."""

    def setUp(self):
        self.config = cfg()
        self.ruleset = self.config.rules

    def context(self, rows, states=None, access="ok"):
        states = states or [
            {"item_id": EPIC, "system": "jira", "item_key": "RHOAIENG-1000",
             "repo": None, "status_category": "in_progress", "access": access,
             "title": "An invented epic", "url": None,
             "tracking_model": "jira-native", "assignee": "someone",
             "estimate": 3, "milestone_due": None, "content_hash": "sha256:a"},
            {"item_id": OTHER, "system": "jira", "item_key": "RHOAIENG-2000",
             "repo": None, "status_category": "todo", "access": "ok",
             "title": "Another invented epic", "url": None,
             "tracking_model": "jira-native", "assignee": "someone",
             "estimate": 3, "milestone_due": None, "content_hash": "sha256:b"},
        ]
        return rules_mod.Context(
            self.config, {"run_id": "run-1", "started_at": "2026-12-19T09:00:00Z"},
            states, [{"item_id": EPIC, "role": "direct",
                      "commitment": "committed"}],
            [], [], {"baseline": {"state": model.NO_BASELINE, "reason": "x"},
                     "changes": [], "counts": {}, "total": 0},
            dependencies=rows)

    def evaluate(self, rows, **kwargs):
        found, statuses = rules_mod.evaluate(self.ruleset,
                                             self.context(rows, **kwargs))
        status = [entry for entry in statuses
                  if entry["id"] == "blocked-work-item"][0]
        return ([finding for finding in found
                 if finding.rule_id == "blocked-work-item"], status)

    def test_a_declared_blockage_is_high_severity_and_high_confidence(self):
        found, status = self.evaluate([row()])
        self.assertEqual(status["status"], "evaluated")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].severity, "high")
        self.assertEqual(found[0].confidence, "high")
        self.assertEqual(found[0].category, "blocker")

    def test_a_prose_blockage_is_never_the_same_claim_as_a_declared_one(self):
        declared, _ = self.evaluate([row()])
        mentioned, _ = self.evaluate([row(provenance="jira-text")])
        self.assertEqual(mentioned[0].severity, "low")
        self.assertEqual(mentioned[0].confidence, "low")
        self.assertNotEqual(declared[0].confidence, mentioned[0].confidence)
        self.assertIn("mentioned as blocked", mentioned[0].detail)
        self.assertIn("declared blocked", declared[0].detail)

    def test_one_finding_per_item_not_per_blockage(self):
        found, _ = self.evaluate([row(), row(provenance="jira-text")])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].severity, "high")

    def test_a_cleared_blockage_produces_no_finding(self):
        found, _ = self.evaluate([row()], states=[
            {"item_id": EPIC, "system": "jira", "item_key": "RHOAIENG-1000",
             "repo": None, "status_category": "in_progress", "access": "ok",
             "title": "An invented epic", "url": None,
             "tracking_model": "jira-native", "assignee": "someone",
             "estimate": 3, "milestone_due": None, "content_hash": "sha256:a"},
            {"item_id": OTHER, "system": "jira", "item_key": "RHOAIENG-2000",
             "repo": None, "status_category": "done", "access": "ok",
             "title": "Another invented epic", "url": None,
             "tracking_model": "jira-native", "assignee": "someone",
             "estimate": 3, "milestone_due": None, "content_hash": "sha256:b"},
        ])
        self.assertEqual(found, [])

    def test_an_unreadable_blocker_is_reported_as_still_in_the_way(self):
        found, _ = self.evaluate([row(target_id=None,
                                      target_ref="jira:PLATFORM-901")])
        self.assertEqual(len(found), 1)
        self.assertIn("could not be read by this run", found[0].detail)
        # And it does not claim the thing in the way is unfinished. Nobody
        # looked at it.
        self.assertIn("may be blocked by", found[0].title)
        self.assertNotIn("is waiting on", found[0].title)

    def test_nothing_readable_is_unobservable_never_a_clean_zero(self):
        _, status = self.evaluate([], access="forbidden", states=[
            {"item_id": EPIC, "system": "jira", "item_key": "RHOAIENG-1000",
             "repo": None, "status_category": "unknown", "access": "forbidden",
             "title": None, "url": None, "tracking_model": "inaccessible",
             "assignee": None, "estimate": None, "milestone_due": None,
             "content_hash": "sha256:a"},
        ])
        self.assertEqual(status["status"], "unobservable")

    def test_a_variant_severity_must_name_a_real_severity(self):
        document = dict(self.ruleset.by_id("blocked-work-item").as_dict())
        document["predicate"] = {
            "name": "blocked-work-item",
            "params": {"severityByVariant": {"jira-text": "catastrophic"}}}
        with self.assertRaises(Exception) as caught:
            rules_mod.build([document])
        self.assertIn("severityByVariant", str(caught.exception))

    def test_a_variant_confidence_must_name_a_real_basis(self):
        document = dict(self.ruleset.by_id("blocked-work-item").as_dict())
        document["predicate"] = {
            "name": "blocked-work-item",
            "params": {"confidenceByVariant": {"jira-text": "high"}}}
        with self.assertRaises(Exception) as caught:
            rules_mod.build([document])
        self.assertIn("confidenceByVariant", str(caught.exception))


# --- the report -----------------------------------------------------------


class BlockerReportTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.config = cfg()
        self.store.register_release(self.config)
        deps = depend.DependencySet()
        deps.record(EPIC, OTHER, "blocked_by", "jira-issue-link",
                    target_id=OTHER, detail="Jira issue link: is blocked by")
        deps.record(EPIC, "jira:PLATFORM-901", "blocked_by", "jira-text",
                    detail="description: blocked on PLATFORM-901")
        self.store.record(collection(
            "run-1",
            nodes=[node(EPIC, kind="epic"), node(OTHER, kind="epic")],
            states={EPIC: state("in_progress", title="An invented epic"),
                    OTHER: state("todo", title="Another invented epic")},
            memberships=[membership(EPIC, commitment="committed"),
                         membership(OTHER, commitment="committed")],
            dependencies=deps,
            release=self.config.release_id))
        self.report = assemble_mod.build(self.store, self.config,
                                         run_id="run-1")
        self.rendered = assemble_mod.render_all(self.report)

    def test_the_note_names_declared_and_mentioned_separately(self):
        note = render_mod.blocker_note(self.report)
        self.assertIn("1 declared blocked via a link type", note)
        self.assertIn("1 mentioned as blocked in prose", note)
        for name in ("markdown", "html"):
            self.assertIn("What is blocked", self.rendered[name])

    def test_a_prose_blockage_is_labelled_as_a_mention_on_the_page(self):
        text = self.rendered["markdown"]
        self.assertIn("RHOAIENG-1000 is declared blocked by RHOAIENG-2000",
                      text)
        self.assertIn("RHOAIENG-1000 is mentioned as blocked by "
                      "jira:PLATFORM-901", text)

    def test_an_unresolved_target_says_so_rather_than_reading_as_fine(self):
        self.assertIn("unresolved — not collected by this run",
                      self.rendered["markdown"])

    def test_the_csv_carries_the_blockers_per_item(self):
        self.assertIn("blocked_by", self.rendered["csv"])
        self.assertIn(f"{OTHER};jira:PLATFORM-901", self.rendered["csv"])

    def test_the_json_carries_the_whole_structure(self):
        loaded = json.loads(self.rendered["json"])
        block = loaded["tally"]["blockers"]
        self.assertEqual(block["observed"], 2)
        self.assertEqual(block["byConfidence"],
                         {"high": 1, "medium": 0, "low": 1})

    def test_a_rendering_that_hides_a_blockage_fails_the_cross_check(self):
        broken = dict(self.rendered)
        entry, blocker = render_mod.blocked_entries(self.report)[0]
        broken["markdown"] = broken["markdown"].replace(
            render_mod.blocker_text(entry, blocker), "")
        problems = render_mod.cross_check(self.report, broken)
        self.assertTrue(any("drops the blockage" in problem
                            for problem in problems), problems)

    def test_a_rendering_that_drops_the_note_fails_the_cross_check(self):
        broken = dict(self.rendered)
        broken["html"] = broken["html"].replace(
            __import__("html").escape(render_mod.blocker_note(self.report)),
            "")
        problems = render_mod.cross_check(self.report, broken)
        self.assertTrue(any("declared blockages" in problem
                            for problem in problems), problems)

    def test_the_counts_reconcile(self):
        self.assertEqual(render_mod.cross_check(self.report, self.rendered),
                         [])


# --- end to end -----------------------------------------------------------


class CollectedBlockerTest(CollectorHarness, unittest.TestCase):
    """One collection over a synthetic world, through to stored dependencies.

    The extractors are tested above in isolation; this is the wiring — that
    the fields they need are actually requested, that the walk hands them
    over, and that what comes out the other side is one deduplicated set.
    """

    def world(self):
        epic = fakejira.issue(
            "RHOAIENG-1000", issuetype="Epic",
            description="Blocked on PLATFORM-901 until the registry lands.",
            issuelinks=[link("RHOAIENG-2000", "is blocked by", inward=True)])
        other = fakejira.issue("RHOAIENG-2000", issuetype="Epic")
        return {"search": {SEED_JQL: [epic]},
                "children": {"RHOAIENG-1000": [other]}}

    def test_a_description_is_requested_at_all(self):
        """Nothing downstream can work if the field is never asked for."""
        self.assertIn("description", traverse.jira_fields(cfg()))

    def test_a_configured_custom_field_is_requested_too(self):
        document = minimal_document()
        document["jira"]["fields"] = {"estimate": "customfield_10016"}
        config = config_mod.validate(document)
        self.assertIn("customfield_10016", traverse.jira_fields(config))

    def test_both_a_link_and_a_sentence_survive_one_collection(self):
        collected = self.collect(self.world())
        found = {(edge.target_ref, edge.provenance)
                 for edge in collected.dependencies}
        self.assertEqual(found, {
            ("jira:RHOAIENG-2000", "jira-issue-link"),
            ("jira:PLATFORM-901", "jira-text"),
        })

    def test_a_reference_inside_the_collection_resolves_and_one_does_not(self):
        collected = self.collect(self.world())
        resolved = {edge.target_ref: edge.target_id
                    for edge in collected.dependencies}
        self.assertEqual(resolved["jira:RHOAIENG-2000"], "jira:RHOAIENG-2000")
        self.assertIsNone(resolved["jira:PLATFORM-901"])


if __name__ == "__main__":
    unittest.main()
