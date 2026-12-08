import json
from concurrent.futures import CancelledError, ThreadPoolExecutor
from queue import Queue
from threading import Barrier, Event
from unittest.mock import Mock

import httpx
import pytest

from notion.client import NotionError, NotionScanClient
from notion.resources import ScanBatch, ScanCursor, ScanTarget
from secret_scan.client import ScanError
from secret_scan.runner import ScanRunner
from secret_scan.state import ScanState


def test_scan_resumes_from_downloaded_page(tmp_path, scan_notion, scan_gitleaks, monkeypatch):
    """Reuse committed results and the in-progress page download after interruption."""
    database = tmp_path / "scan.sqlite3"
    report_path = tmp_path / "report.html"
    stop = Event()
    progress = []

    def check(text):
        """Interrupt the second check after the first result is committed."""
        if text == "two":
            assert stop.wait(timeout=5)
            raise KeyboardInterrupt
        return scan_gitleaks.findings[text]

    def on_progress(checked):
        """Release the interrupt once a page has been checked."""
        progress.append(checked)
        if checked == 1:
            stop.set()

    with monkeypatch.context() as patch:
        patch.setattr(scan_gitleaks, "scan", check)
        with ScanState.open(database) as state:
            first = ScanRunner(scan_notion, scan_gitleaks, state).run(
                report_path, workers=2, on_progress=on_progress
            )

    assert first.exit_code == 130
    assert first.checked == 1
    assert progress == [0, 1]
    assert sorted(scan_notion.downloads) == ["a", "b"]
    html = report_path.read_text()
    assert "Incomplete (interrupted)" in html
    assert "second value" not in html

    progress.clear()
    with ScanState.open(database) as state:
        resumed = ScanRunner(scan_notion, scan_gitleaks, state).run(
            report_path, on_progress=progress.append
        )

    assert resumed.exit_code == 2
    assert resumed.checked == 2
    assert progress == [1, 2]
    assert sorted(scan_notion.downloads) == ["a", "b"]
    assert scan_gitleaks.calls == ["two"]
    html = report_path.read_text()
    assert "&lt;script&gt;&amp;synthetic" in html
    assert "second value" in html
    assert 'href="https://www.notion.so/a"' in html
    assert "javascript:" not in html
    assert report_path.stat().st_mode & 0o777 == 0o600


def test_scan_runs_downloads_and_checks_in_parallel(
    tmp_path, scan_notion, scan_gitleaks, monkeypatch
):
    """Overlap independent pages without scheduling a discovered page twice."""
    downloads = Barrier(2)
    checks = Barrier(2)
    download = scan_notion.download
    scan = scan_gitleaks.scan
    scan_notion.pages["a"].targets.append(ScanTarget(kind="page", id="b"))

    def parallel_download(page_id):
        """Wait for the other page download to start."""
        downloads.wait(timeout=5)
        return download(page_id)

    def parallel_check(text):
        """Wait for the other page check to start."""
        checks.wait(timeout=5)
        return scan(text)

    monkeypatch.setattr(scan_notion, "download", parallel_download)
    monkeypatch.setattr(scan_gitleaks, "scan", parallel_check)
    with ScanState.open(tmp_path / "scan.sqlite3") as state:
        summary = ScanRunner(scan_notion, scan_gitleaks, state).run(
            tmp_path / "report.html", workers=2
        )

    assert summary.exit_code == 2
    assert summary.checked == 2
    assert sorted(scan_notion.downloads) == ["a", "b"]
    assert sorted(scan_gitleaks.calls) == ["one", "two"]


def test_new_scan_uses_current_content_hash(tmp_path, scan_notion, scan_gitleaks):
    """Rescan only changed content and remove findings for pages outside the new run."""
    report_path = tmp_path / "report.html"
    with ScanState.open(tmp_path / "scan.sqlite3") as state:
        runner = ScanRunner(scan_notion, scan_gitleaks, state)
        assert runner.run(report_path).exit_code == 2
        assert scan_gitleaks.calls == ["one", "two"]

        scan_notion.pages["b"].text = "clean"
        second = runner.run(report_path)
        assert second.reused == 1
        assert second.findings == 1
        assert scan_gitleaks.calls == ["one", "two", "clean"]
        assert "second value" not in report_path.read_text()
        assert "synthetic" in report_path.read_text()

        scan_notion.batches[("search", "workspace", None)].targets.pop(0)
        third = runner.run(report_path)
        assert third.exit_code == 0
        assert third.reused == 1
        assert third.checked == 1
        assert "synthetic" not in report_path.read_text()
        assert scan_gitleaks.calls == ["one", "two", "clean"]


def test_scan_retries_download_and_scan_errors(tmp_path, scan_notion, scan_gitleaks, monkeypatch):
    """Continue after failures and retry each operation at its checkpoint."""
    database = tmp_path / "scan.sqlite3"
    report_path = tmp_path / "report.html"
    download = scan_notion.download
    with monkeypatch.context() as patch:
        patch.setattr(
            scan_notion,
            "download",
            Mock(side_effect=[NotionError("temporary Notion error"), download("b")]),
        )
        patch.setattr(scan_gitleaks, "scan", Mock(side_effect=ScanError("temporary scan error")))
        with ScanState.open(database) as state:
            partial = ScanRunner(scan_notion, scan_gitleaks, state).run(report_path)
    assert partial.exit_code == 1
    assert partial.failed == 2
    assert "temporary Notion error" in report_path.read_text()
    assert "temporary scan error" in report_path.read_text()

    with ScanState.open(database) as state:
        resumed = ScanRunner(scan_notion, scan_gitleaks, state).run(report_path)
    assert resumed.exit_code == 2
    assert scan_notion.downloads == ["b", "a"]
    assert scan_gitleaks.calls == ["one", "two"]


def test_discovery_resumes_saved_cursor(tmp_path, scan_notion, scan_gitleaks, monkeypatch):
    """Continue from the saved search cursor and deduplicate page references."""
    database = tmp_path / "scan.sqlite3"
    report_path = tmp_path / "report.html"
    batch = scan_notion.batches[("search", "workspace", None)]
    scan_notion.batches[("search", "workspace", "p2")] = batch
    first = ScanBatch(targets=batch.targets[:1], cursor=ScanCursor(token="p2"))
    with monkeypatch.context() as patch:
        patch.setattr(scan_notion, "discover", Mock(side_effect=[first, KeyboardInterrupt]))
        with ScanState.open(database) as state:
            assert ScanRunner(scan_notion, scan_gitleaks, state).run(report_path).exit_code == 130

    with ScanState.open(database) as state:
        assert ScanRunner(scan_notion, scan_gitleaks, state).run(report_path).exit_code == 2
    assert scan_notion.discoveries == [("search", "workspace", "p2")]
    assert scan_notion.downloads == ["a", "b"]


def test_notion_download_follows_nested_content_and_pagination():
    """Collect full text, table cells and child references without fetching files."""
    requests = []

    def handle(request):
        """Serve synthetic page content through Notion's API shapes."""
        requests.append(request.url.path)
        if request.url.path == "/pages/a":
            return httpx.Response(
                200,
                json={
                    "url": "https://www.notion.so/a",
                    "properties": {
                        "Title": {"type": "title", "title": [{"plain_text": "Scan page"}]},
                        "URL": {"type": "url", "url": "https://example.org/?fake_key=value"},
                    },
                },
            )
        if request.url.path == "/blocks/a/children" and "start_cursor" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "inner",
                            "type": "toggle",
                            "has_children": True,
                            "toggle": {"rich_text": [{"plain_text": "Toggle"}]},
                        },
                        {"id": "b", "type": "child_page", "child_page": {"title": "Child"}},
                    ],
                    "has_more": True,
                    "next_cursor": "p2",
                },
            )
        if request.url.path == "/blocks/inner/children":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "code",
                            "type": "code",
                            "code": {"rich_text": [{"plain_text": "part"}, {"plain_text": "ial"}]},
                        },
                        {
                            "id": "table",
                            "type": "table_row",
                            "table_row": {"cells": [[{"plain_text": "cell"}]]},
                        },
                        {
                            "id": "file",
                            "type": "file",
                            "file": {"file": {"url": "https://files.example.org/private"}},
                        },
                    ]
                },
            )
        assert request.url.params["start_cursor"] == "p2"
        return httpx.Response(
            200, json={"results": [{"id": "d", "type": "child_database", "child_database": {}}]}
        )

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handle)
    ) as http:
        page = NotionScanClient(http).download("a")

    assert page.title == "Scan page"
    assert page.text.splitlines() == [
        "Title: Scan page",
        "URL: https://example.org/?fake_key=value",
        "Toggle",
        "partial",
        "cell",
        "Child",
    ]
    assert [(target.kind, target.id) for target in page.targets] == [
        ("page", "b"),
        ("database", "d"),
    ]
    assert requests == [
        "/pages/a",
        "/blocks/a/children",
        "/blocks/inner/children",
        "/blocks/a/children",
    ]


def test_notion_data_source_restarts_capped_query_at_boundary():
    """Use the last creation timestamp to continue past a capped data source query."""
    boundary = "2026-01-01T02:00:00.000Z"
    requests = []

    def handle(request):
        """Return a capped window followed by its remaining rows."""
        if request.url.path == "/databases/db":
            return httpx.Response(200, json={"data_sources": [{"id": "s1"}, {"id": "s2"}]})
        assert request.url.path == "/data_sources/s1/query"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(
                200,
                json={
                    "results": [{"object": "page", "id": "a", "created_time": boundary}],
                    "request_status": {"type": "incomplete"},
                },
            )
        return httpx.Response(200, json={"results": [{"object": "page", "id": "b"}]})

    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handle)
    ) as http:
        notion = NotionScanClient(http)
        sources = notion.discover(ScanTarget(kind="database", id="db"), ScanCursor()).targets
        first = notion.discover(sources[0], ScanCursor())
        assert first.cursor is not None
        second = notion.discover(sources[0], first.cursor)

    assert [source.id for source in sources] == ["s1", "s2"]
    assert first.cursor.window_start == boundary
    assert requests[1]["filter"] == {
        "timestamp": "created_time",
        "created_time": {"on_or_after": boundary},
    }
    assert second.targets[0].id == "b"
    assert second.error is None
    assert second.cursor is None


def test_notion_workers_share_retry_after(monkeypatch):
    """Pause all API workers for Retry-After and wake them on cancellation."""
    paths = []
    waits = Queue()

    def handle(request):
        """Rate limit the first request and record any requests sent afterward."""
        paths.append(request.url.path)
        return httpx.Response(429, json={"message": "Rate limited"}, headers={"Retry-After": "45"})

    with (
        httpx.Client(base_url="https://example.org", transport=httpx.MockTransport(handle)) as http,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        notion = NotionScanClient(http)
        wait_for_cancel = notion._cancelled.wait

        def record_wait(delay):
            """Expose when a request joins the shared cooldown."""
            waits.put(delay)
            return wait_for_cancel(delay)

        monkeypatch.setattr(notion._cancelled, "wait", record_wait)
        try:
            search = pool.submit(
                notion.discover, ScanTarget(kind="search", id="root"), ScanCursor()
            )
            assert waits.get(timeout=5) > 30
            download = pool.submit(notion.download, "page")
            assert waits.get(timeout=5) > 30
        finally:
            notion.cancel()
        with pytest.raises(CancelledError):
            search.result(timeout=5)
        with pytest.raises(CancelledError):
            download.result(timeout=5)

    assert paths == ["/search"]
