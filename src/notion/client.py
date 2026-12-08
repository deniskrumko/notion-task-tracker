from abc import ABC, abstractmethod
from collections.abc import Iterator
from concurrent.futures import CancelledError
from threading import Event, Lock
from time import monotonic
from typing import Any, Self

import httpx

from notion.api import (
    NotionError,
    data_sources_api_version,
    notion_headers,
    notion_request,
    paginate_view_query,
    paginated_notion_request,
    supports_data_sources,
    views_api_version,
)
from notion.mapper import page_to_task, task_to_notion_properties
from notion.resources import (
    NotionConfig,
    ScanBatch,
    ScanCursor,
    ScanPage,
    ScanTarget,
    Task,
    TaskCreate,
    TaskTrackerConfig,
)
from notion.scan_content import (
    block_target,
    block_text,
    is_trashed,
    plain_text,
    property_text,
    scan_targets,
)


def is_missing_task_error(error: NotionError) -> bool:
    """Check whether a Notion error means the task cannot be deleted."""
    message = str(error)
    return message.startswith("Notion API error 404:") or (
        message.startswith("Notion API error 400:")
        and "Can't edit block that is archived" in message
    )


class ABCNotionClient(ABC):
    """Abstract client for task tracker operations backed by Notion."""

    @abstractmethod
    def create_task(self, task: TaskCreate) -> Task:
        """Create a task in the tracker."""

    @abstractmethod
    def delete_task(self, task_id: str) -> Task | None:
        """Delete a task by internal ID."""

    @abstractmethod
    def find_task_by_url(self, url: str) -> Task | None:
        """Find a task by URL field."""

    @abstractmethod
    def list_tasks(self) -> list[Task]:
        """List all tasks in the tracker."""

    @abstractmethod
    def list_tasks_by_view(self, view_name: str) -> list[Task]:
        """List tasks through a configured Notion view."""


class NotionClient(ABCNotionClient):
    """HTTP client for a Notion task database."""

    def __init__(self, http_client: httpx.Client, database_id: str, api_version: str) -> None:
        """Initialize class instance."""
        self._http_client = http_client
        self._database_id = database_id
        self._api_version = api_version
        self._data_source_id: str | None = None

    @classmethod
    def from_config(cls, config: TaskTrackerConfig) -> Self:
        """Create a Notion client from runtime configuration."""
        http_client = httpx.Client(
            headers=notion_headers(config.notion.api_token, config.notion.api_version),
            timeout=30,
            base_url=config.notion.base_url,
        )
        return cls(
            http_client=http_client,
            database_id=config.database.id,
            api_version=config.notion.api_version,
        )

    def create_task(self, task: TaskCreate) -> Task:
        """Create a task in the tracker."""
        payload = {
            "parent": self._task_parent(),
            "properties": task_to_notion_properties(task),
        }
        data = notion_request(self._http_client, "POST", "/pages", json=payload)
        return page_to_task(data)

    def delete_task(self, task_id: str) -> Task | None:
        """Delete a task by internal ID."""
        try:
            data = notion_request(
                self._http_client,
                "PATCH",
                f"/pages/{task_id}",
                json=self._delete_task_payload(),
            )
        except NotionError as exc:
            if is_missing_task_error(exc):
                return None
            raise
        return page_to_task(data)

    def _delete_task_payload(self) -> dict[str, bool]:
        """Build the task deletion payload for the configured API version."""
        if supports_data_sources(self._api_version):
            return {"in_trash": True}
        return {"archived": True}

    def find_task_by_url(self, url: str) -> Task | None:
        """Find a task by URL field."""
        payload = {
            "filter": {
                "property": "URL",
                "url": {
                    "equals": url,
                },
            },
            "page_size": 1,
        }
        data = notion_request(
            self._http_client,
            "POST",
            self._query_path(),
            json=payload,
        )
        results = data.get("results", [])
        if not results:
            return None
        return page_to_task(results[0])

    def list_tasks(self) -> list[Task]:
        """List all tasks in the tracker."""
        return [
            page_to_task(page)
            for page in paginated_notion_request(
                self._http_client,
                "POST",
                self._query_path(),
            )
        ]

    def list_tasks_by_view(self, view_name: str) -> list[Task]:
        """List tasks through a configured Notion view."""
        view_id = self._find_view_id_by_name(view_name)
        query = notion_request(
            self._http_client,
            "POST",
            f"/views/{view_id}/queries",
            json={"page_size": 100},
            notion_version=views_api_version(self._api_version),
        )
        query_id = str(query["id"])
        try:
            return [
                page_to_task(page)
                for page in self._hydrate_pages(
                    paginate_view_query(
                        self._http_client,
                        view_id,
                        query_id,
                        query,
                        views_api_version(self._api_version),
                    )
                )
            ]
        finally:
            notion_request(
                self._http_client,
                "DELETE",
                f"/views/{view_id}/queries/{query_id}",
                notion_version=views_api_version(self._api_version),
            )

    def _task_parent(self) -> dict[str, str]:
        """Build a Notion parent object for new tasks."""
        if supports_data_sources(self._api_version):
            return {"data_source_id": self._get_data_source_id()}
        return {"database_id": self._database_id}

    def _query_path(self) -> str:
        """Build the task query endpoint for the configured API version."""
        if supports_data_sources(self._api_version):
            return f"/data_sources/{self._get_data_source_id()}/query"
        return f"/databases/{self._database_id}/query"

    def _get_data_source_id(self) -> str:
        """Return the first data source ID for the configured database."""
        if self._data_source_id is not None:
            return self._data_source_id

        database = notion_request(
            self._http_client,
            "GET",
            f"/databases/{self._database_id}",
            notion_version=data_sources_api_version(self._api_version),
        )
        data_sources = database.get("data_sources", [])
        if not data_sources:
            raise NotionError(f'Database "{self._database_id}" has no data sources')

        self._data_source_id = str(data_sources[0]["id"])
        return self._data_source_id

    def _hydrate_pages(self, pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Retrieve full page objects for page references."""
        hydrated_pages: list[dict[str, Any]] = []
        for page in pages:
            if page.get("properties"):
                hydrated_pages.append(page)
                continue
            hydrated_pages.append(
                notion_request(
                    self._http_client,
                    "GET",
                    f"/pages/{page['id']}",
                    notion_version=self._api_version,
                )
            )
        return hydrated_pages

    def _find_view_id_by_name(self, view_name: str) -> str:
        """Find a Notion view ID by exact display name."""
        view_refs = paginated_notion_request(
            self._http_client,
            "GET",
            "/views",
            params={"database_id": self._database_id},
            notion_version=views_api_version(self._api_version),
        )
        for view_ref in view_refs:
            view = notion_request(
                self._http_client,
                "GET",
                f"/views/{view_ref['id']}",
                notion_version=views_api_version(self._api_version),
            )
            if view.get("name") == view_name:
                return str(view["id"])

        raise NotionError(f'View "{view_name}" was not found')

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._http_client.close()

    def __enter__(self) -> Self:
        """Enter runtime context."""
        return self

    def __exit__(self, *args: object) -> None:
        """Exit runtime context."""
        self.close()


class ABCNotionScanClient(ABC):
    """Read-only access to Notion pages and their discovery endpoints."""

    @abstractmethod
    def discover(self, target: ScanTarget, cursor: ScanCursor) -> ScanBatch:
        """Discover a batch of pages or databases."""

    @abstractmethod
    def download(self, page_id: str) -> ScanPage | None:
        """Download the text of an active page."""

    @abstractmethod
    def cancel(self) -> None:
        """Stop issuing requests for the current scan."""


class NotionScanClient(ABCNotionScanClient):
    """HTTP client for discovering and downloading Notion page text."""

    def __init__(self, http_client: httpx.Client) -> None:
        """Initialize class instance."""
        self._http_client = http_client
        self._cancelled = Event()
        self._retry_lock = Lock()
        self._retry_at = 0.0

    @classmethod
    def from_config(cls, config: NotionConfig) -> Self:
        """Connect with a Notion API version that supports data sources."""
        return cls(
            httpx.Client(
                headers=notion_headers(
                    config.api_token, data_sources_api_version(config.api_version)
                ),
                timeout=30,
                base_url=config.base_url,
            )
        )

    def __enter__(self) -> Self:
        """Enter runtime context."""
        return self

    def __exit__(self, *args: object) -> None:
        """Close the underlying HTTP client."""
        self._http_client.close()

    def cancel(self) -> None:
        """Wake waiting workers and prevent further API requests."""
        self._cancelled.set()

    def discover(self, target: ScanTarget, cursor: ScanCursor) -> ScanBatch:
        """Discover a batch and restart an expired pagination cursor if needed."""
        if target.kind == "database":
            data = self._request("GET", f"/databases/{target.id}")
            targets = (
                []
                if is_trashed(data)
                else [
                    ScanTarget(kind="data_source", id=source["id"])
                    for source in data.get("data_sources", [])
                ]
            )
            return ScanBatch(targets=targets)

        try:
            return self._discover_batch(target, cursor)
        except NotionError as exc:
            if exc.status_code != 400 or cursor.token is None:
                raise
            return self._discover_batch(target, ScanCursor(window_start=cursor.window_start))

    def _discover_batch(self, target: ScanTarget, cursor: ScanCursor) -> ScanBatch:
        """Read one Notion search result or data source query response."""
        payload: dict[str, Any] = {"page_size": 100}
        if cursor.token:
            payload["start_cursor"] = cursor.token
        if target.kind == "data_source":
            path = f"/data_sources/{target.id}/query"
            payload["sorts"] = [{"timestamp": "created_time", "direction": "ascending"}]
            if cursor.window_start:
                payload["filter"] = {
                    "timestamp": "created_time",
                    "created_time": {"on_or_after": cursor.window_start},
                }
        else:
            path = "/search"
        data = self._request("POST", path, json=payload)
        rows = data["results"]
        targets = scan_targets(rows)
        token = self._next_token(data, cursor.token)
        last_created = next(
            (row["created_time"] for row in reversed(rows) if row.get("created_time")),
            cursor.last_created,
        )
        limited = cursor.limited or (data.get("request_status") or {}).get("type") == "incomplete"
        if token:
            return ScanBatch(
                targets=targets,
                cursor=ScanCursor(
                    token=token,
                    window_start=cursor.window_start,
                    last_created=last_created,
                    limited=limited,
                ),
            )
        if not limited:
            return ScanBatch(targets=targets)
        if target.kind == "data_source" and last_created and last_created != cursor.window_start:
            return ScanBatch(targets=targets, cursor=ScanCursor(window_start=last_created))
        return ScanBatch(targets=targets, error="Notion returned an incomplete listing")

    def download(self, page_id: str) -> ScanPage | None:
        """Collect page properties, block text and child page references."""
        page = self._request("GET", f"/pages/{page_id}")
        if is_trashed(page):
            return None
        title = ""
        lines = []
        for name, prop in sorted(page.get("properties", {}).items()):
            prop = self._expand_rich_text_property(page_id, prop)
            if prop["type"] == "title":
                title = plain_text(prop["title"])
            values = list(property_text(prop))
            if values:
                lines.append(f"{name}: {values[0]}")
                lines.extend(values[1:])

        targets = []
        stack = [(page_id, self._block_children(page_id))]
        ancestors = {page_id}
        while stack:
            parent_id, blocks = stack[-1]
            block = next(blocks, None)
            if block is None:
                stack.pop()
                ancestors.remove(parent_id)
                continue
            if is_trashed(block):
                continue
            lines.extend(block_text(block))
            if target := block_target(block):
                targets.append(target)
            if block["type"] in {"child_page", "child_database"}:
                continue
            child_id = self._child_block_id(block)
            if child_id and child_id not in ancestors:
                ancestors.add(child_id)
                stack.append((child_id, self._block_children(child_id)))

        return ScanPage(title=title, url=page.get("url"), text="\n".join(lines), targets=targets)

    def _expand_rich_text_property(self, page_id: str, prop: dict[str, Any]) -> dict[str, Any]:
        """Read all rich text runs when the page response can be truncated."""
        kind = prop["type"]
        if kind not in {"title", "rich_text"} or len(prop.get(kind) or []) < 25:
            return prop
        items = [item[kind] for item in self._get_all(f"/pages/{page_id}/properties/{prop['id']}")]
        return {**prop, kind: items}

    def _block_children(self, block_id: str) -> Iterator[dict[str, Any]]:
        """Read the immediate children of a page or block."""
        yield from self._get_all(f"/blocks/{block_id}/children")

    def _get_all(self, path: str) -> Iterator[dict[str, Any]]:
        """Follow all cursor pages of a Notion GET endpoint."""
        token = None
        params: dict[str, Any] = {"page_size": 100}
        while True:
            if token:
                params["start_cursor"] = token
            data = self._request("GET", path, params=params)
            yield from data["results"]
            token = self._next_token(data, token)
            if token is None:
                return

    @staticmethod
    def _child_block_id(block: dict[str, Any]) -> str | None:
        """Find the child container for a regular or synced block."""
        if block["type"] == "synced_block":
            source = block["synced_block"].get("synced_from")
            if source:
                return source.get("block_id")
        return block["id"] if block.get("has_children") else None

    @staticmethod
    def _next_token(data: dict[str, Any], previous: str | None) -> str | None:
        """Validate the continuation of a paginated Notion response."""
        if not data.get("has_more"):
            return None
        token = data.get("next_cursor")
        if not isinstance(token, str) or not token or token == previous:
            raise NotionError("Notion returned an invalid pagination cursor")
        return token

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Retry transient Notion failures without exposing response bodies."""
        for attempt in range(4):
            self._wait_for_retry()
            try:
                return notion_request(self._http_client, method, path, json=json, params=params)
            except NotionError as exc:
                status = exc.status_code
                delay = (
                    int(exc.retry_after)
                    if exc.retry_after.isascii() and exc.retry_after.isdecimal()
                    else 2**attempt
                )
                throttled = status in {429, 529}
                if throttled:
                    with self._retry_lock:
                        self._retry_at = max(self._retry_at, monotonic() + delay)
                if attempt == 3 or (status != 429 and (status is None or status < 500)):
                    raise NotionError(
                        f"Notion API returned HTTP {status}", status_code=status
                    ) from exc
                if not throttled:
                    self._cancelled.wait(min(delay, 30))
            except httpx.RequestError as exc:
                if attempt == 3:
                    raise NotionError(f"Notion connection failed ({type(exc).__name__})") from exc
                self._cancelled.wait(2**attempt)
            except ValueError as exc:
                raise NotionError("Notion returned an invalid JSON response") from exc
        raise AssertionError("Notion retry loop exited unexpectedly")

    def _wait_for_retry(self) -> None:
        """Share rate limit pauses across the workers using this connection."""
        while not self._cancelled.is_set():
            with self._retry_lock:
                remaining = self._retry_at - monotonic()
            if remaining <= 0:
                return
            self._cancelled.wait(remaining)
        raise CancelledError
