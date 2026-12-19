"""Where EDI keeps things on disk.

The same root the skill already uses — `~/.jira-github-rollup/`, overridable
with `$JGR_HOME` — because constraint 5 names exactly one directory outside
Jira and adding a second would be a change to it rather than a convenience.
`$EDI_HOME` overrides further for anyone who wants the two separated.

Everything under here is internal delivery data: issue titles, owners, release
scope, and a Jira token if one is kept in a file. It is outside the repository
and git-ignored, which keeps it out of a commit; the `0o700` below is what
keeps it off other accounts on the machine. Neither is encryption.
"""

from __future__ import annotations

import os

from ._jgr import cache as _cache


def home():
    override = os.environ.get("EDI_HOME")
    if override:
        return os.path.expanduser(override)
    return os.path.join(_cache.home(), "edi")


def release_dir(release_id, create=False):
    path = os.path.join(home(), "releases", _cache.slug(release_id))
    if create:
        os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def database(release_id, create=False):
    return os.path.join(release_dir(release_id, create=create), "delivery.db")


def report_dir(release_id, create=False):
    path = os.path.join(release_dir(release_id, create=create), "reports")
    if create:
        os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def cache_dir(release_id, create=False):
    """Raw API payloads. Disposable, overwritten freely, never in context."""
    path = os.path.join(release_dir(release_id, create=create), "cache")
    if create:
        os.makedirs(path, mode=0o700, exist_ok=True)
    return path
