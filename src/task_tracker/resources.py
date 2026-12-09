from datetime import date, timedelta
from urllib.parse import urlparse

from pydantic import BaseModel, field_validator

from notion.resources import Task

DATE_OFFSETS = {
    "today": 0,
    "td": 0,
    "tomorrow": 1,
    "tommorow": 1,
    "tm": 1,
    "nextday": 1,
    "nd": 1,
    "yesterday": -1,
    "ys": -1,
    "nextweek": 7,
    "nw": 7,
    "nextmonth": 30,
    "nm": 30,
}

WEEKDAY_NAMES = (
    ("monday", "понедельник", "пн"),
    ("tuesday", "вторник"),
    ("wednesday", "wd", "среда"),
    ("thursday", "четверг", "чт"),
    ("friday", "пятница", "пт"),
    ("saturday", "суббота", "сб"),
    ("sunday", "воскресенье", "вс"),
)


class PullRequestRef(BaseModel):
    """Pull request reference parsed from a Git hosting URL."""

    owner: str
    repo: str
    number: int
    url: str

    @property
    def task_name(self) -> str:
        """Build the default task name for this pull request."""
        return f"PR #{self.number} {self.owner}/{self.repo}"


class TaskOverrides(BaseModel):
    """Optional task fields supplied from CLI flags."""

    name: str | None = None
    level: str | None = None
    status: str | None = None
    until: date | None = None
    url: str | None = None

    @field_validator("name", "level", "status", "url")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        """Normalize optional CLI text fields."""
        if value is None:
            return None
        value = value.strip()
        return value or None


class TaskAddResult(BaseModel):
    """Result of adding or finding a task."""

    task: Task
    created: bool


class TaskDeleteResult(BaseModel):
    """Result of deleting tasks."""

    tasks: list[Task]

    @property
    def task(self) -> Task:
        """Return the first deleted task."""
        return self.tasks[0]


def parse_date_offset(value: str, *, today: date | None = None) -> date:
    """Parse a weekday, named date, ISO date, or relative day offset."""
    normalized = value.strip().lower()
    if today is None:
        today = date.today()

    if len(normalized) >= 2:
        for weekday, names in enumerate(WEEKDAY_NAMES):
            if any(name.startswith(normalized[:3]) for name in names):
                offset = (weekday - today.weekday()) % 7 or 7
                return today + timedelta(days=offset)

    offset = DATE_OFFSETS.get(normalized)
    if offset is None:
        try:
            offset = int(normalized)
        except ValueError:
            return date.fromisoformat(normalized)

    try:
        return today + timedelta(days=offset)
    except OverflowError as exc:
        raise ValueError(f"Day offset is out of range: {value}") from exc


def parse_github_pull_request_url(value: str) -> PullRequestRef | None:
    """Parse a GitHub or GitLab pull request URL."""
    parsed = urlparse(value)
    host = parsed.hostname or ""
    if parsed.scheme not in {"http", "https"} or not is_git_host(host):
        return None

    parts = [part for part in parsed.path.split("/") if part]
    pull_marker = pull_request_marker_index(parts)
    if pull_marker is None or pull_marker + 1 >= len(parts):
        return None
    repo_marker = repository_marker_index(parts, pull_marker)
    if repo_marker < 1:
        return None

    try:
        number = int(parts[pull_marker + 1])
    except ValueError:
        return None

    return PullRequestRef(
        owner="/".join(parts[:repo_marker]),
        repo=parts[repo_marker],
        number=number,
        url=value,
    )


def parse_jira_issue_code(value: str) -> str | None:
    """Parse a Jira issue code from a URL or raw key."""
    normalized = value.strip()
    if not normalized:
        return None

    parsed = urlparse(normalized)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        parts = [part for part in parsed.path.split("/") if part]
        if not parts:
            return None
        candidate = parts[-1]
    else:
        candidate = normalized

    if not candidate or "-" not in candidate:
        return None

    project, number = candidate.rsplit("-", maxsplit=1)
    if not project or not number.isdigit():
        return None

    if not project.replace("-", "").replace("_", "").isalnum():
        return None

    return candidate


def is_git_host(host: str) -> bool:
    """Check if a hostname looks like GitHub or GitLab."""
    normalized = host.lower()
    return "github" in normalized or "gitlab" in normalized


def pull_request_marker_index(parts: list[str]) -> int | None:
    """Find the path segment that identifies a pull request."""
    if "pull" in parts:
        return parts.index("pull")
    if "merge_requests" in parts:
        return parts.index("merge_requests")
    return None


def repository_marker_index(parts: list[str], pull_marker: int) -> int:
    """Find the path segment that identifies the repository."""
    if pull_marker > 0 and parts[pull_marker - 1] == "-":
        return pull_marker - 2
    return pull_marker - 1
