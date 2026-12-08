from itertools import count

from notion.client import ABCNotionClient, ABCNotionScanClient
from notion.resources import ScanBatch, ScanCursor, ScanPage, ScanTarget, Task, TaskCreate


class MockNotionClient(ABCNotionClient):
    """In-memory Notion client for tests and local dry runs."""

    def __init__(self, tasks: list[Task] | None = None) -> None:
        """Initialize class instance."""
        self.tasks = list(tasks or [])
        self._ids = count(len(self.tasks) + 1)

    def create_task(self, task: TaskCreate) -> Task:
        """Create a task in the tracker."""
        created = Task(
            id=str(next(self._ids)),
            name=task.name,
            level=task.level,
            status=task.status,
            until=task.until,
            url=task.url,
        )
        self.tasks.append(created)
        return created

    def delete_task(self, task_id: str) -> Task | None:
        """Delete a task by internal ID."""
        for index, task in enumerate(self.tasks):
            if task.id == task_id:
                return self.tasks.pop(index)
        return None

    def find_task_by_url(self, url: str) -> Task | None:
        """Find a task by URL field."""
        return next((task for task in self.tasks if task.url == url), None)

    def list_tasks(self) -> list[Task]:
        """List all tasks in the tracker."""
        return list(self.tasks)

    def list_tasks_by_view(self, view_name: str) -> list[Task]:
        """List tasks through a configured Notion view."""
        return [task for task in self.tasks if view_name in task.name]


class MockNotionScanClient(ABCNotionScanClient):
    """In-memory Notion scan client with recorded requests."""

    def __init__(
        self,
        pages: dict[str, ScanPage | None],
        batches: dict[tuple[str, str, str | None], ScanBatch],
    ) -> None:
        """Initialize class instance."""
        self.pages = pages
        self.batches = batches
        self.downloads: list[str] = []
        self.discoveries: list[tuple[str, str, str | None]] = []

    def discover(self, target: ScanTarget, cursor: ScanCursor) -> ScanBatch:
        """Return the configured discovery batch for the cursor."""
        key = (target.kind, target.id, cursor.token)
        self.discoveries.append(key)
        return self.batches[key]

    def download(self, page_id: str) -> ScanPage | None:
        """Return the configured page text."""
        self.downloads.append(page_id)
        return self.pages[page_id]

    def cancel(self) -> None:
        """Complete cancellation without issuing requests."""
