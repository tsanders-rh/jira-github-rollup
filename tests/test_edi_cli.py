#!/usr/bin/env python3
"""Tests for the command line.

Three properties are worth more than the rest and most of this file is about
them:

- **The exit code is the outcome.** A partial run exits `1` and is still
  persisted. A scheduled job that cannot tell `1` from `3` either discards a
  usable run or treats a total failure as a success.
- **Nothing printed can be a credential.** Asserted by putting a sentinel token
  in the environment and reading every byte of both streams at every verbosity.
- **`--dry-run` and `validate` write nothing at all.** Asserted against the
  filesystem, not against the code path.

Every fixture is synthetic; `fakejira` and `RecordingGh` stand in for the two
networks.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakejira  # noqa: E402
from edi import cli  # noqa: E402
from edi.sources.github import GithubSource  # noqa: E402
from edi.sources.jira import JiraClient  # noqa: E402
from test_edi_sources import RecordingGh, minimal_document  # noqa: E402

SEED_JQL = 'fixVersion = "Example 3.7"'

#: Shaped like a real token so a substring check is meaningful, and invented.
SENTINEL_TOKEN = "ATATT-not-a-real-token-0123456789abcdef"


class CliTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.db = os.path.join(self.home, "delivery.db")
        self.world = {"search": {SEED_JQL: [fakejira.issue("RHOAIENG-1234",
                                                           issuetype="Epic")]},
                      "children": {}}
        self.gh = RecordingGh()
        self._install_sources()
        self._isolate_home()

    # --- harness ----------------------------------------------------------

    def _isolate_home(self):
        previous = {name: os.environ.get(name)
                    for name in ("EDI_HOME", "JGR_HOME", "JIRA_BASE_URL",
                                 "JIRA_EMAIL", "JIRA_API_TOKEN",
                                 "JIRA_API_TOKEN_FILE")}

        def restore():
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

        self.addCleanup(restore)
        os.environ["EDI_HOME"] = os.path.join(self.home, "edi-home")
        os.environ.pop("JIRA_API_TOKEN_FILE", None)
        os.environ["JIRA_API_TOKEN"] = SENTINEL_TOKEN
        os.environ["JIRA_EMAIL"] = "collector@example.com"

    def _install_sources(self):
        test = self

        def jira_source(config):
            return JiraClient(base_url="https://example.atlassian.net",
                              token="t",
                              transport=fakejira.transport(test.world))

        def github_source(config):
            return GithubSource(config, gh=test.gh)

        for name, replacement in (("jira_source", jira_source),
                                  ("github_source", github_source)):
            original = getattr(cli, name)
            setattr(cli, name, replacement)
            self.addCleanup(setattr, cli, name, original)

    def write_config(self, **overrides):
        path = os.path.join(self.home, "release.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(minimal_document(**overrides), handle)
        return path

    def run_cli(self, *argv, config=None):
        """Run one command; return `(code, stdout, stderr)`."""
        out, err = io.StringIO(), io.StringIO()
        args = list(argv)
        if config is not False:
            args += ["--config", config or self.write_config(),
                     "--db", self.db]
        code = cli.main(args, out=out, err=err)
        return code, out.getvalue(), err.getvalue()


# --- validate -------------------------------------------------------------


class ValidateTest(CliTest):
    def test_a_good_config_passes_and_prints_its_version(self):
        code, out, _ = self.run_cli("validate")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("configuration is valid", out)
        self.assertIn("sha256:", out)

    def test_a_milestone_with_no_date_is_reported_as_unknown_not_dropped(self):
        _, out, _ = self.run_cli("validate")
        self.assertIn("code-freeze: unknown", out)

    def test_validate_writes_nothing(self):
        before = sorted(os.listdir(self.home))
        self.run_cli("validate")
        self.assertEqual(sorted(os.listdir(self.home)),
                         sorted(before + ["release.json"]))
        self.assertFalse(os.path.exists(self.db))

    def test_a_bad_config_lists_every_problem_at_once_and_exits_four(self):
        path = os.path.join(self.home, "bad.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"release": {"id": "Not An Id"},
                       "jira": {"seeds": []},
                       "milestones": [{"name": "ga", "target": "soon"}]},
                      handle)
        code, out, err = self.run_cli("validate", config=path)
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertEqual(out, "")
        self.assertIn("release.id", err)
        self.assertIn("jira.seeds", err)
        self.assertIn("milestones[0].target", err)
        self.assertIn("release.name", err)

    def test_a_missing_file_is_an_error_and_not_a_traceback(self):
        code, _, err = self.run_cli("validate",
                                    config=os.path.join(self.home, "nope.json"))
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("no such file", err)
        self.assertNotIn("Traceback", err)

    def test_a_config_embedding_a_credential_is_refused(self):
        code, _, err = self.run_cli("validate", config=self.write_config(
            jira={"baseUrl": "https://user:pass@example.atlassian.net",
                  "seeds": [{"id": "s", "jql": "project = X"}]}))
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("must not embed a credential", err)
        self.assertIn("JIRA_API_TOKEN", err)


# --- collect --------------------------------------------------------------


class CollectTest(CliTest):
    def test_a_complete_run_exits_zero_and_summarizes_itself(self):
        code, out, _ = self.run_cli("collect")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("complete", out)
        self.assertIn("items observed  1", out)
        self.assertIn("gaps            none", out)
        self.assertTrue(os.path.exists(self.db))

    def test_a_partial_run_is_persisted_and_exits_one(self):
        self.world = {"search": {SEED_JQL: [fakejira.issue("RHOAIENG-1234",
                                                           issuetype="Epic")]},
                      "children": {}, "forbiddenChildren": ["RHOAIENG-1234"]}
        code, out, _ = self.run_cli("collect")
        self.assertEqual(code, cli.EXIT_PARTIAL)
        self.assertIn("partial", out)
        self.assertIn("forbidden", out)
        # Persisted, not discarded: a run that saw most of the release is the
        # most common useful result, and exit 1 is how it says so.
        code, listed, _ = self.run_cli("runs")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("partial", listed)

    def test_a_run_that_could_read_nothing_exits_three(self):
        self.world = {"forbiddenSearch": [SEED_JQL]}
        code, out, _ = self.run_cli("collect")
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("failed", out)

    def test_the_database_is_created_private_to_the_account(self):
        self.run_cli("collect")
        self.assertEqual(os.stat(self.db).st_mode & 0o777, 0o600)

    def test_a_dry_run_writes_nothing(self):
        code, out, _ = self.run_cli("collect", "--dry-run")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("nothing will be written", out)
        self.assertIn("would search", out)
        self.assertFalse(os.path.exists(self.db))
        self.assertFalse(os.path.exists(os.environ["EDI_HOME"]))

    def test_a_dry_run_names_the_seeds_it_would_query(self):
        _, out, _ = self.run_cli("collect", "--dry-run")
        self.assertIn(SEED_JQL, out)
        self.assertIn("release-scope", out)

    def test_re_running_the_same_run_id_replaces_it_rather_than_appending(self):
        self.run_cli("collect", "--run-id", "run-fixed")
        self.run_cli("collect", "--run-id", "run-fixed")
        _, listed, _ = self.run_cli("runs")
        self.assertEqual(listed.count("run-fixed"), 1)

    def test_two_runs_on_the_same_day_are_two_runs(self):
        self.run_cli("collect")
        self.run_cli("collect")
        _, listed, _ = self.run_cli("runs")
        self.assertEqual(len([line for line in listed.splitlines()
                              if line.startswith("run-")]), 2)

    def test_no_cache_means_no_payloads_on_disk(self):
        self.run_cli("collect", "--no-cache")
        cache = os.path.join(os.environ["EDI_HOME"], "releases")
        found = []
        for folder, _, filenames in os.walk(cache):
            if os.path.basename(folder) == "cache":
                found.extend(filenames)
        self.assertEqual(found, [])

    def test_collect_can_write_the_report_in_the_same_invocation(self):
        code, out, _ = self.run_cli("collect", "--report")
        self.assertEqual(code, cli.EXIT_OK)
        for extension in (".md", ".html", ".json", ".csv"):
            self.assertIn(extension, out)

    def test_an_absent_credential_is_named_once_rather_than_per_seed(self):
        # The real client, with nothing in the environment to authenticate it.
        cli.jira_source = lambda config: JiraClient(base_url=None, token=None)
        os.environ.pop("JIRA_API_TOKEN", None)
        code, _, err = self.run_cli("collect")
        self.assertEqual(err.count("no Jira credential is configured"), 1)
        self.assertIn("JIRA_API_TOKEN_FILE", err)
        self.assertNotEqual(code, cli.EXIT_OK)


# --- report and runs ------------------------------------------------------


class ReportCommandTest(CliTest):
    def test_report_writes_four_formats_and_names_where(self):
        self.run_cli("collect")
        code, out, _ = self.run_cli("report", "--out",
                                    os.path.join(self.home, "reports"))
        self.assertEqual(code, cli.EXIT_OK)
        written = sorted(os.listdir(os.path.join(self.home, "reports")))
        self.assertEqual([name.rsplit(".", 1)[1] for name in written],
                         ["csv", "html", "json", "md"])
        for name in written:
            self.assertIn(name, out)

    def test_a_single_format_can_be_printed_to_stdout(self):
        self.run_cli("collect")
        code, out, _ = self.run_cli("report", "--stdout", "json", "--out",
                                    os.path.join(self.home, "reports"))
        self.assertEqual(code, cli.EXIT_OK)
        loaded = json.loads(out)
        self.assertIn("collection", loaded)
        self.assertEqual(loaded["collection"]["completeness"], "complete")

    def test_reporting_a_partial_run_exits_one_rather_than_looking_clean(self):
        self.world = {"search": {SEED_JQL: [fakejira.issue("RHOAIENG-1234",
                                                           issuetype="Epic")]},
                      "children": {}, "forbiddenChildren": ["RHOAIENG-1234"]}
        self.run_cli("collect")
        code, _, _ = self.run_cli("report", "--out",
                                  os.path.join(self.home, "reports"))
        self.assertEqual(code, cli.EXIT_PARTIAL)

    def test_reporting_an_empty_database_refuses_rather_than_printing_zeroes(self):
        code, out, err = self.run_cli("report")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertEqual(out, "")
        self.assertIn("no collection run is stored", err)
        self.assertIn("edi collect", err)

    def test_runs_on_an_empty_database_says_so(self):
        code, out, _ = self.run_cli("runs")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("no collection runs", out)

    def test_a_locked_database_is_a_readable_error_and_not_a_traceback(self):
        # What a second collector hits while the first holds the write lock.
        import sqlite3

        self.run_cli("collect")
        holder = sqlite3.connect(self.db, timeout=0)
        self.addCleanup(holder.close)
        holder.execute("BEGIN EXCLUSIVE")

        code, out, err = self.run_cli("collect")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("locked", err)
        self.assertIn("another collection is probably running", err)
        self.assertNotIn("Traceback", err + out)

    def test_runs_reports_completeness_and_counts_per_run(self):
        self.run_cli("collect", "--run-id", "run-one")
        _, out, _ = self.run_cli("runs")
        self.assertIn("run-one", out)
        self.assertIn("completeness", out)
        self.assertIn("unreachable", out)


class BriefCommandTest(CliTest):
    def test_brief_writes_four_formats_beside_the_report(self):
        self.run_cli("collect")
        folder = os.path.join(self.home, "briefings")
        code, out, _ = self.run_cli("brief", "--out", folder)
        self.assertEqual(code, cli.EXIT_OK)
        written = sorted(os.listdir(folder))
        self.assertEqual([name.rsplit(".", 1)[1] for name in written],
                         ["csv", "html", "json", "md"])
        for name in written:
            self.assertIn("-briefing.", name,
                          "a briefing must not overwrite the report")
            self.assertIn(name, out)

    def test_the_briefing_can_be_printed_to_stdout(self):
        self.run_cli("collect")
        code, out, _ = self.run_cli("brief", "--stdout", "markdown",
                                    "--out", os.path.join(self.home, "b"))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("## In brief", out)
        self.assertIn("1. What the data shows", out)

    def test_briefing_a_partial_run_exits_one_and_says_so_in_its_first_claim(self):
        self.world = {"search": {SEED_JQL: [fakejira.issue("RHOAIENG-1234",
                                                           issuetype="Epic")]},
                      "children": {}, "forbiddenChildren": ["RHOAIENG-1234"]}
        self.run_cli("collect")
        code, out, _ = self.run_cli("brief", "--stdout", "markdown",
                                    "--out", os.path.join(self.home, "b"))
        self.assertEqual(code, cli.EXIT_PARTIAL)
        self.assertIn("This run was partial", out)
        self.assertIn("a floor, not a total", out)

    def test_briefing_an_empty_database_refuses_rather_than_briefing_zeroes(self):
        code, out, err = self.run_cli("brief")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertEqual(out, "")
        self.assertIn("no collection run is stored", err)


# --- the two standing guarantees ------------------------------------------


class SecrecyTest(CliTest):
    def test_no_command_at_any_verbosity_prints_anything_token_shaped(self):
        token_file = os.path.join(self.home, "token")
        with open(token_file, "w", encoding="utf-8") as handle:
            handle.write(SENTINEL_TOKEN + "\n")
        os.environ["JIRA_API_TOKEN_FILE"] = token_file

        commands = (["validate"], ["collect", "--dry-run"], ["collect"],
                    ["collect", "--report"], ["report"], ["brief"],
                    ["runs"])
        for command in commands:
            for verbosity in ([], ["-v"]):
                _, out, err = self.run_cli(*(command + verbosity))
                for stream, text in (("stdout", out), ("stderr", err)):
                    self.assertNotIn(SENTINEL_TOKEN, text,
                                     f"{command}{verbosity} {stream}")
                    self.assertNotIn(token_file, text,
                                     f"{command}{verbosity} {stream}")

    def test_a_written_report_carries_no_credential_either(self):
        self.run_cli("collect")
        folder = os.path.join(self.home, "reports")
        self.run_cli("report", "--out", folder)
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                self.assertNotIn(SENTINEL_TOKEN, handle.read(), name)


class UsageTest(CliTest):
    def test_no_subcommand_prints_help_and_exits_two(self):
        code, out, _ = self.run_cli(config=False)
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("validate", out)
        self.assertIn("Exit codes", out)

    def test_the_exit_codes_are_documented_in_the_help(self):
        _, out, _ = self.run_cli(config=False)
        for code in ("0 complete", "1 partial", "3 failed"):
            self.assertIn(code, out)

    def usage_error(self, *argv):
        """argparse writes its own usage to the real stderr and exits."""
        captured, sys.stderr = sys.stderr, io.StringIO()
        try:
            with self.assertRaises(SystemExit) as caught:
                cli.main(list(argv), out=io.StringIO(), err=io.StringIO())
        finally:
            sys.stderr = captured
        return caught.exception.code

    def test_an_unknown_subcommand_is_an_argparse_usage_error(self):
        self.assertEqual(
            self.usage_error("teleport", "--config", self.write_config()),
            cli.EXIT_USAGE)

    def test_an_unknown_report_format_is_refused_before_anything_runs(self):
        self.assertEqual(
            self.usage_error("report", "--config", self.write_config(),
                             "--format", "powerpoint"),
            cli.EXIT_USAGE)


if __name__ == "__main__":
    unittest.main()
