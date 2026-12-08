import os
import shutil
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Self

from pydantic import TypeAdapter, ValidationError

from secret_scan.resources import Finding

FINDINGS = TypeAdapter(list[Finding])
LEAK_EXIT_CODE = 3
MAX_ARCHIVE_DEPTH = 8


class ScanError(RuntimeError):
    """Local secret scanning operation failed."""


class ABCGitleaksClient(ABC):
    """Local secret scanner for files and archives."""

    @abstractmethod
    def scan(self, path: Path) -> list[Finding]:
        """Check the file and its archive members for secrets."""


class GitleaksClient(ABCGitleaksClient):
    """Gitleaks subprocess with JSON results on standard output."""

    def __init__(self, executable: Path) -> None:
        """Initialize class instance."""
        self._executable = executable

    @classmethod
    def from_path(cls) -> Self:
        """Locate the installed Gitleaks executable."""
        executable = shutil.which("gitleaks")
        if executable is None:
            raise ScanError("Gitleaks was not found on PATH")
        return cls(Path(executable).resolve())

    def scan(self, path: Path) -> list[Finding]:
        """Run Gitleaks with archive traversal and parse its findings."""
        environment = os.environ.copy()
        environment.pop("GITLEAKS_CONFIG", None)
        environment.pop("GITLEAKS_CONFIG_TOML", None)
        try:
            result = subprocess.run(
                [
                    str(self._executable),
                    "dir",
                    "--no-banner",
                    "--log-level",
                    "error",
                    "--ignore-gitleaks-allow",
                    "--gitleaks-ignore-path",
                    os.devnull,
                    "--max-archive-depth",
                    str(MAX_ARCHIVE_DEPTH),
                    "--report-format",
                    "json",
                    "--report-path",
                    "-",
                    "--exit-code",
                    str(LEAK_EXIT_CODE),
                    "--",
                    str(path),
                ],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=environment,
            )
        except OSError as exc:
            raise ScanError(f"Could not launch Gitleaks ({type(exc).__name__})") from exc
        if result.returncode not in {0, LEAK_EXIT_CODE}:
            raise ScanError(f"Gitleaks exited with status {result.returncode}")
        try:
            findings = FINDINGS.validate_json(result.stdout)
        except ValidationError as exc:
            raise ScanError("Gitleaks returned an invalid JSON report") from exc
        if bool(findings) != (result.returncode == LEAK_EXIT_CODE):
            raise ScanError("Gitleaks exit status did not match its JSON report")
        return findings
