import os
import shutil
import subprocess
from abc import ABC, abstractmethod
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event
from typing import Self

from pydantic import TypeAdapter, ValidationError

from secret_scan.resources import Finding

FINDINGS = TypeAdapter(list[Finding])
LEAK_EXIT_CODE = 3


class ScanError(RuntimeError):
    """Local secret scanning operation failed."""


class ABCGitleaksClient(ABC):
    """Local secret scanner for the text of a single page."""

    @abstractmethod
    def scan(self, text: str) -> list[Finding]:
        """Check page text for secrets."""

    @abstractmethod
    def cancel(self) -> None:
        """Stop active subprocesses for the current scan."""


class GitleaksClient(ABCGitleaksClient):
    """Gitleaks subprocess using standard streams for page text and results."""

    def __init__(self, executable: Path, directory: Path) -> None:
        """Initialize class instance."""
        self._executable = executable
        self._directory = directory
        self._cancelled = Event()

    @classmethod
    def from_path(cls, directory: Path) -> Self:
        """Locate the installed Gitleaks executable."""
        executable = shutil.which("gitleaks")
        if executable is None:
            raise ScanError("Gitleaks was not found on PATH")
        return cls(Path(executable).resolve(), directory)

    def scan(self, text: str) -> list[Finding]:
        """Run the built-in Gitleaks rules and read the findings as JSON."""
        if self._cancelled.is_set():
            raise CancelledError
        environment = os.environ.copy()
        environment.pop("GITLEAKS_CONFIG", None)
        environment.pop("GITLEAKS_CONFIG_TOML", None)
        try:
            with subprocess.Popen(
                [
                    str(self._executable),
                    "stdin",
                    "--no-banner",
                    "--log-level",
                    "error",
                    "--ignore-gitleaks-allow",
                    "--gitleaks-ignore-path",
                    os.devnull,
                    "--report-format",
                    "json",
                    "--report-path",
                    "-",
                    "--exit-code",
                    str(LEAK_EXIT_CODE),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=self._directory,
                env=environment,
            ) as process:
                report = self._read_report(process, text)
                return_code = process.returncode
        except OSError as exc:
            raise ScanError(f"Could not launch Gitleaks ({type(exc).__name__})") from exc
        if return_code not in {0, LEAK_EXIT_CODE}:
            raise ScanError(f"Gitleaks exited with status {return_code}")
        try:
            findings = FINDINGS.validate_json(report)
        except ValidationError as exc:
            raise ScanError("Gitleaks returned an invalid JSON report") from exc
        if bool(findings) != (return_code == LEAK_EXIT_CODE):
            raise ScanError("Gitleaks exit status did not match its JSON report")
        return findings

    def cancel(self) -> None:
        """Stop all in-flight checks for the current scan."""
        self._cancelled.set()

    def _read_report(self, process: subprocess.Popen[bytes], text: str) -> bytes:
        """Read Gitleaks output while checking for cancellation."""
        payload: bytes | None = text.encode("utf-8")
        while not self._cancelled.is_set():
            try:
                report, _ = process.communicate(payload, timeout=0.2)
                return report
            except subprocess.TimeoutExpired:
                payload = None
        process.kill()
        raise CancelledError
