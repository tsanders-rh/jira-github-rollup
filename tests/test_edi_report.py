#!/usr/bin/env python3
"""Tests for the report: one tally, four renderings, and what they refuse to say.

The assertions worth having here are the ones that protect a reading rather
than a feature. A report that renders an unreadable epic as `0 done` is not
slightly wrong — it is a management decision made on invented data. So:

- nothing unobservable renders as `0`, as absent, or as green;
- a missing GitHub mapping is not a defect where Jira-native execution is
  visible, and is a gap only where nothing is executing anywhere;
- the collection block appears in all four formats and is never empty;
- progress, risk and data confidence stay three sections, with no score.

Every fixture is synthetic.
"""

from __future__ import annotations

import csv
import html
import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from edi import config as config_mod, relate  # noqa: E402
from edi._jgr import util as jgr_util  # noqa: E402
from edi.report import assemble as assemble_mod  # noqa: E402
from edi.report import findings as findings_mod  # noqa: E402
from edi.report import render as render_mod  # noqa: E402
from edi.report import tally as tally_mod  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_sources import minimal_document  # noqa: E402
from test_edi_store import collection, membership, node, state  # noqa: E402


def cfg(**overrides):
    return config_mod.validate(minimal_document(**overrides))


def epic(item_id, **overrides):
    return node(item_id, kind="epic", **overrides)


class ReportTest(unittest.TestCase):
    """A store with one recorded run, shaped to exercise every branch."""

    def setUp(self):
        self.config = cfg(ownership={"releaseOwner": "director@example.com"})
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.register_release(self.config)

    def record(self, **kwargs):
        kwargs.setdefault("release", self.config.release_id)
        self.store.record(collection("run-1", **kwargs))

    def build(self, **kwargs):
        return assemble_mod.build(self.store, self.config, **kwargs)

    def rendered(self, report=None):
        return assemble_mod.render_all(report or self.build())


# --- the tally ------------------------------------------------------------


class TallyTest(ReportTest):
    def test_unknown_is_a_bucket_and_not_folded_into_todo(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000"),
                   node("jira:RHOAIENG-1001", access="forbidden")],
            states={"jira:RHOAIENG-1000": state("todo"),
                    "jira:RHOAIENG-1001": state("unknown",
                                                tracking_model="inaccessible")},
            memberships=[membership("jira:RHOAIENG-1000"),
                         membership("jira:RHOAIENG-1001")],
        )
        progress = self.build()["tally"]["progress"]
        self.assertEqual(progress["byStatus"]["todo"], 1)
        self.assertEqual(progress["byStatus"]["unknown"], 1)
        self.assertEqual(progress["unobservable"], 1)

    def test_a_percentage_is_taken_over_what_was_observable(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000"), node("jira:RHOAIENG-1001"),
                   node("jira:RHOAIENG-1002", access="forbidden")],
            states={"jira:RHOAIENG-1000": state("done"),
                    "jira:RHOAIENG-1001": state("todo"),
                    "jira:RHOAIENG-1002": state("unknown",
                                                tracking_model="inaccessible")},
            memberships=[membership(f"jira:RHOAIENG-100{n}") for n in (0, 1, 2)],
        )
        ratio = self.build()["tally"]["progress"]["doneOfObservable"]
        self.assertEqual(ratio["state"], "observed")
        self.assertEqual((ratio["numerator"], ratio["denominator"]), (1, 2))
        self.assertEqual(ratio["pct"], 50.0)
        # The denominator and the methodology travel with the number.
        self.assertEqual(render_mod.ratio_text(ratio), "1/2 (50%, count-based)")

    def test_a_ratio_with_no_observable_denominator_is_unknown_not_zero(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000", access="forbidden")],
            states={"jira:RHOAIENG-1000": state("unknown",
                                                tracking_model="inaccessible")},
            memberships=[membership("jira:RHOAIENG-1000")],
        )
        ratio = self.build()["tally"]["progress"]["doneOfObservable"]
        self.assertEqual(ratio["state"], "unknown")
        self.assertIsNone(ratio["pct"])
        self.assertIn("unknown", render_mod.ratio_text(ratio))
        self.assertNotIn("0%", render_mod.ratio_text(ratio))

    def test_an_empty_release_is_not_applicable_and_not_unknown(self):
        # Two different empties. Nothing to count is `N/A`; something to count
        # that could not be read is `unknown`. A reader who cannot tell them
        # apart cannot tell an empty release from a failed collection.
        self.record(nodes=[node("jira:RHOAIENG-1000")],
                    states={"jira:RHOAIENG-1000": state("done")},
                    memberships=[])
        ratio = self.build()["tally"]["progress"]["doneOfObservable"]
        self.assertEqual(ratio["state"], "na")
        self.assertIn("no items in direct scope", ratio["reason"])
        self.assertIn("N/A", render_mod.ratio_text(ratio))

    def test_contributing_work_is_counted_apart_from_direct_scope(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000"), node("jira:RHOAIENG-1001"),
                   node("jira:RHOAIENG-1002")],
            states={f"jira:RHOAIENG-100{n}": state("done") for n in (0, 1, 2)},
            memberships=[membership("jira:RHOAIENG-1000"),
                         membership("jira:RHOAIENG-1001", role="contributing",
                                    provenance="parent-of-member")],
        )
        scope = self.build()["tally"]["scope"]
        self.assertEqual(scope["direct"], 1)
        self.assertEqual(scope["contributing"], 1)
        self.assertEqual(scope["unattributed"], 1)
        self.assertEqual(scope["total"], 3)
        # The headline is direct scope only, not everything the walk touched.
        self.assertEqual(self.build()["tally"]["progress"]["total"], 1)

    def test_an_item_holding_two_roles_counts_once_in_direct_scope(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000")],
            states={"jira:RHOAIENG-1000": state("todo")},
            memberships=[membership("jira:RHOAIENG-1000"),
                         membership("jira:RHOAIENG-1000", role="shared",
                                    provenance="config")],
        )
        scope = self.build()["tally"]["scope"]
        self.assertEqual((scope["direct"], scope["contributing"]), (1, 0))

    def test_being_in_the_release_is_not_being_committed_to(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000")],
            states={"jira:RHOAIENG-1000": state("todo")},
            memberships=[membership("jira:RHOAIENG-1000")],
        )
        commitment = self.build()["tally"]["scope"]["byCommitment"]
        self.assertEqual(commitment["unknown"], 1)
        self.assertEqual(commitment["committed"], 0)

    def test_estimate_coverage_excludes_items_nobody_could_read(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000"), node("jira:RHOAIENG-1001"),
                   node("jira:RHOAIENG-1002", access="forbidden")],
            states={"jira:RHOAIENG-1000": state("todo", estimate=3.0),
                    "jira:RHOAIENG-1001": state("todo"),
                    "jira:RHOAIENG-1002": state("unknown",
                                                tracking_model="inaccessible")},
            memberships=[membership(f"jira:RHOAIENG-100{n}") for n in (0, 1, 2)],
        )
        estimation = self.build()["tally"]["estimation"]
        self.assertEqual(estimation["withEstimate"], 1)
        self.assertEqual(estimation["withoutEstimate"], 1)
        self.assertEqual(estimation["unobservable"], 1)
        self.assertEqual(estimation["coverage"]["denominator"], 2)


# --- traceability ---------------------------------------------------------


class UpstreamStatusTest(unittest.TestCase):
    """The Q1 correction, asserted directly: no link is not automatically a fault."""

    def row(self, **overrides):
        base = {"item_id": "jira:RHOAIENG-1000", "access": "ok",
                "tracking_model": "jira-native"}
        base.update(overrides)
        return base

    def test_a_link_that_was_followed_is_mapped(self):
        self.assertEqual(
            tally_mod.upstream_status(self.row(), {"jira:RHOAIENG-1000"}),
            "mapped")

    def test_no_link_but_visible_jira_execution_is_unassessable_not_a_gap(self):
        self.assertEqual(tally_mod.upstream_status(self.row(), set()),
                         "unassessable")

    def test_no_link_and_nothing_executing_anywhere_is_a_gap(self):
        self.assertEqual(
            tally_mod.upstream_status(
                self.row(tracking_model="not-established"), set()),
            "gap")

    def test_an_unreadable_item_is_unobservable_not_a_gap(self):
        for overrides in ({"access": "forbidden"},
                          {"tracking_model": "inaccessible"},
                          {"tracking_model": "unknown"}):
            self.assertEqual(
                tally_mod.upstream_status(self.row(**overrides), set()),
                "unobservable", overrides)

    def test_an_edge_observed_absent_does_not_count_as_a_mapping(self):
        relationships = [{"source_id": "jira:RHOAIENG-1000",
                          "kind": "upstream_mapping", "state": "absent"},
                         {"source_id": "jira:RHOAIENG-1001",
                          "kind": "upstream_mapping", "state": "unobservable"}]
        self.assertEqual(tally_mod.mapped_ids(relationships), set())


# --- findings -------------------------------------------------------------


class FindingShapeTest(unittest.TestCase):
    def test_a_finding_with_no_provenance_cannot_be_constructed(self):
        for provenance in (None, "", "   "):
            with self.assertRaises(ValueError, msg=repr(provenance)):
                findings_mod.Finding("potential-risk", "high", "high", "t",
                                     "d", provenance, "a")

    def test_a_finding_with_no_action_cannot_be_constructed(self):
        for action in (None, "", "   "):
            with self.assertRaises(ValueError, msg=repr(action)):
                findings_mod.Finding("potential-risk", "high", "high", "t",
                                     "d", "p", action)

    def test_a_risk_category_is_allowed_once_it_states_its_evidence(self):
        finding = findings_mod.Finding("confirmed-risk", "high", "high", "t",
                                       "d", "p", "a")
        self.assertEqual(finding.as_dict()["category"], "confirmed-risk")

    def test_rewording_a_finding_does_not_change_its_identity(self):
        def made(title):
            return findings_mod.Finding(
                "potential-risk", "high", "high", title, "d", "p", "a",
                subject_id="jira:RHOAIENG-1000", rule_id="stale-open-item")

        self.assertEqual(made("one wording").finding_id,
                         made("another wording entirely").finding_id)

    def test_one_rule_reporting_two_variants_produces_two_identities(self):
        def made(variant):
            return findings_mod.Finding(
                "data-quality", "high", "high", "t", "d", "p", "a",
                rule_id="collection-gaps", variant=variant)

        self.assertNotEqual(made("forbidden").finding_id,
                            made("rate-limited").finding_id)

    def test_an_unowned_action_names_the_configuration_to_fix(self):
        finding = findings_mod.Finding("planning-gap", "low", "high", "t", "d",
                                       "p", "a")
        self.assertEqual(finding.as_dict()["owner"], findings_mod.UNASSIGNED)
        self.assertIn("ownership", finding.as_dict()["owner"])


class FindingsTest(ReportTest):
    def findings(self):
        return self.build()["findings"]

    def categories(self):
        return {finding["category"] for finding in self.findings()}

    def titled(self, fragment):
        return [finding for finding in self.findings()
                if fragment in finding["title"]]

    def test_every_finding_carries_subject_provenance_confidence_and_an_action(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000"),
                   node("jira:RHOAIENG-1001", access="forbidden")],
            states={"jira:RHOAIENG-1000": state(
                        "todo", tracking_model="not-established",
                        url="https://example.atlassian.net/browse/RHOAIENG-1000"),
                    "jira:RHOAIENG-1001": state("unknown",
                                                tracking_model="inaccessible")},
            memberships=[membership("jira:RHOAIENG-1000", commitment="committed"),
                         membership("jira:RHOAIENG-1001")],
            gaps=[{"reason": "forbidden", "subject": "jira:RHOAIENG-1001",
                   "detail": "403"}],
            completeness="partial",
        )
        found = self.findings()
        self.assertTrue(found)
        for finding in found:
            self.assertIn(finding["category"], ("planning-gap", "data-quality"))
            self.assertTrue(finding["provenance"])
            self.assertIn(finding["confidence"], ("high", "medium", "low"))
            self.assertTrue(finding["action"])
            self.assertTrue(finding["owner"])
            self.assertEqual(finding["state"], "open")

    def test_the_six_minimum_detections_all_fire(self):
        edges = relate.RelationshipSet()
        edges.record("jira:RHOAIENG-1000", "jira:RHOAIENG-1004", "parent",
                     "jira-parent")
        self.record(
            nodes=[epic("jira:RHOAIENG-1000"),          # done over a live child
                   node("jira:RHOAIENG-1001"),          # committed, unowned
                   epic("jira:RHOAIENG-1002"),          # no link, nothing moving
                   node("jira:RHOAIENG-1003"),          # tracking undetermined
                   node("jira:RHOAIENG-1004"),          # the live child
                   node("jira:RHOAIENG-1005", access="forbidden")],
            states={
                "jira:RHOAIENG-1000": state("done"),
                "jira:RHOAIENG-1001": state("todo"),
                "jira:RHOAIENG-1002": state("todo",
                                            tracking_model="not-established"),
                "jira:RHOAIENG-1003": state("todo", tracking_model="unknown"),
                "jira:RHOAIENG-1004": state("in_progress"),
                "jira:RHOAIENG-1005": state("unknown",
                                            tracking_model="inaccessible"),
            },
            edges=edges,
            memberships=[membership("jira:RHOAIENG-1000"),
                         membership("jira:RHOAIENG-1001",
                                    commitment="committed"),
                         membership("jira:RHOAIENG-1002"),
                         membership("jira:RHOAIENG-1003"),
                         membership("jira:RHOAIENG-1004",
                                    role="contributing",
                                    provenance="parent-of-member"),
                         membership("jira:RHOAIENG-1005")],
            gaps=[{"reason": "forbidden", "subject": "jira:RHOAIENG-1005",
                   "detail": "403"}],
            completeness="partial",
        )
        self.assertTrue(self.titled("is done while"))             # contradiction
        self.assertTrue(self.titled("have no owner"))             # unowned
        self.assertTrue(self.titled("no upstream mapping"))       # mapping gap
        self.assertTrue(self.titled("carry no estimate"))         # estimation
        self.assertTrue(self.titled("undetermined tracking"))     # tracking
        self.assertTrue(self.titled("could not be read"))         # inaccessible
        self.assertTrue(self.titled("collection gap"))

    def test_a_missing_mapping_is_not_a_finding_where_jira_execution_is_visible(self):
        self.record(
            nodes=[epic("jira:RHOAIENG-1000")],
            states={"jira:RHOAIENG-1000": state("in_progress",
                                                tracking_model="jira-native")},
            memberships=[membership("jira:RHOAIENG-1000")],
        )
        self.assertEqual(self.titled("no upstream mapping"), [])
        traceability = self.build()["tally"]["traceability"]
        self.assertEqual(traceability["unassessable"], 1)
        self.assertEqual(traceability["gap"], 0)

    def test_a_missing_mapping_with_nothing_executing_is_reported_as_a_gap(self):
        self.record(
            nodes=[epic("jira:RHOAIENG-1000")],
            states={"jira:RHOAIENG-1000": state("todo",
                                                tracking_model="not-established")},
            memberships=[membership("jira:RHOAIENG-1000")],
        )
        found = self.titled("no upstream mapping")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["category"], "planning-gap")
        # And it still refuses to assert that the work has not started.
        self.assertIn("not a claim", found[0]["detail"])

    def test_missing_estimates_are_planning_confidence_and_not_schedule_risk(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000")],
            states={"jira:RHOAIENG-1000": state("todo")},
            memberships=[membership("jira:RHOAIENG-1000")],
        )
        found = self.titled("carry no estimate")[0]
        self.assertEqual(found["category"], "planning-gap")
        self.assertEqual(found["severity"], "low")
        text = (found["detail"] + found["title"]).lower()
        for word in ("risk", "slip", "late", "forecast", "delay"):
            if word == "risk":
                self.assertIn("not evidence of schedule risk", found["detail"])
                continue
            self.assertNotIn(word, text)

    def test_an_unreadable_item_is_not_reported_as_an_ownership_failure(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000", access="forbidden")],
            states={"jira:RHOAIENG-1000": state("unknown",
                                                tracking_model="inaccessible")},
            memberships=[membership("jira:RHOAIENG-1000",
                                    commitment="committed")],
            completeness="partial",
        )
        self.assertEqual(self.titled("have no owner"), [])
        self.assertTrue(self.titled("could not be read"))

    def test_a_parent_done_over_a_descoped_child_is_not_a_contradiction(self):
        edges = relate.RelationshipSet()
        edges.record("jira:RHOAIENG-1000", "jira:RHOAIENG-1001", "parent",
                     "jira-parent")
        self.record(
            nodes=[epic("jira:RHOAIENG-1000"), node("jira:RHOAIENG-1001")],
            states={"jira:RHOAIENG-1000": state("done"),
                    "jira:RHOAIENG-1001": state("not_planned")},
            edges=edges,
            memberships=[membership("jira:RHOAIENG-1000")],
        )
        self.assertEqual(self.titled("is done while"), [])

    def test_an_item_owner_from_the_config_overrides_the_release_owner(self):
        self.config = cfg(ownership={
            "releaseOwner": "director@example.com",
            "items": {"jira:RHOAIENG-1000": "lead@example.com"}})
        self.record(
            nodes=[epic("jira:RHOAIENG-1000")],
            states={"jira:RHOAIENG-1000": state("todo",
                                                tracking_model="not-established")},
            memberships=[membership("jira:RHOAIENG-1000")],
        )
        self.assertEqual(self.titled("no upstream mapping")[0]["owner"],
                         "lead@example.com")


# --- rendering ------------------------------------------------------------


class RenderTest(ReportTest):
    def populate(self, **overrides):
        base = dict(
            nodes=[epic("jira:RHOAIENG-1000"), node("jira:RHOAIENG-1001"),
                   node("jira:RHOAIENG-1002", access="forbidden")],
            states={"jira:RHOAIENG-1000": state("done"),
                    "jira:RHOAIENG-1001": state("in_progress"),
                    "jira:RHOAIENG-1002": state("unknown",
                                                tracking_model="inaccessible")},
            memberships=[membership(f"jira:RHOAIENG-100{n}") for n in (0, 1, 2)],
            gaps=[{"reason": "forbidden", "subject": "jira:RHOAIENG-1002",
                   "detail": "403"}],
            completeness="partial",
        )
        base.update(overrides)
        self.record(**base)

    def test_four_formats_come_out_of_one_tally(self):
        self.populate()
        rendered = self.rendered()
        self.assertEqual(set(rendered), {"markdown", "html", "json", "csv"})
        for text in rendered.values():
            self.assertTrue(text.strip())

    def test_the_cross_check_catches_a_rendering_that_disagrees(self):
        self.populate()
        report = self.build()
        rendered = self.rendered(report)
        rendered["markdown"] = rendered["markdown"].replace(
            tally_mod.counts_row(report["tally"]["progress"]), "| 9 | 9 | 9 | 9 | 9 |")
        problems = render_mod.cross_check(report, rendered)
        self.assertTrue(any("counts row" in problem for problem in problems))

    def test_the_cross_check_catches_a_report_that_cannot_add_up(self):
        self.populate()
        report = self.build()
        report["tally"]["progress"]["byStatus"]["done"] += 1
        problems = render_mod.cross_check(report, self.rendered())
        self.assertTrue(any("do not sum" in problem for problem in problems))

    def test_a_disagreement_raises_rather_than_writing_three_good_files(self):
        self.populate()
        report = self.build()
        report["tally"]["scope"]["direct"] = 99
        with self.assertRaises(assemble_mod.ReportError):
            assemble_mod.render_all(report)

    def test_every_format_names_the_run(self):
        self.populate()
        for name, text in self.rendered().items():
            self.assertIn("run-1", text, name)

    def test_the_risk_section_says_how_many_rules_could_fire(self):
        self.populate()
        report = self.build()
        note = render_mod.risk_note(report)
        rendered = self.rendered()
        self.assertIn(note, rendered["markdown"])
        self.assertIn(html.escape(note), rendered["html"])
        self.assertIn("A rule that could not run is not a rule that passed.",
                      note)

    def test_a_rule_that_could_not_run_is_named_in_every_prose_format(self):
        self.populate()
        report = self.build()
        unrun = render_mod.unrun_rules(report)
        self.assertTrue(unrun, "the sample should exercise at least one")
        rendered = self.rendered()
        for entry in unrun:
            line = render_mod.rule_status_text(entry)
            self.assertIn(line, rendered["markdown"], entry["id"])
            self.assertIn(html.escape(line), rendered["html"], entry["id"])

    def test_progress_risk_and_confidence_are_three_sections(self):
        self.populate()
        markdown = self.rendered()["markdown"]
        for heading in ("## 1. Observable progress", "## 2. Delivery risk",
                        "## 3. Data confidence"):
            self.assertIn(heading, markdown)

    def test_there_is_no_composite_score_anywhere(self):
        self.populate()
        for name, text in self.rendered().items():
            lowered = text.lower()
            for banned in ("health score", "overall score", "composite",
                           "readiness score", "confidence score"):
                self.assertNotIn(banned, lowered, f"{name}: {banned}")

    def test_an_unreadable_item_renders_its_access_state_not_a_blank(self):
        self.populate()
        rows = list(csv.DictReader(io.StringIO(self.rendered()["csv"])))
        unreadable = [row for row in rows
                      if row["item_id"] == "jira:RHOAIENG-1002"][0]
        self.assertEqual(unreadable["access"], "forbidden")
        self.assertEqual(unreadable["status_category"], "unknown")
        self.assertNotEqual(unreadable["tracking_model"], "")

    def test_a_null_cell_renders_as_unknown_rather_than_empty(self):
        self.populate()
        rows = list(csv.DictReader(io.StringIO(self.rendered()["csv"])))
        self.assertTrue(all(row["estimate"] == "unknown" for row in rows))

    def test_the_csv_carries_the_collection_block_on_every_row(self):
        self.populate()
        rows = list(csv.DictReader(io.StringIO(self.rendered()["csv"])))
        self.assertEqual(len(rows), 3)
        for row in rows:
            for column in render_mod.CSV_RUN_COLUMNS:
                self.assertTrue(row[column], column)

    def test_a_release_with_nothing_observed_is_not_an_empty_csv(self):
        self.record(nodes=[], states={}, memberships=[], completeness="failed")
        rows = list(csv.DictReader(io.StringIO(self.rendered()["csv"])))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["item_id"], "(no items observed)")
        self.assertEqual(rows[0]["completeness"], "failed")

    def test_the_json_is_the_whole_structure_and_parses(self):
        self.populate()
        loaded = json.loads(self.rendered()["json"])
        self.assertEqual(loaded["collection"]["runId"], "run-1")
        self.assertEqual(loaded["tally"]["progress"]["byStatus"]["unknown"], 1)
        self.assertIn("findings", loaded)

    def test_the_html_marks_the_unknown_column_rather_than_colouring_it_green(self):
        self.populate()
        html = self.rendered()["html"]
        self.assertIn('class="unknown"', html)
        self.assertNotIn("green", html.lower())

    def test_html_escapes_text_that_came_from_jira(self):
        # Issue summaries are untrusted input, not markup.
        self.populate(states={
            "jira:RHOAIENG-1000": state(
                "todo", tracking_model="not-established",
                title="<script>alert('x')</script>"),
            "jira:RHOAIENG-1001": state("in_progress"),
            "jira:RHOAIENG-1002": state("unknown",
                                        tracking_model="inaccessible")})
        html = self.rendered()["html"]
        self.assertNotIn("<script>", html)

    def test_a_pipe_in_a_title_does_not_break_the_markdown_table(self):
        self.populate(states={
            "jira:RHOAIENG-1000": state("todo",
                                        tracking_model="not-established",
                                        title="Gateway | routing"),
            "jira:RHOAIENG-1001": state("in_progress"),
            "jira:RHOAIENG-1002": state("unknown",
                                        tracking_model="inaccessible")})
        self.assertNotIn("| Gateway | routing |", self.rendered()["markdown"])


# --- the collection block (P0-9) ------------------------------------------


class CollectionBlockTest(ReportTest):
    def complete(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000")],
            states={"jira:RHOAIENG-1000": state("done")},
            memberships=[membership("jira:RHOAIENG-1000")],
        )

    def test_every_format_carries_the_block_even_on_a_clean_run(self):
        self.complete()
        report = self.build()
        rendered = assemble_mod.render_all(report)
        block = report["collection"]
        self.assertEqual(block["completeness"], "complete")
        for name, text in rendered.items():
            self.assertIn(block["collectedAt"], text, name)
            self.assertIn(block["runId"], text, name)
            self.assertIn(block["configVersion"], text, name)
            self.assertIn("complete", text, name)

    def test_the_block_reports_observed_unreachable_gaps_and_requests(self):
        self.record(
            nodes=[node("jira:RHOAIENG-1000"),
                   node("jira:RHOAIENG-1001", access="missing")],
            states={"jira:RHOAIENG-1000": state("todo"),
                    "jira:RHOAIENG-1001": state("unknown",
                                                tracking_model="inaccessible")},
            memberships=[membership("jira:RHOAIENG-1000")],
            gaps=[{"reason": "missing", "subject": "jira:RHOAIENG-1001",
                   "detail": "404"}],
            completeness="partial",
        )
        block = self.build()["collection"]
        self.assertEqual(block["itemsObserved"], 1)
        self.assertEqual(block["itemsUnreachable"], 1)
        self.assertEqual(block["gapsByReason"], {"missing": 1})
        self.assertEqual(block["completeness"], "partial")
        self.assertIn("jira", block["requests"])

    def test_an_old_run_is_reported_stale_against_the_configured_threshold(self):
        self.config = cfg(reporting={"stalenessHours": 12})
        self.complete()
        later = jgr_util.parse_iso("2026-12-21T09:00:00Z")
        freshness = self.build(now=later)["tally"]["freshness"]
        self.assertEqual(freshness["state"], "stale")
        self.assertEqual(freshness["thresholdHours"], 12)
        self.assertIn("stale", render_mod.freshness_text(freshness))

    def test_a_recent_run_is_fresh(self):
        self.complete()
        soon = jgr_util.parse_iso("2026-12-19T10:00:00Z")
        self.assertEqual(self.build(now=soon)["tally"]["freshness"]["state"],
                         "fresh")

    def test_a_run_with_no_timestamp_is_unknown_rather_than_current(self):
        freshness = tally_mod.freshness({"finished_at": None,
                                         "started_at": None}, self.config)
        self.assertEqual(freshness["state"], "unknown")
        self.assertIn("unknown", render_mod.freshness_text(freshness))

    def test_an_empty_database_refuses_to_report_rather_than_reporting_zero(self):
        with self.assertRaises(assemble_mod.ReportError) as caught:
            self.build()
        self.assertIn("edi collect", str(caught.exception))

    def test_the_report_defaults_to_the_most_recent_run(self):
        self.complete()
        second = collection("run-2", nodes=[node("jira:RHOAIENG-1000")],
                            states={"jira:RHOAIENG-1000": state("done")},
                            memberships=[membership("jira:RHOAIENG-1000")],
                            release=self.config.release_id)
        second.started_at = "2026-12-20T09:00:00Z"
        second.finished_at = "2026-12-20T09:01:00Z"
        self.store.record(second)
        self.assertEqual(self.build()["collection"]["runId"], "run-2")

    def test_an_older_run_can_still_be_reported_by_id(self):
        self.complete()
        self.assertEqual(self.build(run_id="run-1")["collection"]["runId"],
                         "run-1")


# --- writing --------------------------------------------------------------


class WriteTest(ReportTest):
    def setUp(self):
        super().setUp()
        import tempfile

        self.folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.folder,
                        ignore_errors=True)
        self.record(nodes=[node("jira:RHOAIENG-1000")],
                    states={"jira:RHOAIENG-1000": state("done")},
                    memberships=[membership("jira:RHOAIENG-1000")])

    def test_all_four_formats_are_written_with_owner_only_permissions(self):
        written = assemble_mod.write(self.build(), self.folder)
        self.assertEqual(set(written), {"markdown", "html", "json", "csv"})
        for path in written.values():
            self.assertTrue(os.path.exists(path))
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.folder).st_mode & 0o077, 0)

    def test_a_subset_can_be_written_but_all_four_are_still_cross_checked(self):
        written = assemble_mod.write(self.build(), self.folder,
                                  formats=["markdown"])
        self.assertEqual(set(written), {"markdown"})
        self.assertEqual(sorted(os.listdir(self.folder)), ["run-1.md"])

    def test_an_unknown_format_is_refused_by_name(self):
        with self.assertRaises(assemble_mod.ReportError) as caught:
            assemble_mod.render_all(self.build(), ["powerpoint"])
        self.assertIn("powerpoint", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
