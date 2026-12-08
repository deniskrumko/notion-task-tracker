from pathlib import Path

from secret_scan.client import ABCGitleaksClient
from secret_scan.resources import Finding


class MockGitleaksClient(ABCGitleaksClient):
    """In-memory Gitleaks substitute with recorded calls."""

    def __init__(self, findings: list[Finding]) -> None:
        """Initialize class instance."""
        self.findings = findings
        self.calls: list[Path] = []

    def scan(self, path: Path) -> list[Finding]:
        """Return configured findings for the supplied file."""
        self.calls.append(path)
        return self.findings
