#!/usr/bin/env python3
"""Tests for the EDI vocabulary, configuration and read-only source adapters.

The assertions here are mostly about things *not* happening: no write reaches a
transport, no credential reaches a string, no unreadable item is recorded as
absent, and no unconfigured repository is contacted. Those are the properties
the whole platform's trustworthiness rests on, so they are tested directly
rather than inferred from the absence of a write method.

Every fixture is synthetic. Nothing here names a real repository, a real issue
or a real person.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakejira  # noqa: E402
from edi import config as config_mod  # noqa: E402
from edi import model  # noqa: E402
from edi.errors import ConfigError, TransportError, WriteAttemptError  # noqa: E402
from edi.sources import github as github_mod  # noqa: E402
from edi.sources.jira import JiraClient  # noqa: E402


def minimal_document(**overrides):
    document = {
        "release": {"id": "example-3.7", "name": "Example 3.7", "product": "Example"},
        "milestones": [
            {"name": "feature-freeze", "target": "2027-01-20", "kind": "working-target"},
            {"name": "code-freeze", "target": None, "kind": "working-target"},
        ],
        "jira": {
            "baseUrl": "https://example.atlassian.net",
            "seeds": [{"id": "release-scope", "jql": 'fixVersion = "Example 3.7"'}],
        },
        "github": {"organizations": ["example-org"]},
    }
    document.update(overrides)
    return document


def load(document):
    return config_mod.validate(document)


class FakeResult:
    def __init__(self, ok, data=None, error=None, status=None):
        self.ok = ok
        self.data = data
        self.error = error
        self.status = status


class RecordingGh:
    """Stands in for `jgr.ghclient.Gh` at the method level.

    Issue numbers are keyed as strings, because the walk carries one parsed out
    of an item id and another straight off a payload, and a fixture should not
    have to care which it was.
    """

    def __init__(self, responses=None):
        self.responses = {
            (name, repo, str(number)): value
            for (name, repo, number), value in (responses or {}).items()
        }
        self.calls = []

    def _answer(self, name, repo, number):
        self.calls.append((name, repo, str(number)))
        return self.responses.get((name, repo, str(number)),
                                  FakeResult(True, data={}))

    def issue_view(self, repo, number, fields):
        self.fields = fields
        return self._answer("issue_view", repo, number)

    def sub_issues(self, repo, number):
        return self._answer("sub_issues", repo, number)

    def timeline(self, repo, number):
        return self._answer("timeline", repo, number)

    def pr_view(self, repo, number, fields):
        return self._answer("pr_view", repo, number)

    def pr_checks(self, repo, number):
        return self._answer("pr_checks", repo, number)


# --- vocabulary -----------------------------------------------------------


class ModelTest(unittest.TestCase):
    def test_every_vocabulary_can_express_ignorance(self):
        self.assertIn("unknown", model.TRACKING_MODELS)
        self.assertIn("unknown", model.STATUS_CATEGORIES)
        self.assertIn("unknown", model.COMMITMENTS)
        self.assertIn("unobservable", model.RELATIONSHIP_STATES)
        self.assertIn("unobservable", model.FINDING_STATES)

    def test_item_ids_are_namespaced_per_system(self):
        self.assertEqual(model.item_id("jira", "RHOAIENG-1234"), "jira:RHOAIENG-1234")
        self.assertEqual(
            model.item_id("github", 12, repo="example-org/alpha"),
            "gh:example-org/alpha#12",
        )

    def test_a_github_id_without_a_repo_is_refused(self):
        # Two orgs can both have issue 12; an id that loses the repo silently
        # merges them.
        with self.assertRaises(ValueError):
            model.item_id("github", 12)

    def test_jira_status_uses_the_stable_category_key(self):
        self.assertEqual(model.jira_status_category("new"), "todo")
        self.assertEqual(model.jira_status_category("indeterminate"), "in_progress")
        self.assertEqual(model.jira_status_category("Done"), "done")

    def test_an_unrecognised_jira_category_is_unknown_not_todo(self):
        self.assertEqual(model.jira_status_category("wat"), "unknown")
        self.assertEqual(model.jira_status_category(None), "unknown")

    def test_a_status_override_beats_the_category(self):
        bucket = model.jira_status_category(
            "done", status_name="Won't Do", overrides={"Won't Do": "not_planned"}
        )
        self.assertEqual(bucket, "not_planned")

    def test_closed_as_not_planned_is_not_done(self):
        self.assertEqual(model.github_status_category("closed"), "done")
        self.assertEqual(
            model.github_status_category("CLOSED", "not_planned"), "not_planned"
        )
        self.assertEqual(model.github_status_category("open"), "todo")
        self.assertEqual(model.github_status_category(None), "unknown")


# --- configuration --------------------------------------------------------


class ConfigValidationTest(unittest.TestCase):
    def test_a_minimal_document_validates(self):
        cfg = load(minimal_document())
        self.assertEqual(cfg.release_id, "example-3.7")
        self.assertEqual(len(cfg.seeds), 1)

    def test_every_problem_is_reported_at_once(self):
        document = minimal_document()
        document["release"].pop("name")
        document["milestones"][0]["target"] = "January 20th"
        document["milestones"][1]["kind"] = "soft"
        with self.assertRaises(ConfigError) as caught:
            load(document)
        paths = [problem.path for problem in caught.exception.problems]
        self.assertIn("release.name", paths)
        self.assertIn("milestones[0].target", paths)
        self.assertIn("milestones[1].kind", paths)

    def test_the_error_message_names_the_path(self):
        document = minimal_document()
        document["traversal"] = {"maxDepth": 0}
        with self.assertRaises(ConfigError) as caught:
            load(document)
        self.assertIn("traversal.maxDepth", caught.exception.render())

    def test_a_milestone_with_no_agreed_date_is_kept_not_dropped(self):
        cfg = load(minimal_document())
        code_freeze = cfg.milestone("code-freeze")
        self.assertIsNotNone(code_freeze)
        self.assertIsNone(code_freeze["target"])

    def test_working_targets_and_commitments_stay_distinct(self):
        document = minimal_document()
        document["milestones"].append(
            {"name": "ga", "target": "2027-02-17", "kind": "committed"}
        )
        cfg = load(document)
        kinds = {entry["name"]: entry["kind"] for entry in cfg.milestones}
        self.assertEqual(kinds["feature-freeze"], "working-target")
        self.assertEqual(kinds["ga"], "committed")

    def test_fix_version_does_not_imply_commitment_by_default(self):
        cfg = load(minimal_document())
        self.assertIsNone(cfg.commitment_rules["fixVersionImplies"])
        self.assertEqual(cfg.commitment_rules["default"], "unknown")

    def test_fix_version_commitment_is_available_when_asked_for(self):
        document = minimal_document(commitment={"fixVersionImplies": "committed"})
        self.assertEqual(
            load(document).commitment_rules["fixVersionImplies"], "committed"
        )

    def test_a_credential_in_the_base_url_is_refused(self):
        document = minimal_document()
        document["jira"]["baseUrl"] = "https://user:secret@example.atlassian.net"
        with self.assertRaises(ConfigError) as caught:
            load(document)
        self.assertIn("jira.baseUrl", caught.exception.render())

    def test_several_seeds_across_several_projects_are_normal(self):
        document = minimal_document()
        document["jira"]["seeds"] = [
            {"id": "release-scope", "jql": 'fixVersion = "Example 3.7"'},
            {"id": "upstream", "jql": 'project = OTHER AND labels = example-3.7',
             "role": "contributing"},
        ]
        cfg = load(document)
        self.assertEqual([seed["id"] for seed in cfg.seeds],
                         ["release-scope", "upstream"])
        self.assertEqual(cfg.seeds[1]["role"], "contributing")

    def test_no_seeds_is_a_problem(self):
        document = minimal_document()
        document["jira"]["seeds"] = []
        with self.assertRaises(ConfigError):
            load(document)

    def test_a_mapping_needs_a_named_approver(self):
        document = minimal_document(
            mappings=[{"jira": "RHOAIENG-1234", "github": "example-org/alpha#7"}]
        )
        with self.assertRaises(ConfigError) as caught:
            load(document)
        self.assertIn("approvedBy", caught.exception.render())

    def test_an_approved_mapping_is_accepted(self):
        document = minimal_document(
            mappings=[
                {
                    "jira": "RHOAIENG-1234",
                    "github": "example-org/alpha#7",
                    "approvedBy": "a.director",
                }
            ]
        )
        self.assertEqual(len(load(document).mappings), 1)

    def test_a_boolean_is_not_an_integer_depth(self):
        document = minimal_document(traversal={"maxDepth": True})
        with self.assertRaises(ConfigError):
            load(document)

    def test_the_traversal_ceiling_is_enforced(self):
        document = minimal_document(
            traversal={"maxDepth": config_mod.MAX_DEPTH_CEILING + 1}
        )
        with self.assertRaises(ConfigError):
            load(document)

    def test_defaults_fill_in_the_unset_traversal_knobs(self):
        cfg = load(minimal_document(traversal={"maxDepth": 3}))
        self.assertEqual(cfg.traversal["maxDepth"], 3)
        self.assertEqual(
            cfg.traversal["maxChildrenPerNode"],
            config_mod.DEFAULT_TRAVERSAL["maxChildrenPerNode"],
        )


class ConfigVersionTest(unittest.TestCase):
    def test_reformatting_does_not_change_the_version(self):
        first = load(minimal_document())
        second = load(json.loads(json.dumps(minimal_document(), sort_keys=True)))
        self.assertEqual(first.version_hash, second.version_hash)

    def test_moving_a_milestone_does_change_the_version(self):
        before = load(minimal_document())
        shifted = minimal_document()
        shifted["milestones"][0]["target"] = "2027-01-27"
        self.assertNotEqual(before.version_hash, load(shifted).version_hash)


class RepositoryScopeTest(unittest.TestCase):
    def test_an_org_allow_list_admits_any_repo_in_the_org(self):
        cfg = load(minimal_document())
        self.assertTrue(cfg.repository_allowed("example-org/alpha"))
        self.assertFalse(cfg.repository_allowed("other-org/alpha"))

    def test_an_explicit_repo_list_is_the_whole_list(self):
        document = minimal_document()
        document["github"] = {
            "organizations": ["example-org"],
            "repositories": ["example-org/alpha"],
        }
        cfg = load(document)
        self.assertTrue(cfg.repository_allowed("example-org/alpha"))
        # Present in the org but absent from the list: an explicit list that
        # also admitted the whole org would be decorative.
        self.assertFalse(cfg.repository_allowed("example-org/beta"))

    def test_several_orgs_are_supported_from_the_start(self):
        document = minimal_document()
        document["github"] = {"organizations": ["example-org", "upstream-org"]}
        cfg = load(document)
        self.assertTrue(cfg.repository_allowed("upstream-org/gamma"))


class ConfigLoadTest(unittest.TestCase):
    def test_a_missing_file_is_a_config_error_not_a_traceback(self):
        with self.assertRaises(ConfigError):
            config_mod.load("/nonexistent/release.json")

    def test_malformed_json_names_the_file(self):
        with tempfile.TemporaryDirectory() as workdir:
            path = os.path.join(workdir, "release.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            with self.assertRaises(ConfigError) as caught:
                config_mod.load(path)
            self.assertIn(path, caught.exception.render())

    def test_a_loaded_config_remembers_where_it_came_from(self):
        with tempfile.TemporaryDirectory() as workdir:
            path = os.path.join(workdir, "release.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(minimal_document(), handle)
            cfg = config_mod.load(path)
            self.assertEqual(cfg.source_path, path)


# --- the Jira client ------------------------------------------------------


class JiraReadOnlyTest(unittest.TestCase):
    def client(self, world=None, **kwargs):
        self.transport = fakejira.transport(world or {})
        kwargs.setdefault("base_url", "https://example.atlassian.net")
        kwargs.setdefault("token", "not-a-real-token")
        return JiraClient(transport=self.transport, **kwargs)

    def test_a_write_verb_raises_before_any_transport_call(self):
        client = self.client()
        for name in ("create_issue", "post", "add_comment", "transition",
                     "update_fields", "delete"):
            with self.assertRaises(WriteAttemptError, msg=name):
                getattr(client, name)
        self.assertEqual(self.transport.calls, [])

    def test_an_ordinary_typo_is_still_an_attribute_error(self):
        # Overreaching here would make every misspelling look like a security
        # incident.
        with self.assertRaises(AttributeError):
            self.client().issuse

    def test_the_credential_is_absent_from_the_repr(self):
        client = self.client(email="someone@example.com", token="s3cr3t-token")
        text = repr(client)
        self.assertNotIn("s3cr3t-token", text)
        self.assertNotIn("someone@example.com", text)

    def test_basic_auth_when_an_email_is_set_bearer_otherwise(self):
        basic = self.client(email="someone@example.com")
        self.assertTrue(basic._headers()["Authorization"].startswith("Basic "))
        bearer = self.client()
        self.assertTrue(bearer._headers()["Authorization"].startswith("Bearer "))

    def test_no_token_means_no_authorization_header_and_not_configured(self):
        client = JiraClient(base_url="https://example.atlassian.net", token="",
                            transport=fakejira.transport({}))
        self.assertNotIn("Authorization", client._headers())
        self.assertFalse(client.configured)

    def test_configured_requires_both_a_url_and_a_token(self):
        self.assertTrue(self.client().configured)
        self.assertFalse(JiraClient(base_url="", token="x").configured)

    def test_no_base_url_is_an_error_result_not_an_exception(self):
        client = JiraClient(base_url="", token="x", transport=fakejira.transport({}))
        result = client.issue("RHOAIENG-1234")
        self.assertFalse(result.ok)
        self.assertEqual(result.access, "error")


class JiraReadTest(unittest.TestCase):
    def setUp(self):
        self.world = {
            "issues": {
                "RHOAIENG-1234": fakejira.issue("RHOAIENG-1234", "An epic",
                                                status="In Progress",
                                                category="indeterminate",
                                                issuetype="Epic"),
            },
            "forbidden": ["RHOAIENG-1235"],
            "missing": ["RHOAIENG-1236"],
            "rateLimited": ["RHOAIENG-1237"],
            "boom": ["RHOAIENG-1238"],
            "remoteLinks": {
                "RHOAIENG-1234": [
                    {"relationship": "Upstream work",
                     "object": {"url": "https://github.com/example-org/alpha/issues/7"}}
                ]
            },
            "fields": [{"id": "customfield_10001", "name": "Story Points"}],
        }
        self.calls = fakejira.Calls()
        self.transport = fakejira.transport(self.world, self.calls)
        self.client = JiraClient(
            base_url="https://example.atlassian.net",
            token="not-a-real-token",
            transport=self.transport,
        )

    def test_an_issue_is_read(self):
        result = self.client.issue("RHOAIENG-1234", fields=["summary", "status"])
        self.assertTrue(result.ok)
        self.assertEqual(result.data["fields"]["summary"], "An epic")
        self.assertEqual(self.calls.paths(), ["/rest/api/3/issue/RHOAIENG-1234"])
        self.assertEqual(self.calls.params()["fields"], "summary,status")

    def test_forbidden_and_missing_stay_distinct(self):
        self.assertEqual(self.client.issue("RHOAIENG-1235").access, "forbidden")
        self.assertEqual(self.client.issue("RHOAIENG-1236").access, "missing")

    def test_rate_limiting_is_an_error_not_an_absence(self):
        result = self.client.issue("RHOAIENG-1237")
        self.assertEqual(result.access, "error")
        self.assertIn("429", result.detail)

    def test_a_transport_exception_becomes_a_result(self):
        result = self.client.issue("RHOAIENG-1238")
        self.assertFalse(result.ok)
        self.assertEqual(result.access, "error")

    def test_remote_links_are_read_from_their_own_endpoint(self):
        result = self.client.remote_links("RHOAIENG-1234")
        self.assertTrue(result.ok)
        self.assertEqual(len(result.data), 1)
        self.assertTrue(self.calls.paths()[0].endswith("/remotelink"))

    def test_field_metadata_is_readable(self):
        result = self.client.fields()
        self.assertTrue(result.ok)
        self.assertEqual(result.data[0]["name"], "Story Points")

    def test_requests_are_counted(self):
        self.client.issue("RHOAIENG-1234")
        self.client.issue("RHOAIENG-1234")
        self.assertEqual(self.client.requests_used, 2)

    def test_every_request_is_a_get(self):
        captured = []

        def watching(url, headers, timeout):
            captured.append(url)
            return self.transport(url, headers, timeout)

        client = JiraClient(base_url="https://example.atlassian.net", token="t",
                            transport=watching)
        client.issue("RHOAIENG-1234")
        client.remote_links("RHOAIENG-1234")
        client.changelog("RHOAIENG-1234")
        client.fields()
        self.assertEqual(len(captured), 4)
        # The transport signature has no verb parameter at all, which is the
        # structural half of the guarantee; the real transport hardcodes GET.


class JiraSearchTest(unittest.TestCase):
    def build(self, count, page_size=2):
        jql = 'fixVersion = "Example 3.7"'
        issues = [fakejira.issue(f"RHOAIENG-{1000 + index}") for index in range(count)]
        world = {"search": {jql: issues}, "pageSize": page_size}
        calls = fakejira.Calls()
        client = JiraClient(base_url="https://example.atlassian.net", token="t",
                            transport=fakejira.transport(world, calls))
        return jql, client, calls

    def test_pagination_runs_to_completion(self):
        jql, client, calls = self.build(5)
        result = client.search(jql)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.data), 5)
        self.assertFalse(result.truncated)
        self.assertEqual(len(calls), 3)

    def test_a_single_page_needs_one_request(self):
        jql, client, calls = self.build(2)
        client.search(jql)
        self.assertEqual(len(calls), 1)

    def test_a_limit_truncates_and_says_so(self):
        jql, client, _ = self.build(5)
        result = client.search(jql, limit=3)
        self.assertEqual(len(result.data), 3)
        self.assertTrue(result.truncated)

    def test_a_failure_part_way_through_returns_partial_and_truncated(self):
        # Pages one and two succeed, page three refuses. Dropping the first two
        # would understate the release; returning them unflagged would make a
        # partial answer look whole.
        jql = 'fixVersion = "Example 3.7"'
        issues = [fakejira.issue(f"RHOAIENG-{1000 + index}") for index in range(6)]
        world = {"search": {jql: issues}, "pageSize": 2}
        inner = fakejira.transport(world)
        state = {"n": 0}

        def flaky(url, headers, timeout):
            state["n"] += 1
            if state["n"] == 3:
                return 403, "{}"
            return inner(url, headers, timeout)

        client = JiraClient(base_url="https://example.atlassian.net", token="t",
                            transport=flaky)
        result = client.search(jql)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.data), 4)
        self.assertTrue(result.truncated)
        self.assertEqual(result.access, "forbidden")

    def test_a_failure_on_the_first_page_is_a_failure(self):
        client = JiraClient(base_url="https://example.atlassian.net", token="t",
                            transport=lambda url, headers, timeout: (403, "{}"))
        result = client.search("project = EXAMPLE")
        self.assertFalse(result.ok)
        self.assertEqual(result.access, "forbidden")


class JiraCredentialTest(unittest.TestCase):
    def setUp(self):
        self.saved = {key: os.environ.get(key) for key in
                      ("JIRA_API_TOKEN", "JIRA_API_TOKEN_FILE", "JIRA_BASE_URL",
                       "JIRA_EMAIL")}
        for key in self.saved:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_a_token_file_is_preferred_over_the_environment(self):
        with tempfile.TemporaryDirectory() as workdir:
            path = os.path.join(workdir, "token")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("from-the-file\n")
            os.environ["JIRA_API_TOKEN"] = "from-the-environment"
            os.environ["JIRA_API_TOKEN_FILE"] = path
            client = JiraClient(base_url="https://example.atlassian.net")
            self.assertIn("from-the-file", client._headers()["Authorization"])

    def test_an_unreadable_token_file_names_the_path_and_not_the_secret(self):
        os.environ["JIRA_API_TOKEN_FILE"] = "/nonexistent/token"
        with self.assertRaises(TransportError) as caught:
            JiraClient(base_url="https://example.atlassian.net")
        self.assertIn("/nonexistent/token", str(caught.exception))

    def test_no_credential_anywhere_is_not_configured(self):
        self.assertFalse(JiraClient(base_url="https://example.atlassian.net").configured)


# --- the GitHub adapter ---------------------------------------------------


class GithubAllowListTest(unittest.TestCase):
    def test_read_verbs_pass(self):
        for args in (
            ["issue", "view", "7", "--repo", "example-org/alpha", "--json", "number"],
            ["pr", "view", "9", "--repo", "example-org/alpha", "--json", "number"],
            ["pr", "checks", "9", "--repo", "example-org/alpha"],
            ["api", "repos/example-org/alpha/issues/7/sub_issues", "--paginate"],
            ["search", "prs", "repo:example-org/alpha", "--json", "number"],
        ):
            self.assertTrue(github_mod.assert_read_only(args))

    def test_a_write_subcommand_is_refused(self):
        for args in (
            ["issue", "comment", "7", "--repo", "example-org/alpha"],
            ["issue", "create", "--title", "x"],
            ["issue", "edit", "7"],
            ["pr", "merge", "9"],
            ["pr", "create"],
            ["repo", "delete", "example-org/alpha"],
            ["auth", "token"],
        ):
            with self.assertRaises(WriteAttemptError, msg=str(args)):
                github_mod.assert_read_only(args)

    def test_an_api_call_with_a_write_method_is_refused(self):
        for args in (
            ["api", "repos/example-org/alpha/issues", "-X", "POST"],
            ["api", "repos/example-org/alpha/issues/7", "--method", "PATCH"],
            ["api", "repos/example-org/alpha/issues/7", "-X", "delete"],
        ):
            with self.assertRaises(WriteAttemptError, msg=str(args)):
                github_mod.assert_read_only(args)

    def test_an_explicit_get_is_still_allowed(self):
        self.assertTrue(
            github_mod.assert_read_only(["api", "repos/example-org/alpha", "-X", "GET"])
        )

    def test_a_request_body_is_refused_even_without_a_method_flag(self):
        # `gh api -f body=...` switches to POST on its own.
        for flag in ("-f", "-F", "--field", "--raw-field", "--input"):
            with self.assertRaises(WriteAttemptError, msg=flag):
                github_mod.assert_read_only(
                    ["api", "repos/example-org/alpha/issues/7/comments", flag, "body=hi"]
                )

    def test_empty_arguments_are_refused(self):
        with self.assertRaises(WriteAttemptError):
            github_mod.assert_read_only([])

    def test_the_guard_runs_before_gh_is_invoked(self):
        # The binary is a path that does not exist: if the guard were checked
        # after the subprocess, this would fail with "not found" instead.
        gh = github_mod.ReadOnlyGh(binary="/nonexistent/gh")
        with self.assertRaises(WriteAttemptError):
            gh.run(["issue", "comment", "7", "--repo", "example-org/alpha"])
        self.assertEqual(gh.calls, [])

    def test_the_guard_does_not_disturb_an_allowed_call(self):
        gh = github_mod.ReadOnlyGh(binary="/nonexistent/gh")
        result = gh.run(["issue", "view", "7", "--repo", "example-org/alpha",
                         "--json", "number"])
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "error")
        self.assertEqual(len(gh.calls), 1)


class GithubSourceTest(unittest.TestCase):
    def setUp(self):
        self.config = load(minimal_document())

    def source(self, responses=None):
        self.gh = RecordingGh(responses)
        return github_mod.GithubSource(self.config, gh=self.gh)

    def test_a_readable_issue_comes_back_with_ok_access(self):
        source = self.source(
            {("issue_view", "example-org/alpha", 7): FakeResult(True, {"number": 7})}
        )
        data, access = source.issue("example-org/alpha", 7)
        self.assertEqual(access, "ok")
        self.assertEqual(data["number"], 7)
        self.assertEqual(source.gaps, [])

    def test_an_unconfigured_repo_is_a_recorded_gap_not_a_request(self):
        source = self.source()
        data, access = source.issue("other-org/secret", 7)
        self.assertIsNone(data)
        self.assertEqual(access, "not-configured")
        self.assertEqual(self.gh.calls, [])
        self.assertEqual(source.gaps[0]["reason"], "not-configured")
        self.assertEqual(source.requests_used, 0)

    def test_a_forbidden_read_is_not_a_missing_one(self):
        source = self.source(
            {("issue_view", "example-org/alpha", 7):
                FakeResult(False, error="HTTP 403: SAML", status="forbidden")}
        )
        _, access = source.issue("example-org/alpha", 7)
        self.assertEqual(access, "forbidden")
        self.assertEqual(source.gaps[0]["reason"], "forbidden")

    def test_a_missing_read_is_recorded_as_missing(self):
        source = self.source(
            {("issue_view", "example-org/alpha", 7):
                FakeResult(False, error="404", status="unreadable")}
        )
        _, access = source.issue("example-org/alpha", 7)
        self.assertEqual(access, "missing")

    def test_a_transport_failure_is_neither(self):
        source = self.source(
            {("issue_view", "example-org/alpha", 7):
                FakeResult(False, error="timed out", status="error")}
        )
        _, access = source.issue("example-org/alpha", 7)
        self.assertEqual(access, "error")
        self.assertEqual(source.gaps[0]["reason"], "transport-error")

    def test_unreadable_sub_issues_are_not_an_empty_child_list(self):
        source = self.source(
            {("sub_issues", "example-org/alpha", 7):
                FakeResult(False, error="404", status="unreadable")}
        )
        children, access = source.sub_issues("example-org/alpha", 7)
        self.assertEqual(children, [])
        self.assertNotEqual(access, "ok")
        self.assertEqual(len(source.gaps), 1)
        self.assertIn("sub-issues", source.gaps[0]["subject"])

    def test_genuinely_childless_is_ok_with_no_gap(self):
        source = self.source(
            {("sub_issues", "example-org/alpha", 7): FakeResult(True, [])}
        )
        children, access = source.sub_issues("example-org/alpha", 7)
        self.assertEqual(children, [])
        self.assertEqual(access, "ok")
        self.assertEqual(source.gaps, [])

    def test_several_organisations_are_read_in_one_run(self):
        document = minimal_document()
        document["github"] = {"organizations": ["example-org", "upstream-org"]}
        self.config = load(document)
        source = self.source(
            {
                ("issue_view", "example-org/alpha", 7): FakeResult(True, {"number": 7}),
                ("issue_view", "upstream-org/gamma", 3): FakeResult(True, {"number": 3}),
            }
        )
        self.assertEqual(source.issue("example-org/alpha", 7)[1], "ok")
        self.assertEqual(source.issue("upstream-org/gamma", 3)[1], "ok")
        self.assertEqual(source.requests_used, 2)
        self.assertEqual(source.gaps, [])

    def test_the_timeline_and_checks_go_through_the_same_guard(self):
        source = self.source()
        source.timeline("other-org/secret", 7)
        source.pr_checks("other-org/secret", 9)
        source.pull_request("other-org/secret", 9)
        self.assertEqual(self.gh.calls, [])
        self.assertEqual(len(source.gaps), 3)


class GithubFakeGhTest(unittest.TestCase):
    """The adapter still works through `GH_BIN` and `tests/fakegh.py`."""

    def setUp(self):
        self.workdir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.workdir, True))
        world = {
            "issues": {
                "example-org/alpha#7": {
                    "number": 7, "title": "An invented issue", "state": "OPEN",
                    "url": "https://github.com/example-org/alpha/issues/7",
                    "labels": [], "assignees": [], "milestone": None,
                },
            },
            "subIssues": {"example-org/alpha#7": ["example-org/alpha#8"]},
            "noSubIssues": ["example-org/legacy"],
        }
        world["issues"]["example-org/alpha#8"] = {
            "number": 8, "title": "A child", "state": "CLOSED",
            "url": "https://github.com/example-org/alpha/issues/8",
            "labels": [], "assignees": [], "milestone": None,
        }
        world["issues"]["example-org/legacy#1"] = {
            "number": 1, "title": "Older repo", "state": "OPEN",
            "url": "https://github.com/example-org/legacy/issues/1",
            "labels": [], "assignees": [], "milestone": None,
        }
        self.world_path = os.path.join(self.workdir, "world.json")
        with open(self.world_path, "w", encoding="utf-8") as handle:
            json.dump(world, handle)

        self.saved = {key: os.environ.get(key) for key in ("GH_BIN", "GH_WORLD")}
        os.environ["GH_BIN"] = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "fakegh.py")
        os.environ["GH_WORLD"] = self.world_path
        self.addCleanup(self._restore)

        self.config = load(minimal_document())
        self.source = github_mod.GithubSource(self.config)

    def _restore(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_an_issue_is_read_through_the_fake_binary(self):
        data, access = self.source.issue("example-org/alpha", 7)
        self.assertEqual(access, "ok")
        self.assertEqual(data["title"], "An invented issue")

    def test_sub_issues_come_back_through_the_fake_binary(self):
        children, access = self.source.sub_issues("example-org/alpha", 7)
        self.assertEqual(access, "ok")
        self.assertEqual([child["number"] for child in children], [8])

    def test_a_repo_without_the_sub_issue_feature_is_a_gap_not_zero_children(self):
        children, access = self.source.sub_issues("example-org/legacy", 1)
        self.assertEqual(children, [])
        self.assertEqual(access, "missing")
        self.assertEqual(len(self.source.gaps), 1)


if __name__ == "__main__":
    unittest.main()
