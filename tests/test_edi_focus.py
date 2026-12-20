#!/usr/bin/env python3
"""The focus list: an ordering of findings, and the things that would make it
a score without anybody noticing.

Deliberately narrow. The focus list is a derived view, so most of what could
go wrong in it is already caught by `render.cross_check`, which runs on every
report before a byte is written. What is tested here is what that check
cannot see:

- **A band escalates, and severity still wins the tie.** The whole trade in
  ranking by band rather than by days.
- **A finding this run could not re-check does not escalate.** Without this,
  findings about items that left the release slowly take over the top.
- **An acknowledged finding leaves the list and is counted leaving it.**
  Silently dropping it would make the list shorter for no stated reason.
- **The tag comes from the rule**, with a default and a fallback for a rule
  somebody deleted.
- **A focus area that names no real finding fails the cross-check.**

Every fixture is synthetic.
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

from edi import config as config_mod, lifecycle, model  # noqa: E402
from edi._jgr import util as jgr_util  # noqa: E402
from edi.errors import ConfigError  # noqa: E402
from edi.report import assemble as assemble_mod  # noqa: E402
from edi.report import focus as focus_mod  # noqa: E402
from edi.report import render as render_mod  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_rules import built, rule  # noqa: E402
from test_edi_sources import minimal_document  # noqa: E402
from test_edi_store import collection, membership, node, state  # noqa: E402

RULE = "an-invented-rule"


def entry(finding_id="sha256:f1", rule_id=RULE, severity="medium", days=1,
          **overrides):
    """One finding as the report carries it, which is what `build` reads."""
    body = {
        "findingId": finding_id,
        "ruleId": rule_id,
        "category": "planning-gap",
        "severity": severity,
        "confidence": "high",
        "state": "open",
        "title": f"An invented finding ({finding_id})",
        "subject": "RHOAIENG-1234",
        "subjectUrl": None,
        "daysOpen": days,
        "detail": "What the collection saw.",
        "action": "Do the thing the finding describes.",
        "owner": "director@example.com",
    }
    body.update(overrides)
    return body


def ruleset(**overrides):
    return built(rule(**overrides))


def ids(block):
    return [area["findingId"] for area in block["areas"]]


# --- the ranking ----------------------------------------------------------


class RankingTest(unittest.TestCase):
    def build(self, found=(), carried=(), rules=None, limit=5):
        return focus_mod.build(list(found), list(carried),
                               rules or ruleset(), limit=limit)

    def test_a_band_of_age_lifts_a_finding_past_the_severity_below_it(self):
        block = self.build([entry("sha256:old", severity="medium", days=30),
                            entry("sha256:new", severity="high", days=0)])
        self.assertEqual(ids(block), ["sha256:old", "sha256:new"])

    def test_no_amount_of_age_lifts_it_past_two_severities(self):
        # The oldest medium there can be against a critical detected this
        # morning. The weights tie, and severity breaks the tie — which is
        # the ceiling the doubling exists to impose.
        block = self.build([entry("sha256:old", severity="medium", days=400),
                            entry("sha256:new", severity="critical", days=0)])
        self.assertEqual(ids(block), ["sha256:new", "sha256:old"])

    def test_an_unrecorded_duration_ranks_at_the_lowest_band(self):
        area = self.build([entry("sha256:f1", days=None)])["areas"][0]
        self.assertEqual(area["ageFactor"], focus_mod.UNKNOWN_AGE[0])
        self.assertEqual(area["ageBand"], "duration unknown")

    def test_a_finding_this_run_could_not_re_check_never_escalates(self):
        block = self.build(found=[entry("sha256:live", days=0)],
                           carried=[entry("sha256:parked", days=400)])
        parked = block["areas"][1]
        self.assertEqual(ids(block), ["sha256:live", "sha256:parked"],
                         "a live finding outranks a parked one of equal weight")
        self.assertEqual(parked["ageFactor"], focus_mod.PARKED_AGE[0])
        self.assertEqual(parked["daysOpen"], 400, "the duration is kept")
        self.assertFalse(parked["observable"])
        self.assertEqual(block["parked"], 1)

    def test_an_acknowledged_finding_leaves_the_list_and_is_counted(self):
        block = self.build(found=[entry("sha256:f1"),
                                  entry("sha256:f2", state="acknowledged")],
                           carried=[entry("sha256:f3", state="acknowledged")])
        self.assertEqual(ids(block), ["sha256:f1"])
        self.assertEqual(block["excluded"]["acknowledged"], 2)
        self.assertEqual(block["considered"], 1)

    def test_the_limit_truncates_the_list_and_not_what_was_ranked(self):
        found = [entry(f"sha256:f{index}") for index in range(8)]
        block = self.build(found, limit=3)
        self.assertEqual(block["listed"], 3)
        self.assertEqual(block["considered"], 8)
        self.assertEqual([area["rank"] for area in block["areas"]], [1, 2, 3])
        none = self.build(found, limit=0)
        self.assertEqual(none["areas"], [])
        self.assertEqual(none["considered"], 8, "zero listed is not zero ranked")

    def test_the_tag_is_the_rule_s_with_a_default_and_a_fallback(self):
        declared = self.build([entry()], rules=ruleset(attention="decision"))
        self.assertEqual(declared["areas"][0]["attention"], "decision")
        self.assertEqual(declared["byAttention"], {"decision": 1, "task": 0})

        omitted = self.build([entry()])
        self.assertEqual(omitted["areas"][0]["attention"],
                         model.DEFAULT_ATTENTION)

        # A rule the release deleted while its finding was still open. Nobody
        # can say which team owns a check that no longer exists.
        orphan = self.build([entry(rule_id="a-rule-somebody-removed")])
        self.assertEqual(orphan["areas"][0]["attention"],
                         focus_mod.ORPHANED_ATTENTION)

    def test_every_severity_has_a_weight_and_the_parked_state_still_exists(self):
        # Both constants are spelled out in `focus` rather than derived, so
        # a new severity or a renamed state would otherwise raise a KeyError
        # in front of a director rather than here.
        self.assertEqual(set(focus_mod.SEVERITY_WEIGHT), set(model.SEVERITIES))
        self.assertIn(focus_mod.ACKNOWLEDGED, model.FINDING_STATES)


# --- the rule field and the config field ----------------------------------


class DeclarationTest(unittest.TestCase):
    def test_a_misspelled_attention_is_refused_at_load_with_its_path(self):
        with self.assertRaises(ConfigError) as caught:
            built(rule(attention="urgent"))
        problem = caught.exception.problems[0]
        self.assertEqual(problem.path, "rules[0].attention")
        self.assertIn("decision", f"{problem.message} {problem.hint}")

    def test_retagging_a_rule_changes_the_rule_set_version(self):
        # Otherwise the lifecycle would not notice the redefinition, and the
        # findings already on the books would keep the old tag.
        self.assertNotEqual(ruleset(attention="decision").version,
                            ruleset(attention="task").version)

    def test_every_shipped_rule_declares_its_own_tag(self):
        path = os.path.join(ROOT, "edi", "rules", "default_rules.json")
        with open(path, "r", encoding="utf-8") as handle:
            shipped = json.load(handle)
        missing = [document["id"] for document in shipped
                   if document.get("attention") not in model.ATTENTION]
        self.assertEqual(missing, [], "a shipped rule is relying on the default")

    def test_the_focus_limit_comes_from_the_config_and_is_validated(self):
        default = config_mod.validate(minimal_document())
        self.assertEqual(default.focus_areas, focus_mod.DEFAULT_LIMIT)
        asked = config_mod.validate(
            minimal_document(reporting={"focusAreas": 3}))
        self.assertEqual(asked.focus_areas, 3)

        with self.assertRaises(ConfigError) as caught:
            config_mod.validate(minimal_document(reporting={"focusAreas": -1}))
        self.assertEqual(caught.exception.problems[0].path,
                         "reporting.focusAreas")


# --- what reaches the page ------------------------------------------------


class FocusReportTest(unittest.TestCase):
    """One release, two collections, so there is something parked to rank."""

    def setUp(self):
        self.config = config_mod.validate(minimal_document(
            ownership={"releaseOwner": "director@example.com"}))
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.register_release(self.config)

    def world(self, present=True):
        epic = "jira:RHOAIENG-1000"
        if not present:
            return {"nodes": [], "states": {}, "memberships": []}
        return {
            "nodes": [node(epic, kind="epic")],
            "states": {epic: state("in_progress",
                                   tracking_model="not-established",
                                   title="An invented epic")},
            "memberships": [membership(epic, commitment="committed")],
        }

    def record(self, run_id, started, completeness="complete", **kwargs):
        body = collection(run_id, completeness=completeness,
                          release=self.config.release_id, **kwargs)
        body.started_at = started
        body.finished_at = started
        self.store.record(body)
        run = self.store.run(run_id)
        lifecycle.advance(self.store, self.config, run,
                          now=jgr_util.parse_iso(started))
        return run

    def report(self):
        return assemble_mod.build(self.store, self.config)

    def test_the_section_is_rendered_in_both_prose_formats(self):
        self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        report = self.report()
        rendered = assemble_mod.render_all(report)

        self.assertTrue(report["focus"]["areas"], "the fixture found nothing")
        note = render_mod.focus_note(report)
        for name in ("markdown", "html"):
            self.assertIn("Where to look first", rendered[name])
        self.assertIn(note, rendered["markdown"])
        line = render_mod.focus_text(report["focus"]["areas"][0])
        self.assertIn(f"1. {line}", rendered["markdown"])
        self.assertIn("<ol>", rendered["html"])

    def test_a_parked_finding_is_still_on_the_list(self):
        self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        self.record("run-2", "2026-12-08T09:00:00Z", completeness="partial",
                    **self.world(present=False))

        report = self.report()
        carried = {held["findingId"] for held in report["lifecycle"]["carried"]}
        self.assertTrue(carried)
        listed = {area["findingId"] for area in report["focus"]["areas"]
                  if not area["observable"]}
        self.assertTrue(listed & carried,
                        "a problem nobody could look at is still a problem")
        assemble_mod.render_all(report)

    def test_a_dropped_focus_line_fails_the_cross_check(self):
        self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        report = self.report()
        rendered = dict(assemble_mod.render_all(report))
        line = render_mod.focus_text(report["focus"]["areas"][0])
        rendered["markdown"] = rendered["markdown"].replace(line, "")
        self.assertTrue(render_mod.cross_check(report, rendered))

    def test_a_focus_area_naming_no_real_finding_fails_the_cross_check(self):
        self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        report = self.report()
        invented = dict(report["focus"]["areas"][0],
                        findingId="sha256:nothing-detected-this")
        report["focus"]["areas"][0] = invented
        problems = render_mod.cross_check(report, assemble_mod.render_all(
            self.report()))
        self.assertTrue(any("neither the findings nor the carried list"
                            in problem for problem in problems), problems)

    def test_the_json_ordering_must_match_the_structure(self):
        self.record("run-1", "2026-12-01T09:00:00Z", **self.world())
        report = self.report()
        rendered = dict(assemble_mod.render_all(report))
        loaded = json.loads(rendered["json"])
        loaded["focus"]["areas"].reverse()
        rendered["json"] = json.dumps(loaded)
        problems = render_mod.cross_check(report, rendered)
        self.assertTrue(any("ranks the focus areas differently" in problem
                            for problem in problems), problems)

    def test_each_of_the_three_nothings_says_something_different(self):
        ranked = {"focus": {"considered": 4, "listed": 0,
                            "excluded": {"acknowledged": 0}}}
        acknowledged = {"focus": {"considered": 0, "listed": 0,
                                  "excluded": {"acknowledged": 3}}}
        clean = {"focus": {"considered": 0, "listed": 0,
                           "excluded": {"acknowledged": 0}}}
        said = [render_mod.focus_empty(block) for block
                in (ranked, acknowledged, clean)]
        self.assertEqual(len(set(said)), 3)
        self.assertIn("asks for no focus areas", said[0])
        self.assertIn("does not close it", said[1])
        self.assertIn("No finding is open", said[2])


if __name__ == "__main__":
    unittest.main()
