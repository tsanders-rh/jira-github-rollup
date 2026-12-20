#!/usr/bin/env python3
"""A stand-in for the Jira REST API, driven by a synthetic world dict.

`JiraClient` takes its transport as a callable, so unlike `gh` there is no
subprocess to fake — this is a `(url, headers, timeout) -> (status, body)`
function over an in-memory world. Every committed fixture here is invented:
`example.atlassian.net`, `RHOAIENG-…` keys, placeholder orgs.

The world is a dict of:

    issues      {"RHOAIENG-1234": {...issue JSON...}}
    search      {"<jql>": [issue, issue, ...]}      -- paginated by the client
    children    {"RHOAIENG-1234": [issue, ...]}     -- answers `parent = "..."`
    forbiddenChildren ["RHOAIENG-1234"]             -- 403 on the child query
    forbiddenSearch ["project = NOPE"]              -- 403 on that JQL
    remoteLinks {"RHOAIENG-1234": [...]}
    forbiddenRemoteLinks ["RHOAIENG-1234"]          -- 403 on the link read only
    changelog   {"RHOAIENG-1234": {...}}
    fields      [{"id": "customfield_12310243", "name": "Story Points"}]
    forbidden   ["RHOAIENG-1235"]                   -- 403
    missing     ["RHOAIENG-1236"]                   -- 404
    rateLimited ["RHOAIENG-1237"]                   -- 429
    boom        ["RHOAIENG-1238"]                   -- transport raises

`pageSize` in the world overrides how many search results one page returns, so
a test can force the token-pagination path without a hundred fixtures.
"""

from __future__ import annotations

import json
import re
import urllib.parse

#: The child query `edi.traverse` builds. Matched so a world can describe a
#: tree in `children` instead of one JQL string per parent.
PARENT_JQL = re.compile(r'^parent = "([^"]+)"')


def issue(key, summary="An invented issue", status="To Do",
          category="new", issuetype="Story", resolution=None, **extra):
    """A minimal issue shaped like the subset of fields EDI reads.

    `resolution` is left null unless a test asks for one, because a Jira
    issue in the done category with no resolution recorded is a real shape
    and the rollup reports it apart from a completed one.
    """
    fields = {
        "summary": summary,
        "status": {"name": status, "statusCategory": {"key": category}},
        "issuetype": {"name": issuetype},
        "resolution": {"name": resolution} if resolution else None,
        "assignee": None,
        "priority": {"name": "Normal"},
        "fixVersions": [],
        "labels": [],
        "updated": "2026-12-18T09:00:00.000+0000",
        "created": "2026-11-01T09:00:00.000+0000",
    }
    fields.update(extra)
    return {"key": key, "id": str(abs(hash(key)) % 100000), "fields": fields}


class Calls(list):
    """The URLs the client asked for, in order. Assertions read this."""

    def paths(self):
        return [urllib.parse.urlsplit(url).path for url in self]

    def params(self, index=0):
        query = urllib.parse.urlsplit(self[index]).query
        return dict(urllib.parse.parse_qsl(query))


def transport(world, calls=None):
    """Build a transport callable over `world`."""
    calls = calls if calls is not None else Calls()
    page_size = world.get("pageSize", 100)

    def _key_from(path, marker):
        rest = path.split(marker, 1)[1]
        return urllib.parse.unquote(rest.split("/", 1)[0])

    def _status_for(key):
        if key in world.get("forbidden", []):
            return 403
        if key in world.get("missing", []):
            return 404
        if key in world.get("rateLimited", []):
            return 429
        return None

    def _transport(url, headers, timeout):
        calls.append(url)
        split = urllib.parse.urlsplit(url)
        path, query = split.path, dict(urllib.parse.parse_qsl(split.query))

        if path == "/rest/api/3/field":
            return 200, json.dumps(world.get("fields", []))

        if path == "/rest/api/3/search/jql":
            jql = query.get("jql", "")
            if jql in world.get("forbiddenSearch", []):
                return 403, json.dumps({"errorMessages": ["HTTP 403"]})
            parent = PARENT_JQL.match(jql)
            if parent and jql not in world.get("search", {}):
                # The walk's child query, answered from `children` so a test
                # describes a tree rather than a list of JQL strings.
                key = parent.group(1)
                if key in world.get("forbiddenChildren", []):
                    return 403, json.dumps({"errorMessages": ["HTTP 403"]})
                matches = list(world.get("children", {}).get(key, []))
            else:
                matches = list(world.get("search", {}).get(jql, []))
            start = int(query.get("nextPageToken") or 0)
            page = matches[start:start + page_size]
            nxt = start + page_size
            is_last = nxt >= len(matches)
            body = {"issues": page, "isLast": is_last}
            if not is_last:
                body["nextPageToken"] = str(nxt)
            return 200, json.dumps(body)

        if "/issue/" in path:
            key = _key_from(path, "/issue/")
            if key in world.get("boom", []):
                raise OSError("connection reset by peer")
            bad = _status_for(key)
            if bad:
                return bad, json.dumps({"errorMessages": [f"HTTP {bad}"]})
            if path.endswith("/remotelink"):
                # Refused separately from the issue itself: the case where we
                # can read an epic but cannot tell whether it is linked.
                if key in world.get("forbiddenRemoteLinks", []):
                    return 403, json.dumps({"errorMessages": ["HTTP 403"]})
                return 200, json.dumps(world.get("remoteLinks", {}).get(key, []))
            if path.endswith("/changelog"):
                return 200, json.dumps(
                    world.get("changelog", {}).get(key, {"values": [], "isLast": True})
                )
            found = world.get("issues", {}).get(key)
            if found is None:
                return 404, json.dumps({"errorMessages": ["Issue does not exist"]})
            return 200, json.dumps(found)

        return 404, json.dumps({"errorMessages": [f"no fake route for {path}"]})

    _transport.calls = calls
    return _transport
