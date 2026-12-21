import webbrowser
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from rich.console import Console
from rich.text import Text

from secret_scan.client import GitleaksClient, ScanError
from secret_scan.report import write_report


def run_scan_command(path: Path, console: Console) -> int:
    """Scan a local file and write an HTML report only for detected secrets."""
    path = path.expanduser().absolute()
    source = path.resolve()
    if not source.is_file():
        raise ScanError(f"Expected a file at {path}")
    report = path.with_name("gitleaks.html")
    if report.exists() and report.samefile(source):
        raise ScanError(f"The report would overwrite the input file {path}")
    if path.suffix.lower() == ".zip":
        try:
            with ZipFile(source):
                pass
        except (BadZipFile, UnicodeError) as exc:
            raise ScanError(f"Could not read ZIP archive {path}") from exc

    scanner = GitleaksClient.from_path()
    with console.status(Text(f"Scanning {path.name} with Gitleaks…")):
        findings = scanner.scan(source)

    if not findings:
        console.print("No secrets found.", style="green")
        return 0

    write_report(report, path.name, source, findings)
    console.print(f"Gitleaks found {len(findings)} secrets.")
    console.print(Text(f"HTML report: {report}"))
    try:
        opened = webbrowser.open(report.as_uri())
    except (OSError, webbrowser.Error):
        opened = False
    if not opened:
        console.print("Could not open the report in your browser.", style="yellow")
    return 2
