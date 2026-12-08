from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path

from notion.client import ABCNotionScanClient, NotionError
from notion.resources import ScanBatch, ScanCursor, ScanPage
from secret_scan.client import ABCGitleaksClient, ScanError
from secret_scan.report import write_report
from secret_scan.resources import Finding, ScanSummary, ScanWork
from secret_scan.state import ScanState

type WorkResult = ScanBatch | ScanPage | list[Finding] | None


class ScanRunner:
    """Resume Notion discovery, page downloads and Gitleaks checks."""

    def __init__(
        self, notion: ABCNotionScanClient, gitleaks: ABCGitleaksClient, state: ScanState
    ) -> None:
        """Initialize class instance."""
        self._notion = notion
        self._gitleaks = gitleaks
        self._state = state

    def run(
        self,
        report_path: Path,
        *,
        workers: int = 1,
        on_progress: Callable[[int], None] | None = None,
    ) -> ScanSummary:
        """Process pending work and write the current results as HTML."""
        self._state.begin()
        interrupted = False
        try:
            self._process_queue(workers, on_progress)
        except KeyboardInterrupt:
            interrupted = True

        pages = self._state.page_findings()
        summary = self._state.summarize(
            report_path, sum(len(page.findings) for page in pages), interrupted
        )
        write_report(summary, pages, self._state.failures())
        if summary.exit_code in {0, 2}:
            self._state.finish()
        return summary

    def _process_queue(self, workers: int, on_progress: Callable[[int], None] | None) -> None:
        """Run independent work concurrently and commit results in this thread."""
        checked = self._state.checked_pages()
        if on_progress is not None:
            on_progress(checked)

        pool = ThreadPoolExecutor(max_workers=workers)
        active: dict[Future[WorkResult], ScanWork] = {}
        drained = False
        try:
            while True:
                self._fill_workers(pool, active, workers)
                if not active:
                    drained = True
                    return
                completed, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in completed:
                    work = active.pop(future)
                    try:
                        result = future.result()
                    except (NotionError, ScanError) as exc:
                        self._state.fail_work(work, str(exc))
                        if work.kind == "search" or (
                            isinstance(exc, NotionError) and exc.status_code == 401
                        ):
                            return
                        continue
                    if self._record_result(work, result):
                        checked += 1
                        if on_progress is not None:
                            on_progress(checked)
        finally:
            if not drained:
                self._notion.cancel()
                self._gitleaks.cancel()
            pool.shutdown(cancel_futures=True)

    def _fill_workers(
        self, pool: ThreadPoolExecutor, active: dict[Future[WorkResult], ScanWork], workers: int
    ) -> None:
        """Submit up to one operation per unfinished Notion object."""
        if len(active) == workers:
            return
        claimed = {(work.kind, work.id) for work in active.values()}
        for work in self._state.queued_work(workers):
            if (work.kind, work.id) in claimed:
                continue
            active[self._submit(pool, work)] = work
            if len(active) == workers:
                return

    def _submit(self, pool: ThreadPoolExecutor, work: ScanWork) -> Future[WorkResult]:
        """Dispatch discovery, a download or a scan of checkpointed text."""
        if work.kind != "page":
            return pool.submit(self._notion.discover, work, work.cursor or ScanCursor())
        if work.status == "downloaded":
            text, cached = self._state.downloaded_page(work.id)
            return pool.submit(self._scan_download, text, cached)
        return pool.submit(self._notion.download, work.id)

    def _scan_download(self, text: str, cached: bool) -> list[Finding] | None:
        """Check downloaded text when the page has no cached findings."""
        return None if cached else self._gitleaks.scan(text)

    def _record_result(self, work: ScanWork, result: WorkResult) -> bool:
        """Commit a completed operation and indicate whether a page was checked."""
        if isinstance(result, ScanBatch):
            self._state.save_batch(work, result)
        elif isinstance(result, ScanPage):
            self._state.save_download(work.id, result)
        elif work.status == "downloaded":
            self._state.save_findings(work.id, result)
            return True
        else:
            self._state.skip_page(work.id)
        return False
