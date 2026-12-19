"""Read-only Jira REST client.

This is the one place in the repository that holds a Jira credential, and the
reason the `nothing in scripts/ can reach Jira` convention was revised: a
scheduled collection has no MCP session, and the platform must not require
Claude Code to run. The decision is recorded in `docs/poc-plan.md`.

Three guarantees, each tested rather than asserted:

1. **Every request is a GET.** `_get` is the only method that touches the
   transport and it hardcodes the verb. There is no parameter that changes it.
   A call to anything resembling a write raises `WriteAttemptError` before a
   socket is opened.
2. **The credential never leaves this module.** It is read from the
   environment or a referenced file, attached to one header, and is excluded
   from `__repr__`, from every error message, and from everything cached.
3. **The transport is substitutable.** `JiraClient(transport=...)` takes any
   callable, so the whole test suite runs offline and no test needs a token.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from ..errors import TransportError, WriteAttemptError

#: Anything that is not a read. Checked by name so that a future refactor that
#: reaches for one of these fails loudly at the call site rather than depending
#: on Jira to refuse.
_FORBIDDEN_VERBS = ("post", "put", "patch", "delete", "create", "update",
                    "edit", "transition", "comment", "assign", "delete_issue")

DEFAULT_TIMEOUT = 60
DEFAULT_PAGE_SIZE = 100

#: Hard ceiling on pagination. Reaching it is reported as truncation rather
#: than returned as a complete result — a silently short answer is worse than
#: a short answer that says so.
MAX_PAGES = 200


class JiraResult:
    """The outcome of one read.

    `ok` is not a boolean over "did we get data"; `access` carries *why* a read
    failed, because `forbidden` and `missing` mean entirely different things to
    a delivery report. A 403 on an epic is a visibility gap to fix; a 404 is an
    item that is not there.
    """

    __slots__ = ("ok", "data", "access", "detail", "truncated")

    def __init__(self, ok, data=None, access="ok", detail=None, truncated=False):
        self.ok = ok
        self.data = data
        self.access = access
        self.detail = detail
        self.truncated = truncated

    def __bool__(self):
        return self.ok


def _credential():
    """Resolve the API token from the environment, never from the repository.

    `JIRA_API_TOKEN_FILE` is preferred: a path keeps the secret out of the
    process environment, where it would be visible to anything that can read
    `/proc` or a crash dump.
    """
    path = os.environ.get("JIRA_API_TOKEN_FILE")
    if path:
        try:
            with open(os.path.expanduser(path), "r", encoding="utf-8") as handle:
                token = handle.read().strip()
        except OSError as exc:
            # The path is safe to name; the contents are not.
            raise TransportError(
                f"JIRA_API_TOKEN_FILE points at {path!r} which could not be read: "
                f"{exc.strerror or exc}"
            )
        if token:
            return token
    return os.environ.get("JIRA_API_TOKEN") or None


class JiraClient:
    """GET-only Jira Cloud REST client.

    `transport` is a callable taking `(url, headers, timeout)` and returning
    `(status, body_text)`. Supplying one is how every test avoids the network;
    the default opens a real connection.
    """

    def __init__(self, base_url=None, email=None, token=None, transport=None,
                 timeout=DEFAULT_TIMEOUT, page_size=DEFAULT_PAGE_SIZE):
        self.base_url = (base_url or os.environ.get("JIRA_BASE_URL") or "").rstrip("/")
        self.email = email or os.environ.get("JIRA_EMAIL")
        self._token = token if token is not None else _credential()
        self._transport = transport or _urllib_transport
        self.timeout = timeout
        self.page_size = page_size
        self.requests_used = 0

    def __repr__(self):
        # No credential, no email. This object ends up in tracebacks.
        return f"<JiraClient base_url={self.base_url!r} requests_used={self.requests_used}>"

    @property
    def configured(self):
        """Whether a live read could even be attempted.

        Checked before collection so the run records `not-configured` as a gap
        rather than emitting a wall of identical auth failures.
        """
        return bool(self.base_url and self._token)

    # --- the only transport path -----------------------------------------

    def _headers(self):
        headers = {"Accept": "application/json", "User-Agent": "edi/0.1 (read-only)"}
        if not self._token:
            return headers
        if self.email:
            raw = f"{self.email}:{self._token}".encode("utf-8")
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
        else:
            headers["Authorization"] = "Bearer " + self._token
        return headers

    def _get(self, path, params=None):
        """The single point at which this package talks to Jira. GET only."""
        if not self.base_url:
            return JiraResult(False, access="error", detail="no Jira base URL configured")
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        self.requests_used += 1
        try:
            status, body = self._transport(url, self._headers(), self.timeout)
        except TransportError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport failures are data
            return JiraResult(False, access="error", detail=_scrub(str(exc)))
        return self._interpret(status, body)

    def _interpret(self, status, body):
        if status == 200:
            if not (body or "").strip():
                return JiraResult(True, data=None)
            try:
                return JiraResult(True, data=json.loads(body))
            except ValueError:
                return JiraResult(False, access="error", detail="response was not JSON")
        if status in (401, 403):
            # 401 is a credential problem and 403 a permission problem, but
            # from the report's point of view both are "we were not allowed to
            # look", which is never the same as "there is nothing there".
            return JiraResult(False, access="forbidden", detail=f"HTTP {status}")
        if status == 404:
            return JiraResult(False, access="missing", detail="HTTP 404")
        if status == 429:
            return JiraResult(False, access="error", detail="HTTP 429 rate limited")
        return JiraResult(False, access="error", detail=f"HTTP {status}")

    # --- read verbs -------------------------------------------------------

    def issue(self, key, fields=None, expand=None):
        params = {}
        if fields:
            params["fields"] = ",".join(fields)
        if expand:
            params["expand"] = ",".join(expand)
        return self._get(f"/rest/api/3/issue/{urllib.parse.quote(key)}", params or None)

    def search(self, jql, fields=None, limit=None):
        """Run a JQL search to completion, or report that it stopped early.

        Jira Cloud's newer `/search/jql` endpoint is token-paginated. The loop
        stops on `isLast`, on an absent token, on the caller's limit, or on
        `MAX_PAGES` — and only the first of those is a complete answer.
        """
        issues = []
        token = None
        pages = 0
        while True:
            params = {"jql": jql, "maxResults": self.page_size}
            if fields:
                params["fields"] = ",".join(fields)
            if token:
                params["nextPageToken"] = token
            result = self._get("/rest/api/3/search/jql", params)
            if not result.ok:
                if issues:
                    # Partial data is still data, but it must not look whole.
                    return JiraResult(True, data=issues, access=result.access,
                                      detail=result.detail, truncated=True)
                return result
            payload = result.data or {}
            issues.extend(payload.get("issues") or [])
            pages += 1
            if limit is not None and len(issues) >= limit:
                return JiraResult(True, data=issues[:limit],
                                  truncated=len(issues) > limit)
            token = payload.get("nextPageToken")
            if payload.get("isLast") or not token:
                return JiraResult(True, data=issues)
            if pages >= MAX_PAGES:
                return JiraResult(True, data=issues, truncated=True,
                                  detail=f"stopped after {MAX_PAGES} pages")

    def remote_links(self, key):
        return self._get(f"/rest/api/3/issue/{urllib.parse.quote(key)}/remotelink")

    def changelog(self, key, start_at=0):
        return self._get(
            f"/rest/api/3/issue/{urllib.parse.quote(key)}/changelog",
            {"startAt": start_at, "maxResults": self.page_size},
        )

    def fields(self):
        """Field metadata, for resolving a configured custom-field name."""
        return self._get("/rest/api/3/field")

    # --- the write guard --------------------------------------------------

    def __getattr__(self, name):
        """Fail loudly on any attempt to reach a mutating verb.

        Without this, `client.create_issue(...)` would raise a plain
        `AttributeError` — indistinguishable from a typo, and easy to "fix" by
        adding the method. This makes the absence deliberate and legible.
        """
        lowered = name.lower()
        if any(verb in lowered for verb in _FORBIDDEN_VERBS):
            raise WriteAttemptError(
                f"JiraClient has no {name!r} and will not grow one: EDI is "
                "read-only against Jira. The skill's approved comment workflow "
                "lives in jgr/ and is not reachable from here."
            )
        raise AttributeError(name)


def _urllib_transport(url, headers, timeout):
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - the status is what matters
            pass
        return exc.code, body
    except urllib.error.URLError as exc:
        raise TransportError(f"could not reach Jira: {_scrub(str(exc.reason))}")


def _scrub(text):
    """Keep anything token-shaped out of an error message.

    Errors end up in logs and in the gap table on a report. A URL that carried
    a query-string credential would otherwise be written to disk.
    """
    if not text:
        return text
    cleaned = str(text)
    for marker in ("token=", "api_key=", "Authorization", "Basic ", "Bearer "):
        index = cleaned.find(marker)
        if index >= 0:
            cleaned = cleaned[:index] + "[redacted]"
    return cleaned
