#!/usr/bin/env python3
"""The daily briefing: six sections, a word budget, and four formats that
cannot disagree.

The briefing is a projection of the report, so most of what could be wrong
with its numbers is already wrong in the report and already caught there.
What is tested here is what only the briefing can get wrong:

- **The sections are the six, in the one order.** A reader who learns where
  the blockers are should find them in the same place tomorrow.
- **A section is never silently empty.** Lines, or a sentence saying why not.
- **The summary obeys its budget and names what it dropped**, rather than
  truncating a claim or quietly shortening itself.
- **A claim with no source in the report is refused at build time**, not
  printed.
- **A day when nothing material changed still gets a briefing that says so.**
- **The four renderings carry the same text**, and the check notices when one
  of them does not.

Every fixture is synthetic.
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from edi import config as config_mod, lifecycle, model  # noqa: E402
from edi._jgr import util as jgr_util  # noqa: E402
from edi.report import ReportError  # noqa: E402
from edi.report import assemble as assemble_mod  # noqa: E402
from edi.report import briefing as briefing_mod  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_sources import minimal_document  # noqa: E402
from test_edi_store import collection, membership, node, state  # noqa: E402

EPIC = "jira:RHOAIENG-1000"
OTHER = "jira:RHOAIENG-1001"


class BriefingTest(unittest.TestCase):
    """One synthetic release, collected once or twice."""

    def setUp(self):
        self.config = config_mod.validate(minimal_document(
            ownership={"releaseOwner": "director@example.com"}))
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.register_release(self.config)

    def world(self, status="in_progress"):
        return {
            "nodes": [node(EPIC, kind="epic"), node(OTHER, kind="epic")],
            "states": {
                EPIC: state(status, tracking_model="not-established",
                            title="An invented epic"),
                OTHER: state("todo", tracking_model="jira-native",
                             title="Another invented epic"),
            },
            "memberships": [membership(EPIC, commitment="committed"),
                            membership(OTHER, commitment="committed")],
        }

    def record(self, run_id, started, **kwargs):
        kwargs.setdefault("completeness", "complete")
        body = collection(run_id, release=self.config.release_id,
                          **dict(self.world(), **kwargs))
        body.started_at = started
        body.finished_at = started
        self.store.record(body)
        run = self.store.run(run_id)
        lifecycle.advance(self.store, self.config, run,
                          now=jgr_util.parse_iso(started))
        return run

    def report(self, **kwargs):
        return assemble_mod.build(self.store, self.config, **kwargs)

    def brief(self, **kwargs):
        return briefing_mod.build(self.report(**kwargs))

    def two_runs(self):
        self.record("run-1", "2026-12-01T09:00:00Z")
        self.record("run-2", "2026-12-08T09:00:00Z")

    def texts(self, brief):
        out = [claim["text"] for claim in brief["summary"]["claims"]]
        for section in brief["sections"]:
            out.append(section["note"])
            out.extend(entry["text"] for entry in section["lines"])
            if section["empty"]:
                out.append(section["empty"])
        return out

    # --- the shape ---------------------------------------------------------

    def test_the_six_sections_are_present_in_one_fixed_order(self):
        self.two_runs()
        brief = self.brief()
        self.assertEqual([section["key"] for section in brief["sections"]],
                         [key for key, _ in briefing_mod.SECTIONS])
        self.assertEqual(len(brief["sections"]), 6)

    def test_a_section_has_lines_or_a_sentence_saying_why_it_has_none(self):
        self.two_runs()
        for section in self.brief()["sections"]:
            self.assertNotEqual(bool(section["lines"]), bool(section["empty"]),
                                f"{section['key']} is both or neither")
            self.assertTrue(section["note"], f"{section['key']} has no note")

    def test_a_section_with_nothing_to_say_is_a_build_error_not_a_blank(self):
        with self.assertRaises(ReportError) as caught:
            briefing_mod._section("invented", "An invented section", "A note.")
        self.assertIn("says nothing about why", str(caught.exception))

    # --- the summary -------------------------------------------------------

    def test_the_summary_names_a_source_for_every_claim(self):
        self.two_runs()
        report = self.report()
        brief = briefing_mod.build(report)
        self.assertTrue(brief["summary"]["claims"])
        for claim in brief["summary"]["claims"]:
            # The same resolution `build` performs, asserted here so a claim
            # cannot be added later with a path nobody checks.
            self.assertIsNotNone(briefing_mod._at(report, claim["source"]))

    def test_a_claim_whose_source_is_missing_is_refused_at_build(self):
        self.two_runs()
        report = self.report()
        del report["tally"]["blockers"]
        with self.assertRaises(ReportError) as caught:
            briefing_mod.build(report)
        self.assertIn("tally.blockers", str(caught.exception))
        self.assertIn("not a claim", str(caught.exception))

    def test_the_summary_stops_at_its_budget_and_names_what_it_dropped(self):
        self.two_runs()
        with mock.patch.object(briefing_mod, "SUMMARY_WORDS", 25):
            brief = self.brief()
            rendered = briefing_mod.render_all(brief)
        summary = brief["summary"]
        self.assertTrue(summary["omitted"], "the budget cut nothing")
        self.assertLessEqual(summary["words"], 25)
        self.assertEqual(summary["words"],
                         sum(len(claim["text"].split())
                             for claim in summary["claims"]))
        for dropped in summary["omitted"]:
            self.assertIn(dropped["key"], summary["note"])
            self.assertIn(dropped["key"], rendered["markdown"])

    def test_no_claim_is_truncated_to_fit(self):
        self.two_runs()
        with mock.patch.object(briefing_mod, "SUMMARY_WORDS", 1):
            brief = self.brief()
        # One whole claim, over budget, rather than a fragment of one. A
        # sentence cut in half is a number cut in half.
        self.assertEqual(len(brief["summary"]["claims"]), 1)
        self.assertTrue(brief["summary"]["claims"][0]["text"].endswith("."))
        briefing_mod.render_all(brief)

    # --- what it says about change ----------------------------------------

    def test_a_day_when_nothing_material_changed_still_says_so(self):
        self.two_runs()
        brief = self.brief()
        section = [block for block in brief["sections"]
                   if block["key"] == "change"][0]
        texts = " ".join(entry["text"] for entry in section["lines"])
        self.assertIn("Nothing material changed", texts)
        claim = [entry for entry in brief["summary"]["claims"]
                 if entry["key"] == "change"][0]
        self.assertIn("Nothing material changed", claim["text"])

    def test_a_first_run_says_nothing_is_compared_rather_than_nothing_moved(self):
        self.record("run-1", "2026-12-01T09:00:00Z")
        brief = self.brief()
        section = [block for block in brief["sections"]
                   if block["key"] == "change"][0]
        self.assertEqual(section["lines"], [])
        self.assertIn("not a quiet day", section["empty"])
        claim = [entry for entry in brief["summary"]["claims"]
                 if entry["key"] == "change"][0]
        self.assertIn("no baseline", claim["text"])

    def test_a_material_change_reaches_the_briefing(self):
        self.record("run-1", "2026-12-01T09:00:00Z")
        self.record("run-2", "2026-12-08T09:00:00Z",
                    **{"states": dict(self.world()["states"],
                                      **{EPIC: state(
                                          "done",
                                          tracking_model="not-established",
                                          title="An invented epic")})})
        brief = self.brief()
        section = [block for block in brief["sections"]
                   if block["key"] == "change"][0]
        texts = " ".join(entry["text"] for entry in section["lines"])
        self.assertIn("status-changed", texts)
        self.assertIn("RHOAIENG-1000", texts)

    # --- the four formats --------------------------------------------------

    def test_every_line_reaches_both_prose_formats(self):
        self.two_runs()
        brief = self.brief()
        rendered = briefing_mod.render_all(brief)
        for text in self.texts(brief):
            self.assertIn(text, rendered["markdown"])
        self.assertIn("<h2>1. What the data shows</h2>", rendered["html"])

    def test_a_dropped_line_fails_the_cross_check(self):
        self.two_runs()
        brief = self.brief()
        rendered = dict(briefing_mod.render_all(brief))
        line = brief["sections"][0]["lines"][0]["text"]
        rendered["markdown"] = rendered["markdown"].replace(line, "")
        problems = briefing_mod.cross_check(brief, rendered)
        self.assertTrue(any("does not carry" in problem
                            for problem in problems), problems)

    def test_a_reordered_section_fails_the_cross_check(self):
        self.two_runs()
        brief = self.brief()
        rendered = briefing_mod.render_all(brief)
        brief["sections"].reverse()
        problems = briefing_mod.cross_check(brief, rendered)
        self.assertTrue(any("not the fixed" in problem
                            for problem in problems), problems)

    def test_the_csv_carries_one_row_per_line_of_prose(self):
        self.two_runs()
        brief = self.brief()
        rendered = briefing_mod.render_all(brief)
        rows = list(csv.DictReader(io.StringIO(rendered["csv"])))
        self.assertEqual(len(rows), len(briefing_mod.csv_rows(brief)))
        self.assertEqual({row["run_id"] for row in rows}, {"run-2"})
        self.assertEqual([row["text"] for row in rows][:1],
                         [brief["summary"]["claims"][0]["text"]])
        sections = {row["section"] for row in rows}
        for key, _ in briefing_mod.SECTIONS:
            self.assertIn(key, sections)

    def test_a_csv_that_lost_a_row_fails_the_cross_check(self):
        self.two_runs()
        brief = self.brief()
        rendered = dict(briefing_mod.render_all(brief))
        kept = rendered["csv"].splitlines(keepends=True)
        rendered["csv"] = "".join(kept[:-1])
        problems = briefing_mod.cross_check(brief, rendered)
        self.assertTrue(any("row(s)" in problem for problem in problems),
                        problems)

    def test_the_json_must_be_the_structure_the_others_came_from(self):
        self.two_runs()
        brief = self.brief()
        rendered = dict(briefing_mod.render_all(brief))
        loaded = json.loads(rendered["json"])
        loaded["summary"]["claims"] = []
        rendered["json"] = json.dumps(loaded)
        problems = briefing_mod.cross_check(brief, rendered)
        self.assertTrue(any("not the structure" in problem
                            for problem in problems), problems)

    def test_there_is_no_composite_score_in_any_format(self):
        self.two_runs()
        rendered = briefing_mod.render_all(self.brief())
        for name, text in rendered.items():
            lowered = text.lower()
            for banned in ("health score", "overall score", "composite",
                           "readiness score", "confidence score"):
                self.assertNotIn(banned, lowered, f"{name}: {banned}")

    def test_an_unknown_format_is_refused_before_anything_renders(self):
        self.two_runs()
        with self.assertRaises(ReportError) as caught:
            briefing_mod.render_all(self.brief(), ["pdf"])
        self.assertIn("pdf", str(caught.exception))

    # --- on disk -----------------------------------------------------------

    def test_the_files_are_written_0600_under_a_0700_directory(self):
        self.two_runs()
        folder = os.path.join(tempfile.mkdtemp(), "briefings")
        self.addCleanup(shutil.rmtree, os.path.dirname(folder),
                        ignore_errors=True)
        written = briefing_mod.write(self.brief(), folder)
        self.assertEqual(sorted(written), ["csv", "html", "json", "markdown"])
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        for path in written.values():
            self.assertTrue(path.endswith(".md") or "-briefing." in path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_the_briefing_never_reaches_jira(self):
        # The skill's comment path was approved separately; nothing in `edi`
        # may reach it, and the briefing is the artifact somebody would most
        # plausibly want posted.
        source = os.path.join(ROOT, "edi", "report", "briefing.py")
        with open(source, "r", encoding="utf-8") as handle:
            text = handle.read().lower()
        for banned in ("addorEditJiraIssueComment".lower(), "jira_comment",
                       "post(", "requests.", "urlopen"):
            self.assertNotIn(banned, text)

    def test_the_focus_claim_is_the_report_s_own_counts(self):
        # Spelled out rather than tagged — "need a decision", "work a team
        # already owns" — but the numbers are read from the report's focus
        # block and not recounted here.
        self.two_runs()
        report = self.report()
        claim = [entry for entry in briefing_mod.build(report)["summary"]["claims"]
                 if entry["key"] == "focus"][0]
        tagged = report["focus"]["byAttention"]
        self.assertEqual(set(tagged), set(model.ATTENTION))
        self.assertIn(f"{tagged['decision']} need a decision", claim["text"])
        self.assertIn(f"{tagged['task']} are work a team already owns",
                      claim["text"])


if __name__ == "__main__":
    unittest.main()
