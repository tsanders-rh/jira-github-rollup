"""Release configuration: load, validate, version.

Three things this module is careful about.

**It names the path.** A validation failure says
`milestones[1].kind: "soft" is not one of working-target, committed` rather
than raising a `KeyError` three frames down. Configuration is edited by hand
and the error message is the whole interface.

**It collects every problem before giving up.** Fixing a config one error per
run is its own small misery.

**It refuses to default a commitment.** An item in a fix version is not thereby
committed scope. That inference is available by setting
`commitment.fixVersionImplies`, and it is off unless someone turns it on.
"""

from __future__ import annotations

import json
import os
import re

from . import model
from .errors import ConfigError

#: Hard ceilings on the traversal ceilings. Not a judgement about the right
#: depth — that is per release — but a guard against a typo turning a
#: collection into an unbounded crawl of someone's whole GitHub org.
MAX_DEPTH_CEILING = 20
MAX_NODES_CEILING = 100000

DEFAULT_TRAVERSAL = {
    "maxDepth": 4,
    "maxChildrenPerNode": 200,
    "maxNodes": 5000,
    "followJiraChildren": True,
    "followJiraIssueLinks": False,
    "followJiraRemoteLinks": True,
    "followGithubSubIssues": True,
    "followGithubTimeline": True,
}

REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class Problem:
    __slots__ = ("path", "message", "hint")

    def __init__(self, path, message, hint=None):
        self.path = path
        self.message = message
        self.hint = hint

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Problem({self.path!r}, {self.message!r})"


class _Validator:
    def __init__(self):
        self.problems = []

    def fail(self, path, message, hint=None):
        self.problems.append(Problem(path, message, hint))
        return False

    def require(self, obj, path, key, types, hint=None):
        if not isinstance(obj, dict) or key not in obj:
            return self.fail(f"{path}.{key}" if path else key, "is required", hint)
        return self.typed(obj[key], f"{path}.{key}" if path else key, types, hint)

    def typed(self, value, path, types, hint=None):
        wanted = types if isinstance(types, tuple) else (types,)
        # bool is a subclass of int, so `true` would otherwise validate as an
        # integer depth and silently become 1.
        if bool not in wanted and isinstance(value, bool):
            return self.fail(path, f"must be {_type_names(wanted)}, got "
                                   f"{_describe(value)}", hint)
        if not isinstance(value, wanted):
            return self.fail(path, f"must be {_type_names(wanted)}, got "
                                   f"{_describe(value)}", hint)
        return True

    def one_of(self, value, path, allowed, hint=None):
        if value not in allowed:
            return self.fail(
                path,
                f"{json.dumps(value)} is not one of {', '.join(allowed)}",
                hint,
            )
        return True


def _type_names(types):
    if not isinstance(types, tuple):
        types = (types,)
    labels = {str: "a string", int: "an integer", bool: "true or false",
              list: "a list", dict: "an object", float: "a number"}
    return " or ".join(labels.get(item, item.__name__) for item in types)


def _describe(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return "a list" if isinstance(value, list) else "an object"
    return json.dumps(value)


class ReleaseConfig:
    """A validated release definition.

    Deliberately a plain holder over the parsed document rather than a deep
    object graph: the document is what a person edits and what the store
    records as the config version, and keeping them the same shape means the
    recorded version is readable without this class.
    """

    def __init__(self, document, source_path=None):
        self.document = document
        self.source_path = source_path

    # --- identity ---------------------------------------------------------

    @property
    def release_id(self):
        return self.document["release"]["id"]

    @property
    def name(self):
        return self.document["release"].get("name", self.release_id)

    @property
    def product(self):
        return self.document["release"].get("product")

    @property
    def status(self):
        return self.document["release"].get("status", "active")

    @property
    def version_hash(self):
        """Stable over key order, sensitive to any value change.

        Canonical JSON with sorted keys, so reformatting the file does not
        produce a new configuration version while editing a date does.
        """
        import hashlib

        text = json.dumps(self.document, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False)
        return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]

    # --- scope ------------------------------------------------------------

    @property
    def jira_base_url(self):
        return (self.document.get("jira") or {}).get("baseUrl")

    @property
    def seeds(self):
        """Every Jira entry point. A list from the start, never one query.

        Contributing work is not required to carry the release's fix version,
        so one JQL is a special case rather than the shape.
        """
        return list((self.document.get("jira") or {}).get("seeds", []))

    @property
    def jira_fields(self):
        return dict((self.document.get("jira") or {}).get("fields", {}))

    @property
    def organizations(self):
        return list((self.document.get("github") or {}).get("organizations", []))

    @property
    def repositories(self):
        return list((self.document.get("github") or {}).get("repositories", []))

    def repository_allowed(self, repo):
        """An empty allow-list permits any repo in a configured organization.

        An explicit list is an explicit list. Falling back to "anything in the
        org" when a list is present would make the list decorative.
        """
        if repo in self.repositories:
            return True
        if self.repositories:
            return False
        org = repo.split("/", 1)[0] if "/" in repo else None
        return bool(org and org in self.organizations)

    # --- milestones -------------------------------------------------------

    @property
    def milestones(self):
        """Each one optional, each one allowed to have no date.

        A milestone whose date is unknown is recorded with `target: None` and
        reported as unknown. It is not dropped, because "we have not agreed a
        code freeze" is itself worth saying on a delivery report.
        """
        out = []
        for entry in self.document.get("milestones", []):
            out.append(
                {
                    "name": entry["name"],
                    "target": entry.get("target"),
                    "kind": entry.get("kind", "working-target"),
                    "source": entry.get("source", "config"),
                }
            )
        return out

    def milestone(self, name):
        for entry in self.milestones:
            if entry["name"] == name:
                return entry
        return None

    # --- classification ---------------------------------------------------

    @property
    def commitment_rules(self):
        rules = dict(self.document.get("commitment", {}))
        rules.setdefault("default", "unknown")
        rules.setdefault("fixVersionImplies", None)
        rules.setdefault("field", None)
        rules.setdefault("labels", {})
        return rules

    @property
    def ownership(self):
        owners = dict(self.document.get("ownership", {}))
        owners.setdefault("releaseOwner", None)
        owners.setdefault("teams", {})
        owners.setdefault("items", {})
        return owners

    @property
    def mappings(self):
        """Explicit Jira→GitHub mappings, the documented fallback from Q1.

        These are human assertions recorded in configuration, which is why they
        are allowed to produce an `upstream_mapping` edge at all. Nothing here
        is inferred, and there is no title matching anywhere in this package.
        """
        return list(self.document.get("mappings", []))

    @property
    def traversal(self):
        merged = dict(DEFAULT_TRAVERSAL)
        merged.update(self.document.get("traversal", {}))
        return merged

    @property
    def status_overrides(self):
        return dict((self.document.get("jira") or {}).get("statusOverrides", {}))

    @property
    def freshness_hours(self):
        return (self.document.get("reporting") or {}).get("stalenessHours", 36)


# --- validation -----------------------------------------------------------


def validate(document, source_path=None):
    """Return a `ReleaseConfig`, or raise `ConfigError` listing every problem."""
    v = _Validator()

    if not isinstance(document, dict):
        raise ConfigError([Problem("<root>", f"must be an object, got {_describe(document)}")])

    _validate_release(v, document)
    _validate_milestones(v, document)
    _validate_jira(v, document)
    _validate_github(v, document)
    _validate_traversal(v, document)
    _validate_commitment(v, document)
    _validate_mappings(v, document)

    if v.problems:
        raise ConfigError(v.problems)
    return ReleaseConfig(document, source_path)


def _validate_release(v, document):
    if not v.require(document, "", "release", dict):
        return
    release = document["release"]
    if v.require(release, "release", "id", str):
        if not ID_RE.match(release["id"]):
            v.fail(
                "release.id",
                f"{json.dumps(release['id'])} is not a usable identifier",
                "lowercase letters, digits, dot, dash and underscore; it names a "
                "directory and a database row",
            )
    v.require(release, "release", "name", str)
    status = release.get("status", "active")
    v.one_of(status, "release.status", ("planned", "active", "released", "cancelled"))


def _validate_milestones(v, document):
    entries = document.get("milestones", [])
    if not v.typed(entries, "milestones", list):
        return
    seen = set()
    for index, entry in enumerate(entries):
        path = f"milestones[{index}]"
        if not v.typed(entry, path, dict):
            continue
        if v.require(entry, path, "name", str):
            if entry["name"] in seen:
                v.fail(f"{path}.name", f"duplicate milestone {json.dumps(entry['name'])}")
            seen.add(entry["name"])
        # An absent or null target is legitimate: the date is not yet agreed.
        # What is not legitimate is a date-shaped string that is not a date.
        target = entry.get("target")
        if target is not None:
            if not isinstance(target, str) or not DATE_RE.match(target):
                v.fail(
                    f"{path}.target",
                    f"must be YYYY-MM-DD or null, got {_describe(target)}",
                    "null means the date is not yet known; it is reported as "
                    "unknown rather than omitted",
                )
        v.one_of(entry.get("kind", "working-target"), f"{path}.kind", model.MILESTONE_KINDS,
                 "a working target is a plan; a committed milestone is a promise. "
                 "The report distinguishes them")
        v.one_of(entry.get("source", "config"), f"{path}.source", model.MILESTONE_SOURCES)


def _validate_jira(v, document):
    jira = document.get("jira")
    if jira is None:
        return
    if not v.typed(jira, "jira", dict):
        return
    if "baseUrl" in jira and v.typed(jira["baseUrl"], "jira.baseUrl", str):
        if not jira["baseUrl"].startswith(("http://", "https://")):
            v.fail("jira.baseUrl", "must be an absolute http(s) URL")
        if any(token in jira["baseUrl"] for token in ("@", "token=", "api_key=")):
            v.fail(
                "jira.baseUrl",
                "must not embed a credential",
                "set JIRA_API_TOKEN or JIRA_API_TOKEN_FILE in the environment",
            )
    seeds = jira.get("seeds", [])
    if not v.typed(seeds, "jira.seeds", list):
        return
    if not seeds:
        v.fail(
            "jira.seeds",
            "is empty",
            "a release needs at least one entry point; several across several "
            "projects is normal",
        )
    seen = set()
    for index, seed in enumerate(seeds):
        path = f"jira.seeds[{index}]"
        if not v.typed(seed, path, dict):
            continue
        if v.require(seed, path, "id", str) and seed["id"] in seen:
            v.fail(f"{path}.id", f"duplicate seed id {json.dumps(seed['id'])}")
        seen.add(seed.get("id"))
        v.require(seed, path, "jql", str)
        v.one_of(seed.get("role", "direct"), f"{path}.role", model.MEMBERSHIP_ROLES)
        if "commitment" in seed:
            v.one_of(seed["commitment"], f"{path}.commitment", model.COMMITMENTS)
    fields = jira.get("fields", {})
    if v.typed(fields, "jira.fields", dict):
        for key, value in fields.items():
            v.typed(value, f"jira.fields.{key}", str)
    overrides = jira.get("statusOverrides", {})
    if v.typed(overrides, "jira.statusOverrides", dict):
        for key, value in overrides.items():
            v.one_of(value, f"jira.statusOverrides.{json.dumps(key)}",
                     model.STATUS_CATEGORIES)


def _validate_github(v, document):
    github = document.get("github")
    if github is None:
        return
    if not v.typed(github, "github", dict):
        return
    orgs = github.get("organizations", [])
    if v.typed(orgs, "github.organizations", list):
        for index, org in enumerate(orgs):
            v.typed(org, f"github.organizations[{index}]", str)
    repos = github.get("repositories", [])
    if v.typed(repos, "github.repositories", list):
        for index, repo in enumerate(repos):
            if v.typed(repo, f"github.repositories[{index}]", str):
                if not REPO_RE.match(repo):
                    v.fail(
                        f"github.repositories[{index}]",
                        f"{json.dumps(repo)} is not owner/name",
                    )


def _validate_traversal(v, document):
    traversal = document.get("traversal")
    if traversal is None:
        return
    if not v.typed(traversal, "traversal", dict):
        return
    for key in ("maxDepth", "maxChildrenPerNode", "maxNodes"):
        if key not in traversal:
            continue
        value = traversal[key]
        if not isinstance(value, int) or isinstance(value, bool):
            v.fail(f"traversal.{key}", f"must be an integer, got {_describe(value)}")
            continue
        if value < 1:
            v.fail(f"traversal.{key}", f"must be at least 1, got {value}")
    depth = traversal.get("maxDepth")
    if isinstance(depth, int) and not isinstance(depth, bool) and depth > MAX_DEPTH_CEILING:
        v.fail(
            "traversal.maxDepth",
            f"{depth} exceeds the ceiling of {MAX_DEPTH_CEILING}",
            "a depth this large is almost always a typo; the walk records a "
            "gap when it stops, so a smaller ceiling is visible rather than silent",
        )
    nodes = traversal.get("maxNodes")
    if isinstance(nodes, int) and not isinstance(nodes, bool) and nodes > MAX_NODES_CEILING:
        v.fail("traversal.maxNodes", f"{nodes} exceeds the ceiling of {MAX_NODES_CEILING}")
    for key in ("followJiraChildren", "followJiraIssueLinks",
                "followJiraRemoteLinks", "followGithubSubIssues",
                "followGithubTimeline"):
        if key in traversal and not isinstance(traversal[key], bool):
            v.fail(f"traversal.{key}", f"must be true or false, got {_describe(traversal[key])}")


def _validate_commitment(v, document):
    rules = document.get("commitment")
    if rules is None:
        return
    if not v.typed(rules, "commitment", dict):
        return
    v.one_of(rules.get("default", "unknown"), "commitment.default", model.COMMITMENTS)
    implies = rules.get("fixVersionImplies")
    if implies is not None:
        v.one_of(implies, "commitment.fixVersionImplies", model.COMMITMENTS,
                 "leaving this null is the safe default: being in a fix version "
                 "is not the same as being committed scope")
    if "field" in rules and rules["field"] is not None:
        v.typed(rules["field"], "commitment.field", str)
    labels = rules.get("labels", {})
    if v.typed(labels, "commitment.labels", dict):
        for label, value in labels.items():
            v.one_of(value, f"commitment.labels.{json.dumps(label)}", model.COMMITMENTS)


def _validate_mappings(v, document):
    mappings = document.get("mappings", [])
    if not v.typed(mappings, "mappings", list):
        return
    for index, entry in enumerate(mappings):
        path = f"mappings[{index}]"
        if not v.typed(entry, path, dict):
            continue
        v.require(entry, path, "jira", str)
        if v.require(entry, path, "github", str):
            target = entry["github"]
            if "#" not in target or not REPO_RE.match(target.split("#", 1)[0]):
                v.fail(
                    f"{path}.github",
                    f"{json.dumps(target)} is not owner/name#number",
                )
        # A config mapping is a human assertion standing in for a link that
        # should live in Jira. Requiring an attributable approver keeps it an
        # assertion rather than a guess someone typed once.
        if not entry.get("approvedBy"):
            v.fail(
                f"{path}.approvedBy",
                "is required",
                "a configured mapping is the documented fallback for a missing "
                "Jira link, and it is only acceptable because a named person "
                "asserted it",
            )


def load(path):
    """Read and validate a release configuration file."""
    if not os.path.exists(path):
        raise ConfigError([Problem(path, "no such file")])
    try:
        with open(path, "r", encoding="utf-8") as handle:
            document = json.load(handle)
    except ValueError as exc:
        raise ConfigError([Problem(path, f"is not valid JSON: {exc}")])
    except OSError as exc:
        raise ConfigError([Problem(path, f"could not be read: {exc.strerror or exc}")])
    return validate(document, source_path=path)
