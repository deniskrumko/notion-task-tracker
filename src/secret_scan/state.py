import os
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path

from notion.resources import ScanBatch, ScanCursor, ScanPage, ScanTarget
from secret_scan.client import FINDINGS, ScanError
from secret_scan.resources import Finding, PageFindings, ScanSummary, ScanWork

SCHEMA = """
CREATE TABLE IF NOT EXISTS active_run (id INTEGER PRIMARY KEY CHECK (id = 1));

CREATE TABLE IF NOT EXISTS work (
    sequence INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    cursor TEXT,
    error TEXT,
    reused INTEGER NOT NULL DEFAULT 0,
    UNIQUE (kind, id)
);

CREATE INDEX IF NOT EXISTS work_available ON work (sequence)
WHERE status IN ('pending', 'downloaded') AND error IS NULL;

CREATE TABLE IF NOT EXISTS pages (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    url TEXT,
    text TEXT NOT NULL,
    digest TEXT NOT NULL,
    findings TEXT
);
"""


@contextmanager
def scan_workspace(directory: Path) -> Iterator[None]:
    """Keep scan artifacts private and prevent concurrent writers."""
    import fcntl

    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    descriptor = os.open(directory / ".lock", os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ScanError("A Notion scan is already running in this directory") from exc
        yield
    finally:
        os.close(descriptor)


class ScanState:
    """SQLite checkpoints and page cache for one Notion integration."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialize class instance."""
        self._db = connection
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)

    @classmethod
    @contextmanager
    def open(cls, path: Path) -> Iterator["ScanState"]:
        """Open a private state database for the duration of a scan."""
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(path)) as connection:
            yield cls(connection)

    def begin(self) -> None:
        """Start discovery for a new run or retry errors from the active run."""
        with self._db:
            if self._db.execute("SELECT 1 FROM active_run").fetchone() is None:
                self._db.execute("INSERT INTO active_run VALUES (1)")
                self._db.execute("DELETE FROM work")
                self._enqueue([ScanTarget(kind="search", id="workspace")])
            else:
                self._db.execute("UPDATE work SET error = NULL WHERE error IS NOT NULL")

    def finish(self) -> None:
        """Mark the run complete after its report has been written."""
        with self._db:
            self._db.execute("DELETE FROM active_run")

    def queued_work(self, limit: int) -> list[ScanWork]:
        """Read a bounded batch of unfinished objects in discovery order."""
        rows = self._db.execute(
            """
            SELECT kind, id, status, cursor, error FROM work
            WHERE status IN ('pending', 'downloaded') AND error IS NULL
            ORDER BY sequence LIMIT ?
            """,
            (limit,),
        )
        return [self._work_from_row(row) for row in rows]

    def save_batch(self, target: ScanTarget, batch: ScanBatch) -> None:
        """Commit discovered objects and their continuation in one transaction."""
        cursor = batch.cursor.model_dump_json() if batch.cursor else None
        status = "pending" if batch.cursor or batch.error else "done"
        with self._db:
            self._enqueue(batch.targets)
            self._db.execute(
                "UPDATE work SET cursor = ?, status = ?, error = ? WHERE kind = ? AND id = ?",
                (cursor, status, batch.error, target.kind, target.id),
            )

    def save_download(self, page_id: str, page: ScanPage) -> None:
        """Commit a page, its child references and its current content hash."""
        digest = sha256(page.text.encode("utf-8")).hexdigest()
        with self._db:
            self._db.execute(
                """
                INSERT INTO pages (id, title, url, text, digest) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (id) DO UPDATE SET
                    title = excluded.title,
                    url = excluded.url,
                    text = excluded.text,
                    digest = excluded.digest,
                    findings = CASE WHEN pages.digest = excluded.digest THEN pages.findings END
                """,
                (page_id, page.title, page.url, page.text, digest),
            )
            self._enqueue(page.targets)
            self._db.execute(
                "UPDATE work SET status = 'downloaded' WHERE kind = 'page' AND id = ?", (page_id,)
            )

    def downloaded_page(self, page_id: str) -> tuple[str, bool]:
        """Return checkpointed page text and whether it already has a result."""
        row = self._db.execute(
            "SELECT text, findings IS NOT NULL AS cached FROM pages WHERE id = ?", (page_id,)
        ).fetchone()
        return row["text"], bool(row["cached"])

    def save_findings(self, page_id: str, findings: list[Finding] | None) -> None:
        """Commit a new or cached result and mark the page checked."""
        with self._db:
            if findings is not None:
                self._db.execute(
                    "UPDATE pages SET findings = ? WHERE id = ?",
                    (FINDINGS.dump_json(findings, by_alias=True).decode("utf-8"), page_id),
                )
            self._db.execute(
                "UPDATE work SET status = 'done', reused = ? WHERE kind = 'page' AND id = ?",
                (findings is None, page_id),
            )

    def skip_page(self, page_id: str) -> None:
        """Mark a trashed page as outside the current scan."""
        with self._db:
            self._db.execute(
                "UPDATE work SET status = 'skipped' WHERE kind = 'page' AND id = ?", (page_id,)
            )

    def fail_work(self, target: ScanTarget, message: str) -> None:
        """Record a retryable failure without advancing its checkpoint."""
        with self._db:
            self._db.execute(
                "UPDATE work SET error = ? WHERE kind = ? AND id = ?",
                (message, target.kind, target.id),
            )

    def page_findings(self) -> list[PageFindings]:
        """Read findings belonging to pages checked in the active run."""
        rows = self._db.execute(
            """
            SELECT pages.id, pages.title, pages.url, pages.findings
            FROM pages JOIN work ON work.kind = 'page' AND work.id = pages.id
            WHERE work.status = 'done' AND pages.findings <> '[]'
            ORDER BY pages.title COLLATE NOCASE, pages.id
            """
        )
        return [
            PageFindings(
                page_id=row["id"],
                title=row["title"],
                url=row["url"],
                findings=FINDINGS.validate_json(row["findings"]),
            )
            for row in rows
        ]

    def failures(self) -> list[ScanWork]:
        """Read errors from the latest attempt in queue order."""
        rows = self._db.execute(
            "SELECT kind, id, status, cursor, error FROM work "
            "WHERE error IS NOT NULL ORDER BY sequence"
        )
        return [self._work_from_row(row) for row in rows]

    def checked_pages(self) -> int:
        """Count pages with committed results in the active run."""
        row = self._db.execute(
            "SELECT COUNT(*) AS checked FROM work WHERE kind = 'page' AND status = 'done'"
        ).fetchone()
        return row["checked"]

    def summarize(self, report_path: Path, findings: int, interrupted: bool) -> ScanSummary:
        """Count completed, failed and unfinished work in the active run."""
        row = self._db.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE reused = 1) AS reused,
                COUNT(*) FILTER (WHERE error IS NOT NULL) AS failed,
                COUNT(*) FILTER (
                    WHERE status IN ('pending', 'downloaded') AND error IS NULL
                ) AS pending
            FROM work
            """
        ).fetchone()
        return ScanSummary(
            checked=self.checked_pages(),
            reused=row["reused"],
            failed=row["failed"],
            pending=row["pending"],
            findings=findings,
            report_path=report_path,
            interrupted=interrupted,
        )

    def _enqueue(self, targets: Iterable[ScanTarget]) -> None:
        """Add newly discovered objects without resetting existing work."""
        self._db.executemany(
            "INSERT INTO work (kind, id) VALUES (?, ?) ON CONFLICT (kind, id) DO NOTHING",
            ((target.kind, target.id) for target in targets),
        )

    @staticmethod
    def _work_from_row(row: sqlite3.Row) -> ScanWork:
        """Read a work item and its saved pagination cursor."""
        values = dict(row)
        if values["cursor"]:
            values["cursor"] = ScanCursor.model_validate_json(values["cursor"])
        return ScanWork.model_validate(values)
