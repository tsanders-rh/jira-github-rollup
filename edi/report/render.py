"""Four renderings of one report, and the check that holds them together.

The renderers take the assembled report and add no arithmetic of their own.
`cross_check` then proves they agree: a Markdown summary saying nine done
beside an HTML table saying eight destroys trust in both, and nothing
downstream would catch it.

Three presentation rules, enforced rather than advised:

- **Nothing unobservable renders as `0`, as absent, or as green.** An unknown
  count prints the word; an unknown ratio prints `unknown (no observable
  denominator)`; an unreadable item prints its access state.
- **The collection block appears in every format, including CSV**, where it is
  carried as columns on every row rather than a preamble a reader can scroll
  past or a parser can drop.
- **No composite score.** Progress, risk and data confidence are three
  sections and are never reduced to one number or one colour.
"""

from __future__ import annotations

import csv
import html
import io
import json

from .. import model
from . import focus as focus_mod
from . import rollup as rollup_mod
from .rollup import COMPLETION_LABELS, COMPLETION_STATES
from .tally import STATUS_LABELS, STATUS_ORDER, counts_row

UNKNOWN = "unknown"

#: The three categories that are assertions about delivery, and the two that
#: are assertions about the record. They render in different sections and are
#: never added together.
RISK_CATEGORIES = ("confirmed-risk", "potential-risk", "blocker")
CONFIDENCE_CATEGORIES = ("planning-gap", "data-quality")


def risk_note(report):
    """The sentence the risk section always carries, in every format.

    It states the two numbers that make the section readable: how many risk
    findings fired, and how many rules were in a position to fire at all. A
    section listing three risks out of eleven rules that ran means something
    different from three out of four, and a reader cannot infer the second
    number from anything else on the page.

    `cross_check` asserts this string verbatim, so no rendering can drop it
    and leave a blank section that reads as "no risk".
    """
    counts = report["rules"]["counts"]
    risks = sum(report["findingsByCategory"][name]
                for name in RISK_CATEGORIES)
    return (
        f"{risks} delivery-risk finding(s), from {counts['evaluated']} rule(s) "
        f"that could be evaluated. {counts['unobservable']} could not be: the "
        f"data they need was not collected. {counts['insufficient-history']} "
        f"need more collection history. {counts['disabled']} are switched off. "
        "A rule that could not run is not a rule that passed.")


def lifecycle_note(report):
    """The sentence the finding-duration block always carries.

    Like `risk_note`, it is asserted verbatim by `cross_check`, because the
    number that matters most here is the one nobody would think to look for:
    how many findings this run could not re-check. Those disappear from the
    risk table — nothing detected them — and a section that did not count
    them would read as a quiet morning.
    """
    block = report["lifecycle"]
    if not block["advanced"]:
        # The reason is written to follow a dash in the CLI's one-line
        # summary, so it starts lower case. Here it is a paragraph.
        reason = block["reason"]
        return reason[:1].upper() + reason[1:]
    counts = block["counts"]
    tail = (" — those are listed below rather than dropped"
            if counts["unobservable"] else "")
    return (
        f"{block['tracked']} finding(s) tracked across runs: {counts['open']} "
        f"open, {counts['acknowledged']} acknowledged, {counts['reopened']} "
        f"reopened, {counts['resolved']} resolved this run, and "
        f"{counts['unobservable']} this run could not re-check{tail}. A "
        "finding this run could not look for is unobservable, never "
        "resolved.")


def blocker_note(report):
    """The sentence the blockers section always carries, in every format.

    Asserted verbatim by `cross_check`, and it carries the distinction the
    whole dependency layer exists to preserve: a blockage somebody declared
    with a link type and a blockage somebody mentioned in a sentence are
    counted separately and named differently, here and in the table below.
    """
    block = report["tally"]["blockers"]
    return (
        f"{block['observed']} dependency claim(s) observed: "
        f"{block['declared']} declared blocked via a link type, "
        f"{block['mentioned']} mentioned as blocked in prose. "
        f"{block['blockedDirect']} item(s) in direct scope are waiting on "
        f"something unfinished and {block['unknownDirect']} on something this "
        f"run could not read. {block['unresolvedTargets']} reference(s) point "
        "outside what was collected and are kept, not dropped. A prose "
        "mention is not a declared dependency and is never counted as one.")


def blocker_text(entry, blocker):
    """One line for one blockage, asserted verbatim in both prose formats.

    The provenance and the confidence are in the line itself rather than in a
    column a reader can skip, because the acceptance criterion is that a
    prose-derived dependency never reaches the page looking like a declared
    one.
    """
    stance = "declared blocked by" if blocker["declared"] \
        else "mentioned as blocked by"
    target = blocker["title"] or (
        "unresolved — not collected by this run" if not blocker["targetId"]
        else "no title recorded")
    return (f"{entry['label']} is {stance} "
            f"{blocker['targetLabel']} ({target}) — {blocker['state']}, "
            f"target status {blocker['status']}, {blocker['confidence']} "
            f"confidence from {blocker['provenance']}. "
            f"{blocker['detail'] or 'no evidence text recorded'}")


def blocked_entries(report):
    """Every (item, blocker) pair the blockers section must print.

    Cleared blockages are counted and not listed: a section that lists what
    is no longer in the way buries what still is.
    """
    return [(entry, blocker)
            for entry in report["tally"]["blockers"]["items"]
            for blocker in entry["blockers"]
            if blocker["state"] != "cleared"]


def focus_note(report):
    """The sentence the focus section always carries, in every format.

    Asserted verbatim by `cross_check`. It states what the list is — an
    ordering of individual findings — and what it is not, because a numbered
    list at the top of a report is the thing a reader is most likely to
    mistake for a score.
    """
    block = report["focus"]
    return (
        f"{block['listed']} of {block['considered']} open finding(s) listed, "
        f"ranked by severity and how long each has been open: "
        f"{block['byAttention']['decision']} need a decision, "
        f"{block['byAttention']['task']} are work a team already owns. "
        f"{block['parked']} of them could not be re-checked by this run and "
        f"rank on severity alone. {block['excluded']['acknowledged']} "
        "acknowledged finding(s) are not listed. This is an ordering of "
        "individual findings and nothing else: no number here stands for the "
        "release, and nothing is added up across it.")


def focus_text(area):
    """One line for one focus area, asserted verbatim in both prose formats.

    The tag, the inputs to the rank and the next step are all in the line
    rather than in columns, so an entry cannot be read as a priority without
    also being read as a specific thing somebody has to do. The rank itself
    is not in it: the position in the list is the rank, `cross_check` proves
    the two agree, and a number printed twice is a number that can differ.
    """
    subject = area["subject"] or "no single subject"
    return (f"[{area['attention']}] {area['title']} "
            f"({subject}) — {area['severity']} severity, "
            f"{area['ageBand']} ({age_text(area['daysOpen'])}), "
            f"{area['state']}. Why it matters: {_stop(area['why'])} "
            f"Next step: {_stop(area['nextStep'])} Owner: {area['owner']}.")


def _stop(text):
    """Text that ends in a full stop, so two clauses do not run together."""
    text = (text or "").strip()
    if text and text[-1] not in ".!?":
        return text + "."
    return text


def focus_empty(report):
    """What the focus section says when it lists nothing.

    Three different nothings, and only the first is good news. A section that
    printed the same sentence for all three would hide a collection that
    found nothing because it could not look.
    """
    block = report["focus"]
    if block["considered"]:
        return (f"{block['considered']} finding(s) were ranked and none is "
                "listed, because this release's configuration asks for no "
                "focus areas. They are all in the sections below.")
    if block["excluded"]["acknowledged"]:
        return (f"Every open finding ({block['excluded']['acknowledged']}) "
                "has been acknowledged, so there is nothing new to look at. "
                "Acknowledging a finding does not close it.")
    return ("No finding is open: nothing was detected by this run and "
            "nothing is carried from an earlier one. That is a statement "
            "about the rules that could run, which are listed under "
            "delivery risk.")


def age_text(days_open):
    """A duration as a reader should see it.

    A finding whose duration was never recorded prints `unknown`, never `0d`.
    `0d` is a real answer — the finding opened on this run — and an unrecorded
    duration must not be mistaken for it.
    """
    if days_open is None:
        return "unknown"
    return f"{days_open}d"


def carried_text(entry):
    """One line for a finding on the books that this run did not re-observe.

    Asserted verbatim by `cross_check` in both prose formats, for the reason
    the unrun rules are: these findings are absent from the risk table because
    nothing detected them, and absent for that reason reads exactly like
    absent because somebody fixed it.
    """
    subject = entry["subject"] or "no single subject"
    return (f"{entry['title']} ({subject}) — {entry['state']}, open "
            f"{age_text(entry['daysOpen'])} since {entry['openedAt']}. "
            f"{entry['detail'] or 'no reason recorded'}")


def rule_status_text(entry):
    """One line for a rule that did not simply run."""
    detail = entry["reason"] or "no reason recorded"
    if entry["status"] == "insufficient-history":
        return (f"{entry['id']}: insufficient history — needs "
                f"{entry['needs']} collection(s), has {entry['have']}. "
                f"{detail}")
    return f"{entry['id']}: {entry['status']} — {detail}"


def unrun_rules(report):
    """Every rule that produced no answer, in the order they were declared."""
    return [entry for entry in report["rules"]["rules"]
            if entry["status"] != "evaluated"]


def findings_in(report, categories):
    return [finding for finding in report["findings"]
            if finding["category"] in categories]


def ratio_text(ratio):
    """A ratio as a reader should see it: denominator, methodology, or why not.

    The two empty states print differently on purpose. `N/A` is "there was
    nothing to count"; `unknown` is "there was something and we could not read
    it". A reader who cannot tell those apart cannot tell an empty release
    from a failed collection.
    """
    if ratio["state"] == rollup_mod.UNKNOWN:
        return f"unknown — {ratio.get('reason') or 'not observed'}"
    if ratio["state"] == rollup_mod.NOT_APPLICABLE:
        return f"N/A — {ratio.get('reason') or 'none were found'}"
    return (f"{ratio['numerator']}/{ratio['denominator']} "
            f"({ratio['pctDisplay']}%, {ratio['methodology']})")


def freshness_text(freshness):
    if freshness["state"] == "unknown":
        return "unknown — no collection timestamp"
    return (f"{freshness['state']} — {freshness['ageHours']}h old, "
            f"threshold {freshness['thresholdHours']}h")


# --- Markdown -------------------------------------------------------------


def markdown(report):
    tally = report["tally"]
    progress = tally["progress"]
    lines = [f"# {report['release']['name']} — data quality and traceability", ""]
    lines += _markdown_collection(report)
    # Before the three numbered sections and outside them, because it is a
    # view over findings that appear in two of them rather than a fourth
    # kind of claim. It is numbered nowhere, and it adds nothing up.
    lines += ["", "## Where to look first", "", focus_note(report), ""]
    lines += _markdown_focus(report)
    lines += ["", "## 1. Observable progress", ""]
    lines += [
        "Direct release scope only. Contributing work reached by the walk is "
        "counted separately and is not in this table.",
        "",
        "| " + " | ".join(STATUS_LABELS[name] for name in STATUS_ORDER) + " |",
        "| " + " | ".join("---" for _ in STATUS_ORDER) + " |",
        counts_row(progress),
        "",
        f"- Direct scope: {tally['scope']['direct']}",
        f"- Contributing work: {tally['scope']['contributing']}",
        f"- Reached but not current release scope: {tally['scope']['unattributed']}",
        f"- Done, of what was observable: {ratio_text(progress['doneOfObservable'])}",
        f"- Could not be read: {progress['unobservable']} "
        "(counted as unknown, not as not-started)",
        "",
        "### Completion, in full",
        "",
        "Six states, kept apart. Closing an item as not planned is scope "
        "leaving the release, not work finishing, and an item closed with no "
        "reason recorded is not evidence that it was delivered.",
        "",
    ]
    lines += _completion_table(report["rollup"])
    lines += ["", "### What changed", ""]
    lines += _markdown_changes(report["changes"])
    lines += ["", "### By work type", ""]
    lines += _work_type_table(report["rollup"])
    lines += ["", "### The hierarchy", ""]
    lines += _markdown_tree(report["rollup"])
    lines += ["", "### Commitment", ""]
    lines += _markdown_counts(tally["scope"]["byCommitment"])
    lines += ["", "### Where execution is tracked", ""]
    lines += _markdown_counts(tally["tracking"])
    lines += ["", "### Upstream traceability", ""]
    lines += [
        f"- Mapped: {tally['traceability']['mapped']}",
        f"- Unassessable (no link, but execution is observable in Jira): "
        f"{tally['traceability']['unassessable']}",
        f"- Gap (no link and no observable execution): "
        f"{tally['traceability']['gap']}",
        f"- Unobservable: {tally['traceability']['unobservable']}",
        "",
        "An epic without a GitHub link is not deficient when its "
        "implementation is visibly tracked in Jira; that case is reported "
        "above as an unassessable dimension, not as a gap.",
        "",
        "## 2. Delivery risk",
        "",
        risk_note(report),
        "",
    ]
    lines += _markdown_findings(findings_in(report, RISK_CATEGORIES),
                                "No delivery-risk finding fired in what this "
                                "run could observe.")
    lines += ["", "### What is blocked", "", blocker_note(report), ""]
    lines += _markdown_blockers(report)
    lines += ["", "### How long these have been open", "",
              lifecycle_note(report), ""]
    carried = report["lifecycle"]["carried"]
    lines += ([f"- {carried_text(entry)}" for entry in carried]
              or ["Every finding on the books was re-checked by this run."])
    lines += ["", "### Rules that produced no answer", ""]
    lines += ([f"- {rule_status_text(entry)}" for entry in unrun_rules(report)]
              or ["Every rule in the set was evaluated."])
    lines += [
        "",
        f"Rule set version: `{report['rules']['version']}`.",
        "",
        "## 3. Data confidence",
        "",
        f"- Collection completeness: {report['collection']['completeness']}",
        f"- Freshness: {freshness_text(tally['freshness'])}",
        f"- Estimate coverage: {ratio_text(tally['estimation']['coverage'])} "
        "— a planning-confidence measure, not a schedule signal",
        f"- Relationships observed present/absent/unobservable: "
        f"{tally['relationshipStates']['present']}/"
        f"{tally['relationshipStates']['absent']}/"
        f"{tally['relationshipStates']['unobservable']}",
        "",
        "### Gaps by reason",
        "",
    ]
    lines += (_markdown_counts(tally["gapsByReason"])
              if tally["gapsByReason"] else ["None recorded."])
    lines += ["", "### Planning gaps and data quality", ""]
    lines += _markdown_findings(
        findings_in(report, CONFIDENCE_CATEGORIES),
        "No planning gaps or data-quality findings were detected in what this "
        "run could observe.")
    return "\n".join(lines).rstrip() + "\n"


def _markdown_collection(report):
    block = report["collection"]
    return [
        "## Collection",
        "",
        f"- Collected at: {block['collectedAt'] or UNKNOWN}",
        f"- Run: `{block['runId']}` ({block['trigger']})",
        f"- Config version: `{block['configVersion']}`",
        f"- Completeness: **{block['completeness']}**",
        f"- Items observed: {block['itemsObserved']}",
        f"- Items unreachable: {block['itemsUnreachable']}",
        f"- Gaps by reason: {inline_counts(block['gapsByReason'])}",
        f"- Requests used: jira {block['requests']['jira']}, "
        f"github {block['requests']['github']}",
        f"- Truncated by a ceiling: {'yes' if block['truncated'] else 'no'}",
    ]


def completion_row(buckets):
    """The completion counts as one string, identical in every rendering."""
    return "| " + " | ".join(str(buckets["byCompletion"][name])
                             for name in COMPLETION_STATES) + " |"


def _completion_table(rolled):
    lines = [
        "| " + " | ".join(COMPLETION_LABELS[name]
                          for name in COMPLETION_STATES) + " |",
        "| " + " | ".join("---" for _ in COMPLETION_STATES) + " |",
        completion_row(rolled["direct"]),
        "",
        f"- Direct scope: "
        f"{ratio_text(rolled['direct']['completedOfReadable'])} completed",
        f"- Everything observed, including contributing work: "
        f"{ratio_text(rolled['release']['completedOfReadable'])} completed",
        f"- Estimate-based progress: "
        f"**{rolled['direct']['byEstimate']['state']}** — "
        f"{rolled['direct']['byEstimate']['reason']}",
    ]
    return lines


def baseline_text(changes):
    """One sentence naming the baseline, or naming why there is not one."""
    base = changes["baseline"]
    if base["state"] == model.BASELINE_AVAILABLE:
        run = base["run"]
        return (f"Baseline `{run['runId']}` ({base['requested']}), collected "
                f"{run['collectedAt']}, {run['completeness']}.")
    return (f"No baseline ({base['state']}, requested `{base['requested']}`) "
            f"— {base['reason']}")


def change_row(changes):
    """The change counts as one string, identical in every rendering.

    `None` when there was no baseline to compare against: `baseline_text` has
    already said why in a full sentence, and a second line reading "no
    comparison was made" adds nothing a reader did not just read.

    Carries the material count beside the total because they answer different
    questions, and prints every kind that occurred rather than a top-three:
    the kinds are the content, and the one that got truncated would be the
    one somebody needed.
    """
    if changes["baseline"]["state"] != model.BASELINE_AVAILABLE:
        return None
    counts = changes["counts"]
    listed = ", ".join(f"{kind} {counts[kind]}" for kind in model.CHANGE_KINDS
                       if counts.get(kind))
    return (f"{changes['total']} change(s) since the baseline, "
            f"{changes['material']} material: {listed or 'none'}")


#: How many individual changes the prose formats list. The JSON export carries
#: every one; a Markdown report that lists four hundred is not read.
CHANGE_LIMIT = 25

#: How many not-assessed items are named before the rest become a count.
NOT_ASSESSED_LIMIT = 8


def change_movement(change):
    """One cell for what moved: `from → to`, an open end, or the reason.

    One column rather than two, because a change with no pair of values —
    a field that moved and is not reported separately — renders as "— | —"
    in two, which tells the reader nothing they could not have guessed.
    """
    before, after = change["from"], change["to"]
    if before is None and after is None:
        return change["detail"] or "—"
    if before is None:
        return f"→ {after}"
    if after is None:
        return f"{before} →"
    return f"{before} → {after}"


def not_assessed_text(changes):
    """The items a partial run could not speak for, named rather than counted.

    Named because the reader's next question is always which ones, and a
    bare count sends them to the JSON export to find out.
    """
    entries = changes["notAssessed"]
    shown = ", ".join(entry["key"] or entry["itemId"]
                      for entry in entries[:NOT_ASSESSED_LIMIT])
    if len(entries) > NOT_ASSESSED_LIMIT:
        return f"{shown} and {len(entries) - NOT_ASSESSED_LIMIT} more"
    return shown


def _markdown_changes(changes):
    lines = [baseline_text(changes)]
    if changes["baseline"]["state"] != model.BASELINE_AVAILABLE:
        return lines
    lines += ["", change_row(changes)]
    listed = _listed_changes(changes)
    if listed:
        lines += ["",
                  "| Change | Item | What moved | Material |",
                  "| --- | --- | --- | --- |"]
        for change in listed:
            lines.append("| " + " | ".join([
                change["kind"],
                _cell(f"{change['key']} — {change['title'] or ''}"),
                _cell(change_movement(change)),
                "yes" if change["material"] else "no",
            ]) + " |")
        if len(changes["changes"]) > len(listed):
            lines.append(f"| … | {len(changes['changes']) - len(listed)} more "
                         "in the JSON export | | |")
    if changes["notAssessed"]:
        lines += ["", "Not assessed — seen at the baseline, not observed by "
                      f"this run, and not reported as removed: "
                      f"{not_assessed_text(changes)}."]
    for caveat in changes["caveats"]:
        lines += ["", caveat]
    return lines


def _listed_changes(changes):
    """Material first, then the rest, each in the report's own kind order."""
    ordered = sorted(changes["changes"],
                     key=lambda change: (not change["material"],
                                         model.CHANGE_KINDS.index(change["kind"]),
                                         change["itemId"]))
    return ordered[:CHANGE_LIMIT]


def _work_type_table(rolled):
    counts = rolled["direct"]["byWorkType"]
    if set(counts) == {"unclassified"}:
        return ["No work-type rules are configured, so every item is "
                f"`unclassified` ({counts['unclassified']}). Add "
                "`workType.labels`, `workType.issueTypes` or "
                "`workType.repositories` to the release config to split them."]
    return _markdown_counts(counts)


#: How much of the tree the Markdown prints. A release with four hundred
#: sub-tasks does not become more legible by listing all of them here; the CSV
#: carries every row and this is the orientation.
TREE_DEPTH = 2


def _markdown_tree(rolled):
    if not rolled["roots"]:
        return ["No items were observed, so there is no hierarchy to show."]
    lines = []
    for root in rolled["roots"]:
        lines.extend(_tree_lines(root, 0))
    if rolled["multiParent"]:
        lines += ["", f"{len(rolled['multiParent'])} item(s) sit under more "
                      "than one parent. Each is counted once, under the first "
                      "listed, and its other parents are recorded in the JSON "
                      "export as `alsoUnder`."]
    if rolled["cyclesBroken"]:
        lines += ["", f"{len(rolled['cyclesBroken'])} containment cycle(s) "
                      "were broken to make the hierarchy a tree. The dropped "
                      "parent links are in the JSON export."]
    return lines


def _tree_lines(node, depth):
    if depth > TREE_DEPTH:
        return []
    subtree = node["subtree"]
    label = node["key"] if node["system"] == "jira" else \
        f"{node['repo']}#{node['key']}"
    detail = (f"{subtree['byCompletion']['completed']}/{subtree['total']} "
              f"completed, {node['completion']}")
    lines = ["  " * depth + f"- **{label}** — {_cell(node['title'] or '')} "
                            f"({detail})"]
    for child in node["children"]:
        lines.extend(_tree_lines(child, depth + 1))
    if depth == TREE_DEPTH and node["children"]:
        lines.append("  " * (depth + 1)
                     + f"- … {len(node['children'])} more below this level, "
                       "in the CSV export")
    return lines


def _markdown_focus(report):
    areas = report["focus"]["areas"]
    if not areas:
        return [focus_empty(report)]
    return [f"{area['rank']}. {focus_text(area)}" for area in areas]


def _markdown_blockers(report):
    entries = blocked_entries(report)
    if not entries:
        return ["Nothing in direct scope was observed waiting on unfinished "
                "work. That is a statement about the dependencies this run "
                "could read, not a guarantee that none exist."]
    return [f"- {blocker_text(entry, blocker)}" for entry, blocker in entries]


def _markdown_counts(counts):
    if not counts:
        return ["None."]
    return [f"- {name}: {value}" for name, value in sorted(counts.items())]


def inline_counts(counts):
    if not counts:
        return "none"
    return ", ".join(f"{name} {value}" for name, value in sorted(counts.items()))


def _markdown_findings(found, empty):
    if not found:
        return [empty]
    lines = ["| Category | Severity | Confidence | Open | Subject | Finding | "
             "Action | Owner |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for finding in found:
        subject = finding["subject"] or "—"
        if finding["subjectUrl"]:
            subject = f"[{subject}]({finding['subjectUrl']})"
        lines.append("| " + " | ".join([
            finding["category"], finding["severity"], finding["confidence"],
            age_text(finding.get("daysOpen")),
            subject, _cell(finding["title"]), _cell(finding["action"]),
            finding["owner"],
        ]) + " |")
    return lines


def _cell(text):
    return (text or "").replace("|", "\\|").replace("\n", " ")


# --- HTML -----------------------------------------------------------------


def html_text(report):
    tally = report["tally"]
    progress = tally["progress"]
    rolled = report["rollup"]
    block = report["collection"]
    esc = html.escape
    out = [
        "<!DOCTYPE html>", '<html lang="en">', "<head>",
        '<meta charset="utf-8">',
        f"<title>{esc(report['release']['name'])} — data quality</title>",
        "<style>",
        "body{font:15px/1.5 -apple-system,Helvetica,Arial,sans-serif;"
        "margin:2rem auto;max-width:60rem;padding:0 1rem}",
        "table{border-collapse:collapse;margin:1rem 0}",
        "th,td{border:1px solid #ccc;padding:.35rem .6rem;text-align:left}",
        ".unknown{color:#8a6d00;font-style:italic}",
        ".block{background:#f6f6f6;padding:.75rem 1rem;border-left:4px solid #888}",
        "</style>", "</head>", "<body>",
        f"<h1>{esc(report['release']['name'])} — data quality and traceability</h1>",
        '<div class="block">',
        "<h2>Collection</h2><ul>",
        f"<li>Collected at: {esc(str(block['collectedAt'] or UNKNOWN))}</li>",
        f"<li>Run: <code>{esc(block['runId'])}</code> ({esc(block['trigger'])})</li>",
        f"<li>Config version: <code>{esc(block['configVersion'])}</code></li>",
        f"<li>Completeness: <strong>{esc(block['completeness'])}</strong></li>",
        f"<li>Items observed: {block['itemsObserved']}</li>",
        f"<li>Items unreachable: {block['itemsUnreachable']}</li>",
        f"<li>Gaps by reason: {esc(inline_counts(block['gapsByReason']))}</li>",
        f"<li>Requests used: jira {block['requests']['jira']}, "
        f"github {block['requests']['github']}</li>",
        f"<li>Truncated by a ceiling: {'yes' if block['truncated'] else 'no'}</li>",
        "</ul></div>",
        "<h2>Where to look first</h2>",
        f'<p class="block">{esc(focus_note(report))}</p>',
    ]
    areas = report["focus"]["areas"]
    if areas:
        out.append("<ol>" + "".join(f"<li>{esc(focus_text(area))}</li>"
                                    for area in areas) + "</ol>")
    else:
        out.append(f"<p>{esc(focus_empty(report))}</p>")
    out += [
        "<h2>1. Observable progress</h2>",
        "<table><thead><tr>"
        + "".join(f"<th>{esc(STATUS_LABELS[name])}</th>" for name in STATUS_ORDER)
        + "</tr></thead><tbody><tr>"
        + "".join(_html_count(name, progress["byStatus"][name])
                  for name in STATUS_ORDER)
        + "</tr></tbody></table>",
        f"<!-- counts {counts_row(progress)} -->",
        "<ul>",
        f"<li>Direct scope: {tally['scope']['direct']}</li>",
        f"<li>Contributing work: {tally['scope']['contributing']}</li>",
        f"<li>Reached but not current release scope: "
        f"{tally['scope']['unattributed']}</li>",
        f"<li>Done, of what was observable: "
        f"{esc(ratio_text(progress['doneOfObservable']))}</li>",
        "</ul>",
        "<h3>Completion, in full</h3>",
        "<p>Six states, kept apart. Closing an item as not planned is scope "
        "leaving the release, not work finishing.</p>",
        "<table><thead><tr>"
        + "".join(f"<th>{esc(COMPLETION_LABELS[name])}</th>"
                  for name in COMPLETION_STATES)
        + "</tr></thead><tbody><tr>"
        + "".join(_html_count(name, rolled["direct"]["byCompletion"][name])
                  for name in COMPLETION_STATES)
        + "</tr></tbody></table>",
        f"<!-- completion {completion_row(rolled['direct'])} -->",
        "<ul>",
        f"<li>Direct scope: "
        f"{esc(ratio_text(rolled['direct']['completedOfReadable']))} completed</li>",
        f"<li>Everything observed: "
        f"{esc(ratio_text(rolled['release']['completedOfReadable']))} completed</li>",
        f"<li>Estimate-based progress: "
        f"<strong>{esc(rolled['direct']['byEstimate']['state'])}</strong> — "
        f"{esc(rolled['direct']['byEstimate']['reason'])}</li>",
        "</ul>",
        "<h3>What changed</h3>",
    ]
    out += _html_changes(report["changes"])
    out += ["<h3>By work type</h3><ul>"]
    out += [f"<li>{esc(name)}: {value}</li>" for name, value
            in sorted(rolled["direct"]["byWorkType"].items())]
    out += [
        "</ul>",
        "<h3>Upstream traceability</h3><ul>",
        f"<li>Mapped: {tally['traceability']['mapped']}</li>",
        f"<li>Unassessable (no link, execution observable in Jira): "
        f"{tally['traceability']['unassessable']}</li>",
        f"<li>Gap (no link, no observable execution): "
        f"{tally['traceability']['gap']}</li>",
        f"<li>Unobservable: {tally['traceability']['unobservable']}</li>",
        "</ul>",
        "<h2>2. Delivery risk</h2>",
        f'<p class="block">{esc(risk_note(report))}</p>',
    ]
    out.append(_html_findings(findings_in(report, RISK_CATEGORIES),
                              "No delivery-risk finding fired in what this "
                              "run could observe."))
    out += ["<h3>What is blocked</h3>",
            f'<p class="block">{esc(blocker_note(report))}</p>']
    blocked = blocked_entries(report)
    if blocked:
        out.append("<ul>" + "".join(
            f"<li>{esc(blocker_text(entry, blocker))}</li>"
            for entry, blocker in blocked) + "</ul>")
    else:
        out.append("<p>Nothing in direct scope was observed waiting on "
                   "unfinished work. That is a statement about the "
                   "dependencies this run could read, not a guarantee that "
                   "none exist.</p>")
    out += ["<h3>How long these have been open</h3>",
            f'<p class="block">{esc(lifecycle_note(report))}</p>']
    carried = report["lifecycle"]["carried"]
    if carried:
        out.append("<ul>" + "".join(f"<li>{esc(carried_text(entry))}</li>"
                                    for entry in carried) + "</ul>")
    else:
        out.append("<p>Every finding on the books was re-checked by this "
                   "run.</p>")
    out += ["<h3>Rules that produced no answer</h3>"]
    unrun = unrun_rules(report)
    if unrun:
        out.append("<ul>" + "".join(f"<li>{esc(rule_status_text(entry))}</li>"
                                    for entry in unrun) + "</ul>")
    else:
        out.append("<p>Every rule in the set was evaluated.</p>")
    out += [
        f"<p>Rule set version: <code>{esc(report['rules']['version'])}</code>.</p>",
        "<h2>3. Data confidence</h2><ul>",
        f"<li>Freshness: {esc(freshness_text(tally['freshness']))}</li>",
        f"<li>Estimate coverage: {esc(ratio_text(tally['estimation']['coverage']))}"
        " — planning confidence, not a schedule signal</li>",
        f"<li>Relationships present/absent/unobservable: "
        f"{tally['relationshipStates']['present']}/"
        f"{tally['relationshipStates']['absent']}/"
        f"{tally['relationshipStates']['unobservable']}</li>",
        "</ul>",
        "<h3>Planning gaps and data quality</h3>",
    ]
    out.append(_html_findings(
        findings_in(report, CONFIDENCE_CATEGORIES),
        "No planning gaps or data-quality findings were detected in what "
        "this run could observe."))
    out += ["</body>", "</html>"]
    return "\n".join(out) + "\n"


#: Bucket names that must not render as ordinary counts. Both mean "we cannot
#: say", and both are styled so a reader skimming the row sees that rather
#: than a number beside four others that are facts.
_UNCERTAIN = ("unknown", "unreadable", "no-reason-recorded")


def _html_count(name, value):
    css = ' class="unknown"' if name in _UNCERTAIN else ""
    return f"<td{css}>{value}</td>"


def _html_changes(changes):
    esc = html.escape
    out = [f"<p>{esc(baseline_text(changes))}</p>"]
    if changes["baseline"]["state"] != model.BASELINE_AVAILABLE:
        return out
    out += [f"<p><strong>{esc(change_row(changes))}</strong></p>",
            f"<!-- changes {change_row(changes)} -->"]
    listed = _listed_changes(changes)
    if listed:
        out.append("<table><thead><tr><th>Change</th><th>Item</th>"
                   "<th>What moved</th><th>Material</th></tr></thead><tbody>")
        for change in listed:
            cells = (
                esc(change["kind"]),
                esc(f"{change['key']} — {change['title'] or ''}"),
                esc(change_movement(change)),
                "yes" if change["material"] else "no",
            )
            out.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells)
                       + "</tr>")
        out.append("</tbody></table>")
        if len(changes["changes"]) > len(listed):
            out.append(f"<p>{len(changes['changes']) - len(listed)} more in "
                       "the JSON export.</p>")
    if changes["notAssessed"]:
        out.append("<p>Not assessed — seen at the baseline, not observed by "
                   "this run, and not reported as removed: "
                   f"{esc(not_assessed_text(changes))}.</p>")
    out += [f'<p class="block">{esc(caveat)}</p>'
            for caveat in changes["caveats"]]
    return out


def _html_findings(found, empty):
    esc = html.escape
    if not found:
        return f"<p>{esc(empty)}</p>"
    rows = ["<table><thead><tr><th>Category</th><th>Severity</th>"
            "<th>Confidence</th><th>Open</th><th>Subject</th><th>Finding</th>"
            "<th>Action</th><th>Owner</th></tr></thead><tbody>"]
    for finding in found:
        subject = esc(finding["subject"] or "—")
        if finding["subjectUrl"]:
            subject = f'<a href="{esc(finding["subjectUrl"])}">{subject}</a>'
        age = age_text(finding.get("daysOpen"))
        cells = [f"<td>{esc(finding['category'])}</td>",
                 f"<td>{esc(finding['severity'])}</td>",
                 f"<td>{esc(finding['confidence'])}</td>",
                 # An unrecorded duration is styled like every other unknown
                 # on the page, so it cannot be skimmed as a small number.
                 _html_count("unknown" if age == UNKNOWN else "age", esc(age)),
                 f"<td>{subject}</td>",
                 f"<td>{esc(finding['title'])}</td>",
                 f"<td>{esc(finding['action'])}</td>",
                 f"<td>{esc(finding['owner'])}</td>"]
        rows.append("<tr>" + "".join(cells) + "</tr>")
    rows.append("</tbody></table>")
    return "\n".join(rows)


# --- JSON -----------------------------------------------------------------


def json_text(report):
    return json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


# --- CSV ------------------------------------------------------------------

#: The collection block as columns, repeated on every row. A preamble is
#: easier to read and easier to lose: a parser skips it, a spreadsheet hides
#: it, and the one artifact most likely to be mailed around ends up with no
#: statement of how fresh it is. Repetition is the cost of it never being
#: absent.
CSV_RUN_COLUMNS = ("run_id", "collected_at", "config_version", "completeness",
                   "items_observed", "items_unreachable", "gaps_by_reason",
                   "freshness")

#: `role` is the primary role — `direct` wins when an item holds several, so
#: the column tallies against the headline. `all_roles` keeps the rest, because
#: an item that is both committed scope and shared with another release is two
#: facts and the CSV should not pick one.
CSV_ITEM_COLUMNS = ("item_id", "system", "key", "repo", "kind", "role",
                    "all_roles", "commitment", "title", "url", "status_name",
                    "status_category", "completion", "work_type", "rolls_up",
                    "tracking_model", "tracking_confidence",
                    "upstream", "blocked_by", "assignee", "estimate", "access")


def csv_text(report):
    block = report["collection"]
    prefix = {
        "run_id": block["runId"],
        "collected_at": block["collectedAt"] or UNKNOWN,
        "config_version": block["configVersion"],
        "completeness": block["completeness"],
        "items_observed": block["itemsObserved"],
        "items_unreachable": block["itemsUnreachable"],
        "gaps_by_reason": inline_counts(block["gapsByReason"]),
        "freshness": freshness_text(report["tally"]["freshness"]),
    }
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_RUN_COLUMNS + CSV_ITEM_COLUMNS,
                            lineterminator="\n")
    writer.writeheader()
    if not report["items"]:
        # A header alone would render an unobserved release as an empty one.
        row = dict(prefix)
        row.update({name: "" for name in CSV_ITEM_COLUMNS})
        row["item_id"] = "(no items observed)"
        writer.writerow(row)
        return buffer.getvalue()
    for item in report["items"]:
        row = dict(prefix)
        row.update({name: _csv_value(item.get(name)) for name in CSV_ITEM_COLUMNS})
        writer.writerow(row)
    return buffer.getvalue()


def _csv_value(value):
    """`None` is `unknown`, never blank. Blank reads as zero or as absent."""
    if value is None:
        return UNKNOWN
    return value


# --- the check ------------------------------------------------------------


def cross_check(report, rendered):
    """Prove the four renderings cannot disagree. Returns a list of problems.

    Everything asserted here is arithmetic or a literal string, never a
    judgement: a disagreement is a bug, and raising on it is cheaper than a
    reader discovering it.
    """
    problems = []
    tally = report["tally"]
    progress = tally["progress"]
    rolled = report["rollup"]
    row = counts_row(progress)
    completion = completion_row(rolled["direct"])
    # Two strings, because one of them is absent by design when there is no
    # baseline. The baseline sentence is always carried; the counts only when
    # there was something to count.
    baseline = baseline_text(report["changes"])
    changed = change_row(report["changes"])

    # The headline and the rollup are two counts of the same items, produced
    # by two functions. If they ever disagree, one of them is on the report.
    if rolled["direct"]["total"] != progress["total"]:
        problems.append(
            f"the rollup covers {rolled['direct']['total']} items in direct "
            f"scope and the tally covers {progress['total']}")
    if rolled["direct"]["byStatus"] != progress["byStatus"]:
        problems.append(
            f"the rollup's direct status counts {rolled['direct']['byStatus']} "
            f"differ from the tally's {progress['byStatus']}")
    for dimension in ("byStatus", "byCompletion", "byWorkType"):
        for scope in ("direct", "release"):
            total = sum(rolled[scope][dimension].values())
            if total != rolled[scope]["total"]:
                problems.append(
                    f"the rollup's {scope} {dimension} sums to {total}, not "
                    f"the {rolled[scope]['total']} items it covers")

    if sum(progress["byStatus"].values()) != progress["total"]:
        problems.append(
            f"status counts {progress['byStatus']} do not sum to the "
            f"{progress['total']} items in direct scope")
    scope = tally["scope"]
    if (scope["direct"] + scope["contributing"] + scope["unattributed"]
            != scope["total"]):
        problems.append(
            f"scope counts {scope} do not sum to {scope['total']} items")
    if sum(tally["traceability"].values()) != scope["direct"]:
        problems.append(
            f"traceability counts {tally['traceability']} do not sum to the "
            f"{scope['direct']} items in direct scope")
    if sum(tally["tracking"].values()) != scope["direct"]:
        problems.append(
            f"tracking counts {tally['tracking']} do not sum to the "
            f"{scope['direct']} items in direct scope")
    problems.extend(_blocker_problems(tally["blockers"]))
    problems.extend(_focus_problems(report))

    for name in ("markdown", "html"):
        if row not in rendered[name]:
            problems.append(f"the {name} report does not carry the counts row {row}")
        if completion not in rendered[name]:
            problems.append(
                f"the {name} report does not carry the completion row {completion}")
        # Escaped for the HTML comparison: the baseline sentence quotes a
        # spec the caller supplied, so it is the one cross-checked string
        # that can legitimately contain a character HTML has to encode.
        wanted = html.escape(baseline) if name == "html" else baseline
        if wanted not in rendered[name]:
            problems.append(
                f"the {name} report does not name its baseline: {baseline}")
        if changed is not None and changed not in rendered[name]:
            problems.append(
                f"the {name} report does not carry the change row {changed}")
        note = risk_note(report)
        if (html.escape(note) if name == "html" else note) not in rendered[name]:
            problems.append(
                f"the {name} report does not state how many rules were in a "
                "position to fire; an empty risk section reads as no risk")
        for entry in unrun_rules(report):
            line = rule_status_text(entry)
            if (html.escape(line) if name == "html" else line) \
                    not in rendered[name]:
                problems.append(
                    f"the {name} report does not say why {entry['id']} "
                    f"produced no answer ({entry['status']})")
        note = focus_note(report)
        if (html.escape(note) if name == "html" else note) not in rendered[name]:
            problems.append(
                f"the {name} report does not say what its focus list is, or "
                "how much of the findings it covers")
        for area in report["focus"]["areas"]:
            line = focus_text(area)
            if (html.escape(line) if name == "html" else line) \
                    not in rendered[name]:
                problems.append(
                    f"the {name} report ranks {area['findingId']} at "
                    f"{area['rank']} and does not print it")
        if not report["focus"]["areas"]:
            empty = focus_empty(report)
            if (html.escape(empty) if name == "html" else empty) \
                    not in rendered[name]:
                problems.append(
                    f"the {name} report lists no focus area and does not say "
                    "which kind of nothing that is")
        note = blocker_note(report)
        if (html.escape(note) if name == "html" else note) not in rendered[name]:
            problems.append(
                f"the {name} report does not distinguish declared blockages "
                "from prose mentions; the two are not the same claim")
        for entry, blocker in blocked_entries(report):
            line = blocker_text(entry, blocker)
            if (html.escape(line) if name == "html" else line) \
                    not in rendered[name]:
                problems.append(
                    f"the {name} report drops the blockage on "
                    f"{entry['itemId']} by {blocker['targetRef']}")
        life = lifecycle_note(report)
        if (html.escape(life) if name == "html" else life) not in rendered[name]:
            problems.append(
                f"the {name} report does not state how long its findings have "
                "been open, or that it cannot tell")
        for entry in report["lifecycle"]["carried"]:
            line = carried_text(entry)
            if (html.escape(line) if name == "html" else line) \
                    not in rendered[name]:
                problems.append(
                    f"the {name} report drops the carried finding "
                    f"{entry['findingId']}; a finding nobody could re-check "
                    "must not render the same as one that was fixed")

    loaded = json.loads(rendered["json"])
    if loaded["tally"]["progress"]["byStatus"] != progress["byStatus"]:
        problems.append("the JSON report carries different status counts")
    if loaded["rollup"]["direct"]["byCompletion"] != \
            rolled["direct"]["byCompletion"]:
        problems.append("the JSON report carries different completion counts")
    if len(loaded["findings"]) != len(report["findings"]):
        problems.append("the JSON report carries a different number of findings")
    if sum(report["findingsByCategory"].values()) != len(report["findings"]):
        problems.append(
            "the per-category finding counts do not sum to the findings listed")
    if loaded["focus"]["byAttention"] != report["focus"]["byAttention"]:
        problems.append("the JSON report tags its focus areas differently")
    if [area["findingId"] for area in loaded["focus"]["areas"]] != \
            [area["findingId"] for area in report["focus"]["areas"]]:
        problems.append("the JSON report ranks the focus areas differently")
    if loaded["tally"]["blockers"]["byState"] != tally["blockers"]["byState"]:
        problems.append("the JSON report carries different blocker states")
    if len(loaded["rules"]["rules"]) != len(report["rules"]["rules"]):
        problems.append("the JSON report carries a different number of rules")
    if sum(report["rules"]["counts"].values()) != len(report["rules"]["rules"]):
        problems.append(
            "the rule status counts do not sum to the rules in the set")
    stamped = [finding for finding in report["findings"]
               if finding["ruleId"] and not finding["ruleVersion"]]
    if stamped:
        problems.append(
            f"{len(stamped)} finding(s) name a rule and carry no rule version; "
            "a finding produced under one definition of a rule is not the "
            "same claim as one produced under another")
    problems.extend(_lifecycle_problems(report, loaded))

    changes = report["changes"]
    if loaded["changes"]["counts"] != changes["counts"]:
        problems.append("the JSON report carries different change counts")
    if len(loaded["changes"]["changes"]) != changes["total"]:
        problems.append(
            f"the JSON report lists {len(loaded['changes']['changes'])} changes "
            f"and the count is {changes['total']}")
    if sum(changes["counts"].values()) != changes["total"]:
        problems.append(
            f"the change counts sum to {sum(changes['counts'].values())}, not "
            f"the {changes['total']} changes detected")
    if changes["material"] + changes["immaterial"] != changes["total"]:
        problems.append(
            "the material and immaterial change counts do not sum to the total")

    problems.extend(_csv_problems(report, rendered["csv"], progress))

    for name, text in rendered.items():
        if report["collection"]["runId"] not in text:
            problems.append(f"the {name} report does not name the run")
    return problems


def _blocker_problems(block):
    """The arithmetic that keeps a blockage from being quietly discounted."""
    problems = []
    if block["declared"] + block["mentioned"] != block["observed"]:
        problems.append(
            f"{block['declared']} declared and {block['mentioned']} mentioned "
            f"dependencies do not sum to the {block['observed']} observed")
    for name, counts in (("confidence", block["byConfidence"]),
                         ("state", block["byState"])):
        total = sum(counts.values())
        if total != block["observed"]:
            problems.append(
                f"the blockers by {name} sum to {total}, not the "
                f"{block['observed']} dependencies observed")
    listed = block["blockedDirect"] + block["unknownDirect"]
    if listed != len(block["items"]):
        problems.append(
            f"{listed} item(s) in direct scope are counted as blocked and "
            f"{len(block['items'])} are listed")
    return problems


def _focus_problems(report):
    """The arithmetic that keeps the focus list a view and not a claim.

    Three things are checked, and the third is the one that matters: every
    area names a finding that is in this report already. A focus list that
    could introduce an entry of its own would be a second detector, in the
    one place a reader is least likely to go looking for the evidence.
    """
    problems = []
    block = report["focus"]
    known = {finding["findingId"] for finding in report["findings"]}
    known |= {entry["findingId"] for entry in report["lifecycle"]["carried"]}

    if len(block["areas"]) != block["listed"]:
        problems.append(
            f"the focus block lists {len(block['areas'])} area(s) and counts "
            f"{block['listed']}")
    if block["listed"] > block["considered"]:
        problems.append(
            f"{block['listed']} focus area(s) are listed from "
            f"{block['considered']} finding(s) ranked")
    if sum(block["byAttention"].values()) != block["listed"]:
        problems.append(
            f"the focus tags {block['byAttention']} do not sum to the "
            f"{block['listed']} area(s) listed")
    for index, area in enumerate(block["areas"], start=1):
        if area["rank"] != index:
            problems.append(
                f"focus area {area['findingId']} is in position {index} and "
                f"carries rank {area['rank']}")
        if area["weight"] != area["severityWeight"] * area["ageFactor"]:
            problems.append(
                f"focus area {area['findingId']} carries weight "
                f"{area['weight']}, which is not its {area['severityWeight']} "
                f"severity times its {area['ageFactor']} age factor")
        if area["findingId"] not in known:
            problems.append(
                f"focus area {area['findingId']} names a finding that is in "
                "neither the findings nor the carried list; the focus "
                "section does not get to detect anything")
        if area["observable"] and area["ageFactor"] != \
                focus_mod.age_factor(area["daysOpen"])[0]:
            problems.append(
                f"focus area {area['findingId']} is ranked on an age factor "
                f"its {area['daysOpen']}-day duration does not produce")
        if not area["observable"] and area["ageFactor"] != \
                focus_mod.PARKED_AGE[0]:
            problems.append(
                f"focus area {area['findingId']} was not re-checked by this "
                "run and is escalating on age anyway")
    return problems


def _lifecycle_problems(report, loaded):
    """The arithmetic that keeps a finding from disappearing between runs."""
    problems = []
    block = report["lifecycle"]
    if not block["advanced"]:
        # Nothing to reconcile, but the durations must all say so rather than
        # a few of them quietly carrying a number from somewhere else.
        dated = [finding for finding in report["findings"]
                 if finding.get("daysOpen") is not None]
        if dated:
            problems.append(
                f"{len(dated)} finding(s) carry a duration for a run whose "
                "lifecycle was never advanced")
        return problems

    if sum(block["counts"].values()) != block["tracked"]:
        problems.append(
            f"the lifecycle states {block['counts']} do not sum to the "
            f"{block['tracked']} finding(s) this run recorded a sighting for")
    if len(block["carried"]) != block["counts"]["unobservable"]:
        problems.append(
            f"{block['counts']['unobservable']} finding(s) are unobservable "
            f"and {len(block['carried'])} are listed as carried; the report "
            "would be hiding the difference")
    orphans = [finding["findingId"] for finding in report["findings"]
               if finding["findingId"] not in block["byId"]]
    if orphans:
        problems.append(
            f"{len(orphans)} finding(s) were detected this run and have no "
            "stored sighting, so their duration is unverifiable")
    if loaded["lifecycle"]["counts"] != block["counts"]:
        problems.append("the JSON report carries different lifecycle counts")
    return problems


def _csv_problems(report, text, progress):
    problems = []
    rows = list(csv.DictReader(io.StringIO(text)))
    if not report["items"]:
        return problems if rows else ["the CSV report is empty"]
    if len(rows) != len(report["items"]):
        problems.append(
            f"the CSV report has {len(rows)} rows for {len(report['items'])} items")
    direct = {}
    for row in rows:
        if row["role"] != "direct":
            continue
        direct[row["status_category"]] = direct.get(row["status_category"], 0) + 1
    expected = {name: value for name, value in progress["byStatus"].items() if value}
    if direct != expected:
        problems.append(
            f"the CSV rows tally to {direct}, the report says {expected}")
    if any(row["collected_at"] == "" for row in rows):
        problems.append("a CSV row carries no collection timestamp")
    blocked = sum(1 for row in rows if row["blocked_by"])
    expected = len(report["tally"]["blockers"]["byItem"])
    if blocked != expected:
        problems.append(
            f"{blocked} CSV row(s) name a blocker and the report counts "
            f"{expected} blocked item(s)")
    return problems
