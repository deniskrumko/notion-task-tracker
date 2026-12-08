from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from notion.resources import ScanCursor, ScanTarget


class Finding(BaseModel):
    """Secret and source location reported by Gitleaks."""

    rule: str = Field(alias="RuleID")
    secret: str = Field(alias="Secret")
    start_line: int = Field(alias="StartLine")
    end_line: int = Field(alias="EndLine")


class PageFindings(BaseModel):
    """Notion page metadata and its current findings."""

    title: str
    url: str | None
    page_id: str
    findings: list[Finding]


class ScanWork(ScanTarget):
    """Persisted status of one discovered Notion object."""

    status: Literal["pending", "downloaded", "done", "skipped"]
    cursor: ScanCursor | None
    error: str | None


class ScanSummary(BaseModel):
    """Counts, completion status and report path for a scan run."""

    checked: int
    reused: int
    failed: int
    pending: int
    findings: int
    report_path: Path
    interrupted: bool

    @property
    def exit_code(self) -> int:
        """Return the CLI status for the scan outcome."""
        if self.interrupted:
            return 130
        if self.failed or self.pending:
            return 1
        return 2 if self.findings else 0
