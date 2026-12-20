"""What changed between one run and a named baseline.

A delivery report that says "12 items changed" is not worth reading. This
module produces typed changes against a baseline the reader chose, and it is
built around four refusals.

**It never presents the first collection as change.** With one run stored, the
comparison reports `no-baseline` and says so in a sentence. A release whose
whole scope appears as "added" on day one trains the reader to ignore the
section.

**It never calls a disappearance a removal unless the run could see.** Scope
retires on the evidence of a complete collection. When the subject run is
partial, items it did not observe are listed as not assessed, with the reason,
and no `removed` change is produced for them. Not looking is not finding
nothing — the same rule the relationship table exists for.

**It never calls an item that went unreadable a removal.** An item present in
both runs whose access went from `ok` to anything else is `access-lost`, which
is a data-confidence fact, not a scope fact.

**It never treats scope leaving as work finishing.** A `removed` change carries
the last completion state that was observed, labelled as last known, and
produces no status change. An item can leave a release unfinished and that is
exactly what the reader needs to see.

Materiality is a configuration decision, not a judgement made here. Every
change is counted; only the ones the release config calls material are
eligible to drive a notification. The default set is the changes that alter
what is in the release or whether it is done — a retitled issue is a real
change and is still not a reason to wake anybody.
"""

from __future__ import annotations

from datetime import timedelta

from . import model
from ._jgr import util as _util
from .report import rollup as _rollup

#: Changes that are material unless the configuration says otherwise. The
#: split is "does this change what we are delivering, or whether we can see
#: it" against "does this change how it is described or who holds it".
DEFAULT_MATERIAL_KINDS = (
    "added",
    "removed",
    "access-lost",
    "access-restored",
    "reopened",
    "status-changed",
    "parent-changed",
    "fix-version-changed",
)

#: Completion states that mean the item was closed. A move out of one of these
#: into an open state is `reopened` rather than another status change.
_CLOSED = ("completed", "no-reason-recorded", "not-planned")

#: The comparison's own three states, which are not the item's. Defined in
#: `model` so the renderers can read them without importing this module.
AVAILABLE = model.BASELINE_AVAILABLE
UNAVAILABLE = model.BASELINE_UNAVAILABLE
NO_BASELINE = model.NO_BASELINE


# --- baseline selection ---------------------------------------------------


def resolve_baseline(store, release_id, run, spec):
    """`(run_row | None, state, reason)` for one baseline spec.

    `no-baseline` and `unavailable` are different answers: the first says the
    history does not go back far enough to compare anything, the second says
    it does but not as far as this request.
    """
    kind = model.baseline_kind(spec)
    if kind is None:
        return None, UNAVAILABLE, (
            f"{spec!r} is not a baseline this build understands. Use "
            + ", ".join(model.BASELINE_NAMES)
            + ", <n>-days, YYYY-MM-DD or a run id.")

    oldest = store.first_run(release_id)
    if oldest is None or oldest["run_id"] == run["run_id"]:
        return None, NO_BASELINE, (
            "this is the first stored collection of the release, so there is "
            "nothing to compare it against. Nothing below is new; it is the "
            "first time any of it was looked at.")

    found = _select(store, release_id, run, spec, kind)
    if found is None or found["run_id"] == run["run_id"]:
        return None, UNAVAILABLE, (
            f"no run matches the baseline {spec!r}. The oldest stored run for "
            f"this release started at {oldest['started_at']}.")
    return found, AVAILABLE, None


def _select(store, release_id, run, spec, kind):
    started = run["started_at"]
    if kind == "previous":
        return store.run_before(release_id, started, run["run_id"])
    if kind == "first":
        return store.first_run(release_id)
    if kind == "run":
        found = store.run(spec.strip())
        return found if found and found["release_id"] == release_id else None

    moment = _util.parse_iso(started)
    if moment is None:
        return None
    if kind == "yesterday":
        # Midnight UTC on the subject's own day, so the second collection of a
        # morning still compares against the day before rather than against
        # the first one. `previous` is the baseline for that.
        cutoff = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    elif kind == "days":
        cutoff = moment - timedelta(days=model.baseline_days(spec))
    else:  # a pinned date: the last run that had happened by the end of it
        cutoff = _util.parse_iso(spec.strip() + "T00:00:00Z") + timedelta(days=1)
    return store.run_before(release_id, _util.iso(cutoff))


# --- the comparison -------------------------------------------------------


def build(store, config, run, spec=None):
    """The change block for one run. Never raises on missing history."""
    requested = spec or config.change_detection["baseline"]
    baseline, state, reason = resolve_baseline(
        store, run["release_id"], run, requested)

    block = {
        "subject": _run_brief(run),
        "baseline": {
            "requested": requested,
            "state": state,
            "reason": reason,
            "run": _run_brief(baseline) if baseline else None,
        },
        "materiality": _materiality(config),
        "changes": [],
        "counts": {kind: 0 for kind in model.CHANGE_KINDS},
        "total": 0,
        "material": 0,
        "immaterial": 0,
        "notAssessed": [],
        "caveats": [],
    }
    if baseline is None:
        return block

    rules = block["materiality"]
    labels = _membership_labels(store, run["release_id"])
    before_rows, before_parent = _snapshot(store, baseline)
    after_rows, after_parent = _snapshot(store, run)

    complete = run["completeness"] == "complete"
    changes = []
    for item_id in sorted(set(before_rows) | set(after_rows)):
        before = before_rows.get(item_id)
        after = after_rows.get(item_id)
        info = labels.get(item_id, {"role": "", "commitment": "unknown"})
        if before is None:
            changes.append(_added(item_id, after, info))
        elif after is None:
            if complete:
                changes.append(_removed(item_id, before, info))
            else:
                block["notAssessed"].append({
                    "itemId": item_id,
                    "key": _key(before),
                    "reason": "this run did not observe it and the run is "
                              "partial, so it may have left the release or "
                              "may simply not have been read",
                })
        else:
            changes.extend(_compare_item(
                item_id, before, after, info,
                before_parent.get(item_id), after_parent.get(item_id)))

    for change in changes:
        change["material"] = _is_material(change, rules)
    changes.sort(key=lambda change: (model.CHANGE_KINDS.index(change["kind"]),
                                     change["itemId"]))

    block["changes"] = changes
    block["total"] = len(changes)
    for change in changes:
        block["counts"][change["kind"]] += 1
    block["material"] = sum(1 for change in changes if change["material"])
    block["immaterial"] = block["total"] - block["material"]
    block["caveats"] = _caveats(run, baseline, block)
    return block


def _snapshot(store, run):
    rows = {row["item_id"]: row for row in store.states(run["run_id"])}
    relationships = store.relationships(run["run_id"], state="present")
    return rows, _rollup.containment(rows, relationships).primary


def _compare_item(item_id, before, after, info, before_parent, after_parent):
    """Every typed change between two observations of the same item."""
    out = []
    readable_before = before["access"] == "ok"
    readable_after = after["access"] == "ok"

    if readable_before and not readable_after:
        return [_change("access-lost", item_id, before, info,
                        before["access"], after["access"],
                        "this run could not read it, so nothing below is a "
                        "claim about its progress")]
    if readable_after and not readable_before:
        return [_change("access-restored", item_id, after, info,
                        before["access"], after["access"],
                        "readable again; its status is observed rather than "
                        "carried forward")]
    if not readable_after:
        # Unreadable in both runs. There is no second fact to report.
        return []

    was = _rollup.completion_state(before)
    now = _rollup.completion_state(after)
    if was in _CLOSED and now in ("open", "reopened"):
        out.append(_change("reopened", item_id, after, info, was, now,
                           "closed at the baseline and open now"))
    elif (before["status_category"] != after["status_category"]
          or (before["status_name"] or "") != (after["status_name"] or "")):
        out.append(_change("status-changed", item_id, after, info,
                           before["status_name"] or before["status_category"],
                           after["status_name"] or after["status_category"],
                           f"{was} to {now}"))

    if before_parent != after_parent:
        out.append(_change("parent-changed", item_id, after, info,
                           before_parent or "none", after_parent or "none",
                           "where it rolls up changed, so subtree counts are "
                           "not comparable item for item"))

    if (before["fix_versions"] or "") != (after["fix_versions"] or ""):
        out.append(_change("fix-version-changed", item_id, after, info,
                           _names(before["fix_versions"]),
                           _names(after["fix_versions"]),
                           "the release target recorded on the item changed"))

    if (before["assignee"] or "") != (after["assignee"] or ""):
        out.append(_change("reassigned", item_id, after, info,
                           before["assignee"] or "unassigned",
                           after["assignee"] or "unassigned", None))

    if (before["priority"] or "") != (after["priority"] or ""):
        out.append(_change("reprioritized", item_id, after, info,
                           before["priority"] or "none",
                           after["priority"] or "none", None))

    retitled = (before["title"] or "") != (after["title"] or "")
    # The content hash, never the evidence hash: the evidence hash moves when
    # a child appears, and the child's own `added` is where that belongs.
    moved = (before["content_hash"] and after["content_hash"]
             and before["content_hash"] != after["content_hash"])
    if retitled:
        out.append(_change("content-changed", item_id, after, info,
                           before["title"], after["title"],
                           "the title changed"))
    elif moved and not out:
        out.append(_change(
            "content-changed", item_id, after, info, None, None,
            "the issue type, the labels or the resolution date changed"))
    return out


def _added(item_id, after, info):
    return _change("added", item_id, after, info, None,
                   _rollup.completion_state(after),
                   "first observed in this run. Whether it is new work or "
                   "newly visible work is not something a diff can tell")


def _removed(item_id, before, info):
    return _change("removed", item_id, before, info,
                   _rollup.completion_state(before), None,
                   "observed at the baseline and not in this complete run. "
                   "This is scope leaving the release, not work finishing; "
                   "the state shown is the last one observed")


def _change(kind, item_id, row, info, before, after, detail):
    return {
        "kind": kind,
        "itemId": item_id,
        "key": _key(row),
        "title": row["title"],
        "url": row["url"],
        "system": row["system"],
        "role": info["role"],
        "commitment": info["commitment"],
        "from": before,
        "to": after,
        "detail": detail,
    }


# --- materiality ----------------------------------------------------------


def _materiality(config):
    block = config.change_detection["materiality"]
    return {
        "kinds": list(block["kinds"] if block["kinds"] is not None
                      else DEFAULT_MATERIAL_KINDS),
        "roles": list(block["roles"] if block["roles"] is not None
                      else model.MEMBERSHIP_ROLES),
        "commitments": list(block["commitments"]
                            if block["commitments"] is not None
                            else model.COMMITMENTS),
    }


def _is_material(change, rules):
    """Immaterial is not hidden. It is counted and excluded from notification."""
    if change["kind"] not in rules["kinds"]:
        return False
    if change["role"] and change["role"] not in rules["roles"]:
        return False
    return (change["commitment"] or "unknown") in rules["commitments"]


# --- context --------------------------------------------------------------


def _caveats(run, baseline, block):
    out = []
    if baseline["completeness"] != "complete":
        out.append(
            f"The baseline run {baseline['run_id']} was {baseline['completeness']}. "
            "A difference against it may be something that run could not read "
            "rather than something that moved.")
    if run["completeness"] != "complete":
        count = len(block["notAssessed"])
        one = count == 1
        out.append(
            f"This run is {run['completeness']}, so no scope was retired. The "
            f"{count} item{'' if one else 's'} seen at the baseline and not "
            f"seen here {'is' if one else 'are'} listed as not assessed, not "
            "as removed.")
    if run["config_version"] != baseline["config_version"]:
        out.append(
            "The release configuration changed between the two runs "
            f"({baseline['config_version']} to {run['config_version']}). "
            "Some differences may be a change in how scope is defined rather "
            "than a change in the work.")
    return out


def _membership_labels(store, release_id):
    """Role and commitment per item, including scope that is no longer current.

    `current_only=False` on purpose: an item that left the release still needs
    a label, and the one that matters is the one it had while it was in.
    """
    labels = {}
    for row in store.memberships(release_id, current_only=False):
        held = labels.setdefault(row["item_id"],
                                 {"role": row["role"],
                                  "commitment": row["commitment"]})
        if row["role"] == "direct":
            held["role"] = "direct"
            held["commitment"] = row["commitment"]
    return labels


def _run_brief(run):
    return {
        "runId": run["run_id"],
        "startedAt": run["started_at"],
        "collectedAt": run["finished_at"] or run["started_at"],
        "completeness": run["completeness"],
        "configVersion": run["config_version"],
    }


def _key(row):
    if row["system"] == "github" and row["repo"]:
        return f"{row['repo']}#{row['item_key']}"
    return row["item_key"]


def _names(raw):
    """A stored JSON name list, rendered for a report cell."""
    import json

    if not raw:
        return "none"
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return str(raw)
    return ", ".join(str(name) for name in parsed) if parsed else "none"
