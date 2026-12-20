#!/usr/bin/env python3
"""Regenerate `examples/edi-sample-report.md` from a synthetic release.

Not a test — a generator, run by hand when the report format changes:

    python3 tests/make_edi_sample.py

The world below is invented and deliberately mixed, because a sample where
everything read cleanly would demonstrate none of the behaviour that matters.
It contains, on purpose:

- an epic whose implementation lives entirely in Jira and has no GitHub link
  (reported as an unassessable dimension, not as a gap);
- an epic mapped to a GitHub epic by the committed `mappings[]` entry;
- an epic whose child query is refused, so its tracking model is `unknown` and
  its upstream dimension is `unobservable` rather than a gap;
- a done epic with one unfinished child, which is execution, not a gap;
- an epic with neither a link nor any observable execution, which is the one
  case that *is* a planning gap;
- one child closed in the done category with no resolution recorded, beside
  others that carry one, so the report shows `completed` and
  `no-reason-recorded` as the different claims they are;
- no estimates on half the scope, which is a planning-confidence finding and
  not a schedule risk;
- one blockage declared with a Jira link type and one merely written in a
  description, so the report can be checked for the distinction between
  *declared blocked* and *mentioned as blocked* — and the second of the two
  points at an issue this collection never read, which is reported as an
  unresolved target rather than dropped.

Two collections are made, a day apart, so the change section has a real
baseline instead of the first-collection message. `rewind()` lists the
differences; the one worth looking at is the epic that was in scope yesterday
and was not observed today, which the partial run reports as not assessed
rather than as scope retired.

Everything here uses placeholder orgs and `RHOAIENG-1234`-style keys, per
CLAUDE.md. Nothing is read from a real Jira or GitHub.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

HERE =os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for path in (ROOT, HERE):
    if path not in sys.path:
        sys.path.insert(0, path)

import fakejira  # noqa: E402
from edi import collect, config as config_mod, lifecycle, report  # noqa: E402
from edi._jgr import util as _util  # noqa: E402
from edi.sources.github import GithubSource  # noqa: E402
from edi.sources.jira import JiraClient  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_sources import FakeResult, RecordingGh  # noqa: E402

CONFIG = os.path.join(ROOT, "config", "releases", "example-3.7.json")
OUTPUT = os.path.join(ROOT, "examples", "edi-sample-report.md")
BRIEFING = os.path.join(ROOT, "examples", "edi-sample-briefing.md")

SCOPE_JQL = 'project = RHOAIENG AND fixVersion = "Example Product 3.7"'
DEPENDENCY_JQL = "project = PLATFORM AND labels = example-3.7-dependency"

ESTIMATE = "customfield_12310243"

#: A fixed clock, so the only thing that moves between regenerations is the
#: report itself. The report is rendered two minutes after the collection, so
#: freshness reads `fresh` against the configured 36h threshold.
COLLECTED_AT = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)


def epic(key, summary, status="To Do", category="new", **extra):
    return fakejira.issue(key, summary=summary, status=status,
                          category=category, issuetype="Epic", **extra)


def story(key, summary, status="To Do", category="new", **extra):
    return fakejira.issue(key, summary=summary, status=status,
                          category=category, **extra)


def blocked_by(key):
    """A Jira link somebody chose the type of: a declared dependency."""
    return {"type": {"name": "Blocks", "inward": "is blocked by",
                     "outward": "blocks"},
            "inwardIssue": {"key": key}}


def world():
    return {
        "search": {
            SCOPE_JQL: [
                epic("RHOAIENG-1234", "Request routing and retries",
                     "In Progress", "indeterminate",
                     labels=["committed-3.7"]),
                # A declared blocker: somebody chose the link type, and the
                # thing it points at is in this release's scope.
                epic("RHOAIENG-1240", "Token budget enforcement",
                     "In Progress", "indeterminate",
                     labels=["committed-3.7"], **{ESTIMATE: 13},
                     issuelinks=[blocked_by("PLATFORM-900")]),
                epic("RHOAIENG-1250", "Operator upgrade path", "Done", "done",
                     resolution="Done", labels=["committed-3.7"],
                     **{ESTIMATE: 8}),
                # A blockage nobody declared, written in a description, on
                # something outside the collection. Low confidence, target
                # unresolved, and kept rather than dropped.
                epic("RHOAIENG-1260", "Multi-tenant quota accounting",
                     labels=["stretch-3.7"],
                     description="Blocked on PLATFORM-999 until the broker "
                                 "exposes a quota API."),
                epic("RHOAIENG-1270", "Audit log export", labels=["stretch-3.7"]),
            ],
            DEPENDENCY_JQL: [
                epic("PLATFORM-900", "Shared identity broker rollout",
                     "In Progress", "indeterminate"),
            ],
        },
        "children": {
            # Tracked in Jira, no GitHub link. Not deficient.
            "RHOAIENG-1240": [
                story("RHOAIENG-1241", "Per-tenant counters", "In Progress",
                      "indeterminate", **{ESTIMATE: 5}),
                # Closed in the done category with no resolution set, which is
                # a real Jira shape and is not evidence that it was delivered.
                story("RHOAIENG-1242", "Budget exceeded response", "Done",
                      "done", **{ESTIMATE: 3}),  # no resolution, on purpose
                story("RHOAIENG-1243", "Admin override"),
            ],
            # Done epic whose last child is still open.
            "RHOAIENG-1250": [
                story("RHOAIENG-1251", "Upgrade e2e", "Done", "done",
                      resolution="Done", **{ESTIMATE: 5}),
                story("RHOAIENG-1252", "Rollback runbook"),
            ],
            # Nothing anywhere: the one real planning gap.
            "RHOAIENG-1270": [],
            "PLATFORM-900": [
                story("PLATFORM-901", "Broker client library", "In Progress",
                      "indeterminate"),
            ],
        },
        # The 3.7 planning assertion in `mappings[]` covers RHOAIENG-1234, so
        # it needs no remote link. This one has a real link in Jira.
        "remoteLinks": {
            "RHOAIENG-1240": [],
        },
        # Read the epic, refused its children: `unknown`, not `not-established`.
        "forbiddenChildren": ["RHOAIENG-1260"],
        "fields": [{"id": ESTIMATE, "name": "Story Points"}],
    }


def rewind(state):
    """Yesterday's view of the same release.

    Written as reversals of `world()` rather than as a second world, so the
    two days cannot drift in ways nobody intended. Every line below is one
    change the report's `What changed` section then reports.
    """
    found = {item["key"]: item
             for group in (list(state["search"].values())
                           + list(state["children"].values()))
             for item in group}

    def was(key, status, category, resolution=None):
        fields = found[key]["fields"]
        fields["status"] = {"name": status, "statusCategory": {"key": category}}
        fields["resolution"] = {"name": resolution} if resolution else None

    was("RHOAIENG-1234", "To Do", "new")                   # -> status-changed
    was("RHOAIENG-1250", "In Progress", "indeterminate")   # -> status-changed
    was("RHOAIENG-1242", "In Progress", "indeterminate")   # -> status-changed
    # A retitle: counted, and not material by default.
    found["RHOAIENG-1252"]["fields"]["summary"] = "Rollback doc"

    # Not there yesterday, so today it is `added` — which a diff cannot tell
    # apart from work that was merely not visible before, and does not try to.
    state["children"]["RHOAIENG-1240"] = [
        item for item in state["children"]["RHOAIENG-1240"]
        if item["key"] != "RHOAIENG-1243"]

    # In scope yesterday and not observed today. Today's run is partial, so
    # this is the case the sample exists to show: not assessed, not removed.
    state["search"][SCOPE_JQL].append(
        epic("RHOAIENG-1280", "Offline bundle export", "In Progress",
             "indeterminate", labels=["committed-3.7"]))
    state["children"]["RHOAIENG-1280"] = []
    return state


def github_responses():
    return {
        ("issue_view", "example-org/gateway", "412"): FakeResult(True, {
            "number": 412, "title": "Request routing and retries",
            "state": "open", "url": "https://github.com/example-org/gateway/issues/412",
            "assignees": [{"login": "alice"}],
        }),
        ("sub_issues", "example-org/gateway", "412"):
            FakeResult(True, [{"number": 418}]),
        ("issue_view", "example-org/gateway", "418"): FakeResult(True, {
            "number": 418, "title": "Retry budget per upstream",
            "state": "closed", "stateReason": "completed",
            "url": "https://github.com/example-org/gateway/issues/418",
        }),
        ("sub_issues", "example-org/gateway", "418"): FakeResult(True, []),
        ("timeline", "example-org/gateway", "412"): FakeResult(True, []),
        ("timeline", "example-org/gateway", "418"): FakeResult(True, []),
    }


def collected(config, state, run_id, when):
    """One run over one day's view of the world, with its clock pinned.

    Pinned so regenerating the sample produces a diff only where the report
    changed, rather than a new timestamp every time.
    """
    jira = JiraClient(base_url=config.jira_base_url, token="not-a-real-token",
                      transport=fakejira.transport(state))
    github = GithubSource(config, gh=RecordingGh(github_responses()))
    collection = collect.Collector(config, jira=jira, github=github).run(
        run_id=run_id, now=when)
    collection.finished_at = _util.iso(when)
    return collection


def main():
    config = config_mod.load(CONFIG)
    yesterday = collected(config, rewind(world()),
                          "run-20261218T090000Z-sample",
                          COLLECTED_AT - timedelta(days=1))
    collection = collected(config, world(), "run-20261219T090000Z-sample",
                           COLLECTED_AT)

    with Store(":memory:") as store:
        store.register_release(config)
        # Both runs go through the lifecycle, in order and each with its own
        # clock, because that is what `edi collect` does. A sample built
        # without it would show every finding's duration as unknown and
        # illustrate the degraded path rather than the normal one.
        for body, when in ((yesterday, COLLECTED_AT - timedelta(days=1)),
                           (collection, COLLECTED_AT)):
            store.record(body)
            lifecycle.advance(store, config, store.run(body.run_id), now=when)
        built = report.build(store, config, run_id=collection.run_id,
                             now=COLLECTED_AT + timedelta(minutes=2))

    text = report.render_all(built, ["markdown"])["markdown"]
    with open(OUTPUT, "w", encoding="utf-8") as handle:
        handle.write(PREAMBLE)
        handle.write(text)
    print(f"wrote {OUTPUT} ({collection.completeness}, "
          f"{len(built['items'])} items, {len(built['findings'])} findings)")

    # The same run, briefed. Written from the same report structure the file
    # above was rendered from, so the two samples cannot disagree about a
    # number any more than the two artifacts can in a real run.
    brief = report.briefing.build(built)
    with open(BRIEFING, "w", encoding="utf-8") as handle:
        handle.write(BRIEFING_PREAMBLE)
        handle.write(report.briefing.render_all(brief, ["markdown"])["markdown"])
    print(f"wrote {BRIEFING} ({len(brief['summary']['claims'])} claims, "
          f"{brief['summary']['words']} words)")


PREAMBLE = """<!--
Generated by `python3 tests/make_edi_sample.py` from a synthetic release.
Every key, org and name below is invented. Do not edit by hand; regenerate.
-->

"""

BRIEFING_PREAMBLE = """<!--
Generated by `python3 tests/make_edi_sample.py`, from the same synthetic run
as edi-sample-report.md. Every key, org and name below is invented. Do not
edit by hand; regenerate.
-->

"""


if __name__ == "__main__":
    main()
