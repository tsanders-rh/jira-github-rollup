"""GitHub adapter over the skill's existing `gh` wrapper.

`jgr/ghclient.py` is already read-only, already tested, and already works with
`tests/fakegh.py` through `GH_BIN`. This wraps it rather than reimplementing
it — the skill is not modified — and adds the one guarantee it did not need and
this package does: **every argument list is checked against a read allow-list
before `gh` is invoked.**

That check is not redundant with `ghclient` happening to construct only read
verbs. It is the difference between "no current code path writes" and "no code
path can write", and only the second survives someone adding a method later.
It is also the answer to the credential question: the `gh` token on this
machine is not known to be read-only, so the restriction has to live here.
"""

from __future__ import annotations

from .._jgr import ghclient as _ghclient
from ..errors import WriteAttemptError

#: The complete set of `gh` invocations this package may make, matched on the
#: leading one or two arguments. Anything else is a programming error.
READ_COMMANDS = frozenset(
    {
        ("api",),
        ("issue", "view"),
        ("issue", "list"),
        ("pr", "view"),
        ("pr", "checks"),
        ("pr", "list"),
        ("search", "prs"),
        ("search", "issues"),
    }
)

#: `gh api` defaults to GET, but a write is one flag away. Refuse the flag
#: rather than trusting the default.
_METHOD_FLAGS = ("-X", "--method")
_BODY_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")
_SAFE_METHODS = ("get", "head")


def assert_read_only(args):
    """Raise `WriteAttemptError` unless `args` is a read invocation of `gh`.

    Called before every subprocess, so there is no path from this package to
    `gh` that does not pass through here.
    """
    args = [str(arg) for arg in (args or [])]
    if not args:
        raise WriteAttemptError("refusing to run `gh` with no arguments")

    if tuple(args[:1]) not in READ_COMMANDS and tuple(args[:2]) not in READ_COMMANDS:
        raise WriteAttemptError(
            "`gh " + " ".join(args[:2]) + "` is not in the read allow-list. "
            "EDI is read-only against GitHub; the skill's write-capable "
            "workflows are not reachable from here."
        )

    if args[0] != "api":
        return True

    for index, token in enumerate(args):
        if token in _METHOD_FLAGS:
            method = args[index + 1] if index + 1 < len(args) else ""
            if method.lower() not in _SAFE_METHODS:
                raise WriteAttemptError(
                    f"`gh api {token} {method}` is a write. EDI issues GETs only."
                )
        elif token in _BODY_FLAGS or any(
            token.startswith(flag + "=") for flag in _BODY_FLAGS
        ):
            # A request body switches `gh api` to POST even with no -X.
            raise WriteAttemptError(
                f"`gh api {token}` sends a request body, which makes the request "
                "a write. EDI issues GETs only."
            )
    return True


class ReadOnlyGh(_ghclient.Gh):
    """`jgr.ghclient.Gh` with the allow-list wired into the one exec point."""

    def run(self, args, allow_nonzero=()):
        assert_read_only(args)
        return super().run(args, allow_nonzero=allow_nonzero)


def _access_of(result):
    """Translate `jgr`'s classification into this package's `ACCESS` values.

    `unreadable` becomes `missing` and `forbidden` stays itself, because the
    two mean different things to a delivery report: a 404 is an item that is
    not there, a 403 is an item we were not allowed to look at. Only the first
    is ever safe to treat as absence.
    """
    if result.ok:
        return "ok"
    return {"unreadable": "missing", "forbidden": "forbidden"}.get(result.status, "error")


def _gap_reason(access):
    return {"forbidden": "forbidden", "missing": "missing"}.get(access, "transport-error")


class GithubSource:
    """Repository-scoped, allow-list-aware reads with recorded gaps.

    Multi-org and multi-repo from the start: the release configuration decides
    which repositories are in scope, and a reference into one that is not
    becomes a recorded `not-configured` gap rather than either a silent skip or
    an unplanned API call against someone else's project.

    Every method returns `(data, access)`. A caller that only checks `data`
    cannot tell "no children" from "could not read the children", so `access`
    is not optional and the gap list is the durable record of the difference.
    """

    #: `body` is read for one reason: `edi.depend` scans it for a blocking
    #: clause. It is not stored on `work_item_state`, not part of either hash,
    #: and never printed — only the clause a dependency was read out of
    #: reaches the report. The body is untrusted text matched against two
    #: regexes, nothing more.
    ISSUE_FIELDS = (
        "number", "title", "state", "stateReason", "url", "labels",
        "assignees", "milestone", "createdAt", "updatedAt", "closedAt",
        "body",
    )
    PR_FIELDS = (
        "number", "title", "state", "url", "isDraft", "mergedAt", "closedAt",
        "createdAt", "author", "baseRefName", "headRefName", "body",
    )

    def __init__(self, config, gh=None):
        self.config = config
        self.gh = gh if gh is not None else ReadOnlyGh()
        self.gaps = []
        self.requests_used = 0

    # --- scope ------------------------------------------------------------

    def allowed(self, repo):
        return bool(repo) and self.config.repository_allowed(repo)

    def record_gap(self, subject, reason, detail=None):
        self.gaps.append({"subject": subject, "reason": reason, "detail": detail})

    def _guard(self, repo, subject):
        if self.allowed(repo):
            return True
        self.record_gap(
            subject,
            "not-configured",
            f"{repo} is outside the configured organizations and repositories",
        )
        return False

    # --- reads ------------------------------------------------------------

    def _read(self, repo, subject, call, empty, note=None):
        if not self._guard(repo, subject):
            return empty, "not-configured"
        self.requests_used += 1
        result = call()
        if not result.ok:
            access = _access_of(result)
            self.record_gap(
                subject if note is None else f"{subject} {note}",
                _gap_reason(access),
                result.error,
            )
            return empty, access
        return result.data, "ok"

    def issue(self, repo, number):
        return self._read(
            repo,
            f"gh:{repo}#{number}",
            lambda: self.gh.issue_view(repo, number, list(self.ISSUE_FIELDS)),
            None,
        )

    def sub_issues(self, repo, number):
        # A repository with the sub-issues API unavailable answers 404. That is
        # not "this issue has no children", and recording the gap is the only
        # thing keeping the two apart downstream.
        data, access = self._read(
            repo,
            f"gh:{repo}#{number}",
            lambda: self.gh.sub_issues(repo, number),
            None,
            note="sub-issues",
        )
        return (list(data) if isinstance(data, list) else []), access

    def timeline(self, repo, number):
        data, access = self._read(
            repo,
            f"gh:{repo}#{number}",
            lambda: self.gh.timeline(repo, number),
            None,
            note="timeline",
        )
        return (list(data) if isinstance(data, list) else []), access

    def pull_request(self, repo, number):
        return self._read(
            repo,
            f"gh:{repo}#{number}",
            lambda: self.gh.pr_view(repo, number, list(self.PR_FIELDS)),
            None,
        )

    def pr_checks(self, repo, number):
        data, access = self._read(
            repo,
            f"gh:{repo}#{number}",
            lambda: self.gh.pr_checks(repo, number),
            None,
            note="checks",
        )
        return (list(data) if isinstance(data, list) else []), access
