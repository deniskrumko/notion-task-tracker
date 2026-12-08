import os
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile

from secret_scan.resources import Finding

REPORT_HEAD = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Gitleaks scan report</title>
<style>
  body { color: #202531; background: #f6f7fb; font: 16px/1.55 system-ui, sans-serif;
         max-width: 72rem; margin: 2rem auto; padding: 0 1rem; }
  h1 { margin-bottom: .25rem; }
  table { background: #fff; border-collapse: collapse; table-layout: fixed; width: 100%; }
  th, td { border-bottom: 1px solid #e0e3eb; padding: .45rem; text-align: left;
           vertical-align: top; overflow-wrap: anywhere; }
  th:nth-child(1) { width: 32%; }
  th:nth-child(2) { width: 18%; }
  th:nth-child(3) { width: 10%; }
  code { white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
<body>
<h1>Gitleaks scan report</h1>
"""


def write_report(path: Path, name: str, source: Path, findings: list[Finding]) -> None:
    """Write a private HTML report and publish it with an atomic replacement."""
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".report-", delete=False
    ) as report:
        temporary = Path(report.name)
        try:
            report.write(render_report(name, source, findings))
            report.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def render_report(name: str, source: Path, findings: list[Finding]) -> str:
    """Render the file paths, line numbers and unmasked findings as standalone HTML."""
    parts = [REPORT_HEAD, f"<p><code>{escape(name)}</code></p>\n"]
    if not findings:
        parts.append("<p>No secrets found.</p>\n")
    else:
        parts.append(
            f"<p>Findings: {len(findings)}</p>\n"
            "<table><thead><tr><th>File</th><th>Rule</th><th>Lines</th><th>Secret</th>"
            "</tr></thead><tbody>\n"
        )
        for finding in sorted(findings, key=lambda item: (item.file, item.start_line, item.rule)):
            file = name if finding.file == str(source) else finding.file.removeprefix(f"{source}!")
            lines = str(finding.start_line)
            if finding.start_line != finding.end_line:
                lines += f"–{finding.end_line}"
            parts.append(
                f"<tr><td><code>{escape(file)}</code></td><td>{escape(finding.rule)}</td>"
                f"<td>{lines}</td><td><code>{escape(finding.secret)}</code></td></tr>\n"
            )
        parts.append("</tbody></table>\n")
    parts.append("</body>\n</html>\n")
    return "".join(parts)
