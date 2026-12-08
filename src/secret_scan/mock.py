from secret_scan.client import ABCGitleaksClient
from secret_scan.resources import Finding


class MockGitleaksClient(ABCGitleaksClient):
    """In-memory Gitleaks substitute with recorded calls."""

    def __init__(self, findings: dict[str, list[Finding]]) -> None:
        """Initialize class instance."""
        self.findings = findings
        self.calls: list[str] = []

    def scan(self, text: str) -> list[Finding]:
        """Return configured findings for page text."""
        self.calls.append(text)
        return self.findings.get(text, [])

    def cancel(self) -> None:
        """Complete cancellation without running subprocesses."""
