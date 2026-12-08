from hashlib import sha256
from pathlib import Path
from sqlite3 import Error as SQLiteError

from rich.console import Console
from rich.text import Text

from notion.client import NotionError, NotionScanClient
from notion.resources import NotionConfig
from secret_scan.client import GitleaksClient, ScanError
from secret_scan.runner import ScanRunner
from secret_scan.state import ScanState, scan_workspace

DEFAULT_SCAN_WORKERS = 4


def run_scan_command(
    config: NotionConfig, directory: Path, console: Console, *, workers: int = DEFAULT_SCAN_WORKERS
) -> int:
    """Run a resumable Notion scan and print the path to its report."""
    directory = directory.resolve()
    scope = "\0".join((config.base_url, config.api_version, config.api_token))
    state_name = f"state-{sha256(scope.encode()).hexdigest()[:32]}.sqlite3"
    try:
        gitleaks = GitleaksClient.from_path(directory)
        with (
            scan_workspace(directory),
            ScanState.open(directory / state_name) as state,
            NotionScanClient.from_config(config) as notion,
            console.status("Preparing Notion scan…") as status,
        ):
            summary = ScanRunner(notion, gitleaks, state).run(
                directory / "report.html",
                workers=workers,
                on_progress=lambda checked: status.update(
                    f"Scanning Notion pages… {checked} checked"
                ),
            )
    except (OSError, SQLiteError) as exc:
        raise ScanError(f"Could not access scan artifacts ({type(exc).__name__})") from exc
    except NotionError as exc:
        raise ScanError(str(exc)) from exc

    console.print(
        f"{summary.checked} pages checked, {summary.reused} cached results, "
        f"{summary.findings} findings, {summary.failed} failed and {summary.pending} pending items."
    )
    console.print(Text(f"HTML report: {summary.report_path}"))
    return summary.exit_code
