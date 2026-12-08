import pytest

from jira.mock import MockJiraClient
from jira.resources import Issue
from notion.mock import MockNotionClient, MockNotionScanClient
from notion.resources import ScanBatch, ScanPage, ScanTarget
from secret_scan.mock import MockGitleaksClient
from secret_scan.resources import Finding


@pytest.fixture
def mock_notion_client() -> MockNotionClient:
    """Create an empty mock Notion client."""
    return MockNotionClient()


@pytest.fixture
def mock_jira_client() -> MockJiraClient:
    """Create a mock Jira client with one issue."""
    return MockJiraClient(
        [
            Issue(
                raw={
                    "key": "ML-2100",
                    "fields": {
                        "summary": "Sync model registry",
                        "status": {"name": "Code Review"},
                        "priority": {"name": "Major"},
                    },
                },
                url="https://jira.example-team.org/browse/ML-2100",
            )
        ]
    )


@pytest.fixture
def scan_notion() -> MockNotionScanClient:
    """Create a workspace with two discoverable pages."""
    pages = {
        "a": ScanPage(title="A <test>", url="https://www.notion.so/a", text="one"),
        "b": ScanPage(title="B", url="javascript:alert(1)", text="two"),
    }
    batch = ScanBatch(targets=[ScanTarget(kind="page", id=page_id) for page_id in pages])
    return MockNotionScanClient(pages, {("search", "workspace", None): batch})


@pytest.fixture
def scan_gitleaks() -> MockGitleaksClient:
    """Return a scanner with a synthetic finding for each sample page."""
    return MockGitleaksClient(
        {
            "one": [Finding(RuleID="test", Secret="<script>&synthetic", StartLine=1, EndLine=1)],
            "two": [Finding(RuleID="test", Secret="second value", StartLine=2, EndLine=4)],
        }
    )
