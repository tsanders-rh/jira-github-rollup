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
- no estimates on half the scope, which is a planning-confidence finding and
  not a schedule risk.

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
from edi import collect, config as config_mod, report  # noqa: E402
from edi._jgr import util as _util  # noqa: E402
from edi.sources.github import GithubSource  # noqa: E402
from edi.sources.jira import JiraClient  # noqa: E402
from edi.store import Store  # noqa: E402
from test_edi_sources import FakeResult, RecordingGh  # noqa: E402

CONFIG = os.path.join(ROOT, "config", "releases", "example-3.7.json")
OUTPUT = os.path.join(ROOT, "examples", "edi-sample-report.md")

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


def world():
    return {
        "search": {
            SCOPE_JQL: [
                epic("RHOAIENG-1234", "Request routing and retries",
                     "In Progress", "indeterminate",
                     labels=["committed-3.7"]),
                epic("RHOAIENG-1240", "Token budget enforcement",
                     "In Progress", "indeterminate",
                     labels=["committed-3.7"], **{ESTIMATE: 13}),
                epic("RHOAIENG-1250", "Operator upgrade path", "Done", "done",
                     labels=["committed-3.7"], **{ESTIMATE: 8}),
                epic("RHOAIENG-1260", "Multi-tenant quota accounting",
                     labels=["stretch-3.7"]),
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
                story("RHOAIENG-1242", "Budget exceeded response", "Done",
                      "done", **{ESTIMATE: 3}),
                story("RHOAIENG-1243", "Admin override"),
            ],
            # Done epic whose last child is still open.
            "RHOAIENG-1250": [
                story("RHOAIENG-1251", "Upgrade e2e", "Done", "done",
                      **{ESTIMATE: 5}),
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


def main():
    config = config_mod.load(CONFIG)
    jira = JiraClient(base_url=config.jira_base_url, token="not-a-real-token",
                      transport=fakejira.transport(world()))
    github = GithubSource(config, gh=RecordingGh(github_responses()))

    collection = collect.Collector(config, jira=jira, github=github).run(
        run_id="run-20261219T090000Z-sample", now=COLLECTED_AT)
    # Pinned so regenerating the sample produces a diff only where the report
    # changed, rather than a new timestamp every time.
    collection.finished_at = _util.iso(COLLECTED_AT)

    with Store(":memory:") as store:
        store.register_release(config)
        store.record(collection)
        built = report.build(store, config, run_id=collection.run_id,
                             now=COLLECTED_AT + timedelta(minutes=2))

    text = report.render_all(built, ["markdown"])["markdown"]
    with open(OUTPUT, "w", encoding="utf-8") as handle:
        handle.write(PREAMBLE)
        handle.write(text)
    print(f"wrote {OUTPUT} ({collection.completeness}, "
          f"{len(built['items'])} items, {len(built['findings'])} findings)")


PREAMBLE = """<!--
Generated by `python3 tests/make_edi_sample.py` from a synthetic release.
Every key, org and name below is invented. Do not edit by hand; regenerate.
-->

"""


if __name__ == "__main__":
    main()
