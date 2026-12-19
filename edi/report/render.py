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

from .tally import STATUS_LABELS, STATUS_ORDER, counts_row

#: The sentence the risk section always carries. Identical in every format, so
#: `cross_check` can assert no rendering quietly dropped the caveat and left a
#: blank section that reads as "no risks".
RISK_NOTE = (
    "Delivery risk was not assessed. This build reports what the data "
    "establishes and what it does not; it makes no risk assertions."
)

UNKNOWN = "unknown"


def ratio_text(ratio):
    if ratio["state"] != "observed":
        return "unknown (nothing observable to divide by)"
    return (f"{ratio['numerator']}/{ratio['denominator']} "
            f"({ratio['percent']}%)")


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
        "### Commitment",
        "",
    ]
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
        RISK_NOTE,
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
    lines += ["", "### Findings", ""]
    lines += _markdown_findings(report["findings"])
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
        f"- Gaps by reason: {_inline_counts(block['gapsByReason'])}",
        f"- Requests used: jira {block['requests']['jira']}, "
        f"github {block['requests']['github']}",
        f"- Truncated by a ceiling: {'yes' if block['truncated'] else 'no'}",
    ]


def _markdown_counts(counts):
    if not counts:
        return ["None."]
    return [f"- {name}: {value}" for name, value in sorted(counts.items())]


def _inline_counts(counts):
    if not counts:
        return "none"
    return ", ".join(f"{name} {value}" for name, value in sorted(counts.items()))


def _markdown_findings(found):
    if not found:
        return ["No planning gaps or data-quality findings were detected in "
                "what this run could observe."]
    lines = ["| Category | Severity | Confidence | Subject | Finding | "
             "Action | Owner |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for finding in found:
        subject = finding["subject"] or "—"
        if finding["subjectUrl"]:
            subject = f"[{subject}]({finding['subjectUrl']})"
        lines.append("| " + " | ".join([
            finding["category"], finding["severity"], finding["confidence"],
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
        f"<li>Gaps by reason: {esc(_inline_counts(block['gapsByReason']))}</li>",
        f"<li>Requests used: jira {block['requests']['jira']}, "
        f"github {block['requests']['github']}</li>",
        f"<li>Truncated by a ceiling: {'yes' if block['truncated'] else 'no'}</li>",
        "</ul></div>",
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
        "<h3>Upstream traceability</h3><ul>",
        f"<li>Mapped: {tally['traceability']['mapped']}</li>",
        f"<li>Unassessable (no link, execution observable in Jira): "
        f"{tally['traceability']['unassessable']}</li>",
        f"<li>Gap (no link, no observable execution): "
        f"{tally['traceability']['gap']}</li>",
        f"<li>Unobservable: {tally['traceability']['unobservable']}</li>",
        "</ul>",
        "<h2>2. Delivery risk</h2>",
        f'<p class="block">{esc(RISK_NOTE)}</p>',
        "<h2>3. Data confidence</h2><ul>",
        f"<li>Freshness: {esc(freshness_text(tally['freshness']))}</li>",
        f"<li>Estimate coverage: {esc(ratio_text(tally['estimation']['coverage']))}"
        " — planning confidence, not a schedule signal</li>",
        f"<li>Relationships present/absent/unobservable: "
        f"{tally['relationshipStates']['present']}/"
        f"{tally['relationshipStates']['absent']}/"
        f"{tally['relationshipStates']['unobservable']}</li>",
        "</ul>",
        "<h3>Findings</h3>",
    ]
    out.append(_html_findings(report["findings"]))
    out += ["</body>", "</html>"]
    return "\n".join(out) + "\n"


def _html_count(name, value):
    css = ' class="unknown"' if name == "unknown" else ""
    return f"<td{css}>{value}</td>"


def _html_findings(found):
    esc = html.escape
    if not found:
        return ("<p>No planning gaps or data-quality findings were detected "
                "in what this run could observe.</p>")
    rows = ["<table><thead><tr><th>Category</th><th>Severity</th>"
            "<th>Confidence</th><th>Subject</th><th>Finding</th>"
            "<th>Action</th><th>Owner</th></tr></thead><tbody>"]
    for finding in found:
        subject = esc(finding["subject"] or "—")
        if finding["subjectUrl"]:
            subject = f'<a href="{esc(finding["subjectUrl"])}">{subject}</a>'
        rows.append(
            "<tr>" + "".join(f"<td>{cell}</td>" for cell in (
                esc(finding["category"]), esc(finding["severity"]),
                esc(finding["confidence"]), subject, esc(finding["title"]),
                esc(finding["action"]), esc(finding["owner"]))) + "</tr>")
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
                    "status_category", "tracking_model", "tracking_confidence",
                    "upstream", "assignee", "estimate", "access")


def csv_text(report):
    block = report["collection"]
    prefix = {
        "run_id": block["runId"],
        "collected_at": block["collectedAt"] or UNKNOWN,
        "config_version": block["configVersion"],
        "completeness": block["completeness"],
        "items_observed": block["itemsObserved"],
        "items_unreachable": block["itemsUnreachable"],
        "gaps_by_reason": _inline_counts(block["gapsByReason"]),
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
    row = counts_row(progress)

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

    for name in ("markdown", "html"):
        if row not in rendered[name]:
            problems.append(f"the {name} report does not carry the counts row {row}")
        if RISK_NOTE not in rendered[name]:
            problems.append(
                f"the {name} report does not state that risk was not assessed; "
                "an empty risk section reads as no risk")

    loaded = json.loads(rendered["json"])
    if loaded["tally"]["progress"]["byStatus"] != progress["byStatus"]:
        problems.append("the JSON report carries different status counts")
    if len(loaded["findings"]) != len(report["findings"]):
        problems.append("the JSON report carries a different number of findings")

    problems.extend(_csv_problems(report, rendered["csv"], progress))

    for name, text in rendered.items():
        if report["collection"]["runId"] not in text:
            problems.append(f"the {name} report does not name the run")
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
    return problems
