import os
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from secret_scan.resources import PageFindings, ScanSummary, ScanWork

REPORT_HEAD = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Notion secret scan</title>
<style>
  body { color: #202531; background: #f6f7fb; font: 16px/1.55 system-ui, sans-serif;
         max-width: 72rem; margin: 2rem auto; padding: 0 1rem; }
  h1 { margin-bottom: .25rem; }
  h2 { font-size: 1.2rem; margin: 0 0 .7rem; }
  a { color: #174bb8; }
  section { background: #fff; border: 1px solid #dce0eb; border-radius: .6rem;
            margin-block: 1rem; padding: 1rem; }
  table { border-collapse: collapse; table-layout: fixed; width: 100%; }
  th, td { border-bottom: 1px solid #e0e3eb; padding: .45rem; text-align: left;
           vertical-align: top; overflow-wrap: anywhere; }
  th:nth-child(1) { width: 23%; }
  th:nth-child(2) { width: 12%; }
  table code { white-space: pre-wrap; }
</style>
<body>
<h1>Notion secret scan</h1>
"""


def write_report(summary: ScanSummary, pages: list[PageFindings], failures: list[ScanWork]) -> None:
    """Write a private HTML report and publish it with an atomic replacement."""
    path = summary.report_path
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".report-", delete=False
    ) as report:
        temporary = Path(report.name)
        try:
            report.write(render_report(summary, pages, failures))
            report.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def render_report(summary: ScanSummary, pages: list[PageFindings], failures: list[ScanWork]) -> str:
    """Render the status and findings as standalone HTML."""
    status = "Incomplete" if summary.exit_code in {1, 130} else "Complete"
    if summary.interrupted:
        status += " (interrupted)"
    parts = [
        REPORT_HEAD,
        f"<p><strong>{status}.</strong> {summary.checked} pages checked, "
        f"{summary.reused} cached results, {summary.findings} findings, "
        f"{summary.failed} failed and {summary.pending} pending items.</p>\n",
    ]
    if failures:
        parts.append("<section><h2>Failed items</h2><ul>\n")
        for work in failures:
            parts.append(
                f"<li>{escape(work.kind)} <code>{escape(work.id)}</code> "
                f"— {escape(work.error or '')}</li>\n"
            )
        parts.append("</ul></section>\n")
    for page in pages:
        parts.append(
            f"<section><h2>{page_heading(page)}</h2>\n"
            "<table><thead><tr><th>Rule</th><th>Lines</th><th>Secret</th></tr></thead><tbody>\n"
        )
        for finding in page.findings:
            location = str(finding.start_line)
            if finding.end_line != finding.start_line:
                location += f"–{finding.end_line}"
            parts.append(
                f"<tr><td>{escape(finding.rule)}</td><td>{location}</td>"
                f"<td><code>{escape(finding.secret)}</code></td></tr>\n"
            )
        parts.append("</tbody></table></section>\n")
    parts.append("</body>\n</html>\n")
    return "".join(parts)


def page_heading(page: PageFindings) -> str:
    """Link the escaped page title when the API provides a valid web URL."""
    title = escape(page.title or page.page_id)
    if page.url:
        try:
            url = urlsplit(page.url)
        except ValueError:
            return title
        if url.scheme in {"https", "http"} and url.hostname:
            return f'<a href="{escape(page.url)}" rel="noreferrer">{title}</a>'
    return title
