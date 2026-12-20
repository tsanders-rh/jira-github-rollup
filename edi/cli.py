"""`edi` — the command line.

Five subcommands, no interactive state, no daemon:

    edi validate --config <file>
    edi collect  --config <file> [--dry-run]
    edi report   --config <file> [--run-id ID]
    edi brief    --config <file> [--run-id ID]
    edi runs     --config <file>

Three things this file is responsible for and nothing else is:

**Exit codes carry the outcome.** A partial collection is persisted and exits
`1`, distinct from a failed one at `3`. A scheduled job that treats any
non-zero as broken would otherwise discard the most common useful result —
a run that saw most of the release and said which part it missed.

**Nothing is printed that could be a credential.** The token is never read
here, never formatted, and never echoed back; `--verbose` adds progress
lines, not request dumps. Raw payloads go to the cache.

**The database is left consistent.** `Store.record` is one transaction, and
the report is rendered only after the run is committed, so an interruption
leaves either the previous run or this one — never half of this one.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys

from . import collect as collect_mod
from . import config as config_mod
from . import lifecycle
from . import paths
from .errors import ConfigError, EdiError
from . import report as report_mod
from .sources.github import GithubSource
from .sources.jira import JiraClient
from .store import Store, SchemaTooNew

#: Exit codes. `2` is left to argparse for a usage error.
EXIT_OK = 0
EXIT_PARTIAL = 1
EXIT_USAGE = 2
EXIT_FAILED = 3
EXIT_ERROR = 4

_COMPLETENESS_EXIT = {"complete": EXIT_OK, "partial": EXIT_PARTIAL,
                      "failed": EXIT_FAILED}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="edi",
        description="Engineering delivery intelligence: collect a release "
                    "graph from Jira and GitHub, and report what the data "
                    "establishes. Read-only against both systems.",
        epilog="Exit codes: 0 complete, 1 partial, 2 usage, 3 failed, "
               "4 configuration or runtime error.",
    )
    sub = parser.add_subparsers(dest="command")

    def common(name, help_text):
        child = sub.add_parser(name, help=help_text)
        child.add_argument("--config", required=True,
                           help="path to the release configuration JSON")
        child.add_argument("--db", default=None,
                           help="database path (default: per release, under "
                                "$EDI_HOME or ~/.jira-github-rollup/edi)")
        child.add_argument("-v", "--verbose", action="store_true",
                           help="progress lines on stderr. Never request "
                                "contents, never credentials")
        return child

    common("validate", "check a release configuration and print its version")

    collect = common("collect", "run one collection and persist it")
    collect.add_argument("--dry-run", action="store_true",
                         help="print what would be fetched; write nothing")
    collect.add_argument("--run-id", default=None,
                         help="reuse a run id; re-committing one replaces that "
                              "run's rows and leaves every other run alone")
    collect.add_argument("--trigger", default="manual",
                         choices=("manual", "scheduled"))
    collect.add_argument("--no-cache", action="store_true",
                         help="do not write raw payloads to the local cache")
    collect.add_argument("--report", action="store_true",
                         help="also write the report for the run just made")

    report = common("report", "render the report for a stored run")
    report.add_argument("--run-id", default=None,
                        help="default: the most recent run for this release")
    report.add_argument("--format", action="append", dest="formats",
                        choices=sorted(report_mod.FORMATS),
                        help="repeatable; default is all four")
    report.add_argument("--out", default=None,
                        help="directory to write into (default: per release)")
    report.add_argument("--baseline", default=None,
                        help="what to compare against: previous, yesterday, "
                             "first, <n>-days, YYYY-MM-DD or a run id "
                             "(default: the release config, else previous)")
    report.add_argument("--stdout", default=None,
                        choices=sorted(report_mod.FORMATS),
                        help="also print this format to stdout")

    brief = common("brief", "render the short daily briefing for a stored run")
    brief.add_argument("--run-id", default=None,
                       help="default: the most recent run for this release")
    brief.add_argument("--format", action="append", dest="formats",
                       choices=sorted(report_mod.briefing.FORMATS),
                       help="repeatable; default is all four")
    brief.add_argument("--out", default=None,
                       help="directory to write into (default: per release)")
    brief.add_argument("--baseline", default=None,
                       help="what to compare against: previous, yesterday, "
                            "first, <n>-days, YYYY-MM-DD or a run id "
                            "(default: the release config, else previous)")
    brief.add_argument("--stdout", default=None,
                       choices=sorted(report_mod.briefing.FORMATS),
                       help="also print this format to stdout")

    runs = common("runs", "list stored collection runs")
    runs.add_argument("--limit", type=int, default=20)

    return parser


def main(argv=None, out=None, err=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    out = out or sys.stdout
    err = err or sys.stderr

    if not args.command:
        parser.print_help(out)
        return EXIT_USAGE

    try:
        config = config_mod.load(args.config)
    except ConfigError as exc:
        # The validator's own rendering: a JSON path and the offending value
        # per problem. No traceback reaches the user.
        err.write(exc.render() + "\n")
        return EXIT_ERROR

    try:
        handler = {"validate": _validate, "collect": _collect,
                   "report": _report, "brief": _brief,
                   "runs": _runs}[args.command]
        return handler(args, config, out, err)
    except (SchemaTooNew, report_mod.ReportError, EdiError) as exc:
        err.write(f"edi: {exc}\n")
        return EXIT_ERROR
    except sqlite3.OperationalError as exc:
        # Most often a second collector holding the write lock. The run that
        # lost is rolled back whole, so this is a reason to retry rather than
        # a database to repair — say that instead of a traceback.
        err.write(f"edi: the database at {_database_path(args, config)} could "
                  f"not be used: {exc}\n")
        if "locked" in str(exc):
            err.write("edi: another collection is probably running. Nothing "
                      "was half-written; re-run when it finishes, or pass "
                      "--db to use a different database.\n")
        return EXIT_ERROR


# --- subcommands ----------------------------------------------------------


def _validate(args, config, out, err):
    out.write(f"{config.release_id}: configuration is valid\n")
    out.write(f"  name            {config.name}\n")
    out.write(f"  config version  {config.version_hash}\n")
    out.write(f"  seeds           {len(config.seeds)}\n")
    for seed in config.seeds:
        out.write(f"    - {seed['id']} [{seed.get('role', 'direct')}] "
                  f"{seed['jql']}\n")
    out.write(f"  milestones      {len(config.milestones)}\n")
    for milestone in config.milestones:
        target = milestone["target"] or "unknown"
        out.write(f"    - {milestone['name']}: {target} ({milestone['kind']})\n")
    out.write(f"  github orgs     {', '.join(config.organizations) or 'none'}\n")
    out.write(f"  github repos    "
              f"{', '.join(config.repositories) or 'any in the orgs above'}\n")
    # `create=False`: checking a configuration is not a reason to create a
    # directory tree for a release nobody has collected yet.
    out.write(f"  database        {_database_path(args, config, create=False)}\n")
    return EXIT_OK


def jira_source(config):
    """The Jira client for a run. A seam, so a test never needs a network.

    The credential is read inside `JiraClient` from the environment and is not
    passed through this module, which is the simplest way to guarantee it is
    never in anything printed here.
    """
    return JiraClient(base_url=config.jira_base_url)


def github_source(config):
    """The GitHub adapter for a run. The same seam, for the same reason."""
    return GithubSource(config)


def _collect(args, config, out, err):
    jira = jira_source(config)
    github = github_source(config)

    if args.dry_run:
        return _dry_run(args, config, jira, out)

    if not jira.configured:
        # Said once, plainly, rather than as a wall of identical auth gaps.
        err.write(
            "edi: no Jira credential is configured, so every seed will be "
            "recorded as a gap. Set JIRA_API_TOKEN_FILE (preferred) or "
            "JIRA_API_TOKEN; the site comes from jira.baseUrl in the "
            "configuration.\n")

    cache = None if args.no_cache else collect_mod.open_cache(config)
    collector = collect_mod.Collector(config, jira=jira, github=github,
                                      cache=cache)
    if args.verbose:
        err.write(f"edi: collecting {config.release_id} "
                  f"from {len(config.seeds)} seed(s)\n")

    collection = collector.run(trigger=args.trigger, run_id=args.run_id)

    with Store(_database_path(args, config)) as store:
        store.register_release(config)
        store.record(collection)
        _print_summary(collection.summary(), out)
        # After the run is stored and before anything is rendered. The
        # lifecycle is advanced exactly here, once per collection: `edi
        # report` reads it and never moves it, so re-rendering a run cannot
        # age a finding or close one.
        _print_lifecycle(
            lifecycle.advance(store, config, store.run(collection.run_id)),
            out)
        if args.report:
            report = report_mod.build(store, config, run_id=collection.run_id)
            written = report_mod.write(report, _report_dir(args, config))
            for name in sorted(written):
                out.write(f"  {name:<9} {written[name]}\n")

    return _COMPLETENESS_EXIT[collection.completeness]


def _dry_run(args, config, jira, out):
    """What would be fetched, and nothing written anywhere."""
    out.write(f"dry run — {config.release_id}: nothing will be written\n")
    out.write(f"  jira base url   {config.jira_base_url or 'not configured'}\n")
    out.write(f"  jira credential "
              f"{'present' if jira.configured else 'absent'}\n")
    out.write("  would search:\n")
    for seed in config.seeds:
        out.write(f"    - {seed['id']}: {seed['jql']}\n")
    out.write("  would follow children by parent link, one JQL per expanded "
              "issue\n")
    policy = config.traversal
    out.write(f"  traversal       depth {policy['maxDepth']}, "
              f"children/node {policy['maxChildrenPerNode']}, "
              f"nodes {policy['maxNodes']}\n")
    out.write(f"  follows         "
              f"jira children {policy['followJiraChildren']}, "
              f"jira remote links {policy['followJiraRemoteLinks']}, "
              f"github sub-issues {policy['followGithubSubIssues']}, "
              f"github timeline {policy['followGithubTimeline']}\n")
    out.write("  github scope:\n")
    out.write(f"    - organizations: {', '.join(config.organizations) or 'none'}\n")
    out.write(f"    - repositories:  "
              f"{', '.join(config.repositories) or 'any in those orgs'}\n")
    for mapping in config.mappings:
        out.write(f"    - mapped: {mapping['jira']} -> {mapping['github']} "
                  f"(approved by {mapping.get('approvedBy')})\n")
    out.write(f"  would write to  {_database_path(args, config, create=False)}\n")
    out.write("  would write raw payloads to "
              f"{paths.cache_dir(config.release_id)}\n")
    return EXIT_OK


def _report(args, config, out, err):
    with Store(_database_path(args, config, create=False), create=False) as store:
        report = report_mod.build(store, config, run_id=args.run_id,
                                  baseline=args.baseline)
        folder = _report_dir(args, config)
        written = report_mod.write(report, folder, formats=args.formats)
        if args.stdout:
            out.write(report_mod.render_all(report, [args.stdout])[args.stdout])
        else:
            for name in sorted(written):
                out.write(f"{name:<9} {written[name]}\n")
        completeness = report["collection"]["completeness"]
    return _COMPLETENESS_EXIT.get(completeness, EXIT_ERROR)


def _brief(args, config, out, err):
    """The same run as `report`, in six sections and a word budget.

    It exits on the collection's completeness exactly as `report` does. A
    briefing from a partial run is worth reading and says so in its first
    claim; a scheduled job still needs the exit code to know.
    """
    with Store(_database_path(args, config, create=False), create=False) as store:
        report = report_mod.build(store, config, run_id=args.run_id,
                                  baseline=args.baseline)
        brief = report_mod.briefing.build(report)
        written = report_mod.briefing.write(brief, _report_dir(args, config),
                                            formats=args.formats)
        if args.stdout:
            out.write(report_mod.briefing.render_all(
                brief, [args.stdout])[args.stdout])
        else:
            for name in sorted(written):
                out.write(f"{name:<9} {written[name]}\n")
        completeness = report["collection"]["completeness"]
    return _COMPLETENESS_EXIT.get(completeness, EXIT_ERROR)


def _runs(args, config, out, err):
    with Store(_database_path(args, config, create=False), create=False) as store:
        rows = store.runs(config.release_id, limit=args.limit)
    if not rows:
        out.write("no collection runs are stored for this release\n")
        return EXIT_ERROR
    out.write(f"{'run':<28} {'started':<22} {'completeness':<13} "
              f"{'observed':>8} {'unreachable':>12} {'gaps':>5}\n")
    for row in rows:
        out.write(f"{row['run_id']:<28} {row['started_at']:<22} "
                  f"{row['completeness']:<13} {row['items_observed']:>8} "
                  f"{row['items_unreachable']:>12} {row['gap_count']:>5}\n")
    return EXIT_OK


# --- helpers --------------------------------------------------------------


def _print_summary(summary, out):
    out.write(f"run {summary['runId']}: {summary['completeness']}\n")
    out.write(f"  collected at    {summary['collectedAt']}\n")
    out.write(f"  config version  {summary['configVersion']}\n")
    out.write(f"  items observed  {summary['itemsObserved']}\n")
    out.write(f"  unreachable     {summary['itemsUnreachable']}\n")
    gaps = summary["gapsByReason"]
    out.write("  gaps            "
              + (", ".join(f"{name} {value}" for name, value in sorted(gaps.items()))
                 if gaps else "none")
              + "\n")
    out.write(f"  requests        jira {summary['requests'].get('jira', 0)}, "
              f"github {summary['requests'].get('github', 0)}\n")
    if summary["truncated"]:
        out.write("  truncated       yes — a traversal ceiling was reached\n")


def _print_lifecycle(summary, out):
    """What the collection did to the findings already on the books.

    `unobservable` is printed whenever it is non-zero and the others only
    when they are, because it is the one a reader would otherwise assume
    away: findings that went quiet because nobody could look at them are the
    ones most likely to be mistaken for progress.
    """
    if not summary["advanced"]:
        out.write(f"  findings        not advanced — {summary['reason']}\n")
        return
    parts = [f"{len(summary[name])} {name}" for name in
             ("opened", "reopened", "redefined", "resolved", "persisting")
             if summary[name]]
    parts.append(f"{len(summary['unobservable'])} unobservable")
    out.write(f"  findings        {summary['tracked']} tracked — "
              + ", ".join(parts) + "\n")
    if summary["unobservable"]:
        out.write("                  an unobservable finding was not "
                  "re-checked this run; it is not resolved\n")


def _database_path(args, config, create=True):
    if args.db:
        return os.path.expanduser(args.db)
    return paths.database(config.release_id, create=create)


def _report_dir(args, config):
    folder = getattr(args, "out", None)
    if folder:
        return os.path.expanduser(folder)
    return paths.report_dir(config.release_id, create=True)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
