import json
from contextlib import nullcontext
from datetime import date, timedelta
from io import StringIO

import httpx
import pytest
from rich.console import Console

import app.cli as cli_module
from app.cli import (
    CONFIG_PATH,
    build_parser,
    load_config,
    parse_task_overrides,
    print_task_list,
    print_task_result,
    resolve_view_name,
    run_command,
    task_badges,
)
from jira.mock import MockJiraClient
from jira.resources import Issue, JiraConfig
from notion.client import (
    NotionClient,
    NotionError,
    page_to_task,
    task_to_notion_properties,
    views_api_version,
)
from notion.mock import MockNotionClient
from notion.resources import (
    DatabaseConfig,
    NotionConfig,
    Task,
    TaskCreate,
    TaskLevel,
    TaskStatus,
    TaskTrackerConfig,
    ViewConfig,
)
from task_tracker.client import TaskTrackerClient, build_task
from task_tracker.resources import (
    TaskAddResult,
    TaskOverrides,
    parse_date_offset,
    parse_github_pull_request_url,
    parse_jira_issue_code,
)


def test_parse_github_pull_request_url() -> None:
    """Parse a valid GitHub pull request URL."""
    pull_request = parse_github_pull_request_url("https://github.com/example/repo/pull/17")

    assert pull_request is not None
    assert pull_request.owner == "example"
    assert pull_request.repo == "repo"
    assert pull_request.number == 17
    assert pull_request.task_name == "PR #17 example/repo"


def test_load_config_reads_toml_file(tmp_path) -> None:
    """Load application configuration from a TOML file."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[notion]
base_url = "https://api.notion.com/v1"
api_token = "secret"
api_version = "2022-06-28"

[jira]
base_url = "https://jira.example-team.org/"
api_token = "jira-secret"

[database]
id = "database-id"
name = "Task Tracker"

[views.today]
name = "Сегодня"
default = true

[views.sort]
name = "Разобрать"
""",
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.notion.base_url == "https://api.notion.com/v1"
    assert config.notion.api_token == "secret"
    assert config.notion.api_version == "2022-06-28"
    assert config.jira is not None
    assert config.jira.base_url == "https://jira.example-team.org/"
    assert config.jira.api_token == "jira-secret"
    assert config.database.id == "database-id"
    assert config.database.name == "Task Tracker"
    assert config.views["today"].name == "Сегодня"
    assert config.views["today"].default is True
    assert config.views["sort"].name == "Разобрать"


def test_load_config_requires_config_file(tmp_path) -> None:
    """Raise an error when the configuration file is missing."""
    config_path = tmp_path / "missing.toml"

    with pytest.raises(ValueError, match=f"Config is not set: {config_path}"):
        load_config(config_path)


def test_default_config_path() -> None:
    """Keep the default configuration path fixed."""
    assert CONFIG_PATH.as_posix() == "~/.config/notion-task-tracker/config.toml"


def test_add_command_accepts_unquoted_task_name() -> None:
    """Parse unquoted multi-word task names."""
    args = build_parser().parse_args(["add", "hello", "world"])

    assert args.command == "add"
    assert args.value == ["hello", "world"]


def test_add_command_accepts_force_flag() -> None:
    """Parse force flag for auto-detected task creation."""
    args = build_parser().parse_args(["add", "--force", "https://github.com/a/b/pull/1"])

    assert args.command == "add"
    assert args.force is True


def test_today_command_sets_until_today() -> None:
    """Parse the today command with today's due date."""
    args = build_parser().parse_args(["today", "hello", "world"])

    assert args.command == "today"
    assert args.value == ["hello", "world"]
    assert args.until == "today"


@pytest.mark.parametrize(
    ("command", "value", "flag"),
    [
        ("add", "Task", "-u"),
        ("today", "Task", "--until"),
        ("pr", "https://github.com/a/b/pull/1", "-u"),
        ("jira", "ML-2100", "--until"),
    ],
)
def test_task_commands_accept_negative_until(command: str, value: str, flag: str) -> None:
    """Parse a negative deadline offset through each task command."""
    args = build_parser().parse_args([command, value, flag, "-1"])

    assert parse_task_overrides(args).until == date.today() - timedelta(days=1)


def test_pr_command_accepts_force_flag() -> None:
    """Parse force flag for pull request task creation."""
    args = build_parser().parse_args(["pr", "--force", "https://github.com/a/b/pull/1"])

    assert args.command == "pr"
    assert args.force is True


def test_jira_command_accepts_url_or_code() -> None:
    """Parse a Jira command input value."""
    args = build_parser().parse_args(["jira", "ML-2100"])

    assert args.command == "jira"
    assert args.value == "ML-2100"


def test_list_command_accepts_view_key() -> None:
    """Parse a list command with a configured view key."""
    args = build_parser().parse_args(["list", "--view", "today"])

    assert args.command == "list"
    assert args.view == "today"
    assert args.all is False


def test_list_command_accepts_all_flag() -> None:
    """Parse a list command that ignores configured views."""
    args = build_parser().parse_args(["list", "--all"])

    assert args.command == "list"
    assert args.all is True


def test_list_command_accepts_id_flag() -> None:
    """Parse a list command that requests task IDs."""
    args = build_parser().parse_args(["list", "-i"])

    assert args.command == "list"
    assert args.id is True


@pytest.mark.parametrize(
    ("flag", "selection", "expected_count"),
    [("-j", ["--all"], 1), ("--json", ["--view", "missing"], 0)],
)
def test_list_command_outputs_json(
    flag: str,
    selection: list[str],
    expected_count: int,
    mock_notion_client: MockNotionClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Emit a parseable JSON array for populated and empty task lists."""
    task = mock_notion_client.create_task(
        TaskCreate(name='Проверить "JSON" [bold]', level=TaskLevel.HIGH, until=date(2026, 6, 12))
    )
    monkeypatch.setattr(cli_module, "load_config", build_config)
    monkeypatch.setattr(NotionClient, "from_config", lambda _: nullcontext(mock_notion_client))
    monkeypatch.setattr("sys.argv", ["cli", "list", flag, *selection])

    assert cli_module.main() == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert (
        json.loads(captured.out)
        == [
            {
                "id": task.id,
                "name": 'Проверить "JSON" [bold]',
                "level": "High",
                "status": "TODO",
                "until": "2026-06-12",
                "url": None,
            }
        ][:expected_count]
    )


def test_delete_command_accepts_task_ids() -> None:
    """Parse a delete command with task IDs."""
    args = build_parser().parse_args(["delete", "first-id", "second-id"])

    assert args.command == "delete"
    assert args.task_ids == ["first-id", "second-id"]


def test_resolve_view_name_uses_explicit_configured_view() -> None:
    """Resolve an explicit CLI view key from configuration."""
    config = build_config(
        views={
            "today": ViewConfig(name="Сегодня", default=True),
            "sort": ViewConfig(name="Разобрать"),
        }
    )

    assert resolve_view_name(config, "sort", False) == "Разобрать"


def test_resolve_view_name_uses_default_view() -> None:
    """Resolve the default configured view when no CLI view key is supplied."""
    config = build_config(views={"today": ViewConfig(name="Сегодня", default=True)})

    assert resolve_view_name(config, None, False) == "Сегодня"


def test_resolve_view_name_uses_unknown_view_key_as_display_name() -> None:
    """Use an unknown CLI view key as a direct Notion view name."""
    config = build_config(views={"today": ViewConfig(name="Сегодня", default=True)})

    assert resolve_view_name(config, "missing", False) == "missing"


def test_resolve_view_name_ignores_views_for_all_flag() -> None:
    """Return no view when all tasks are requested."""
    config = build_config(views={"today": ViewConfig(name="Сегодня", default=True)})

    assert resolve_view_name(config, "today", True) is None


def test_parse_self_hosted_github_pull_request_url() -> None:
    """Parse a self-hosted GitHub pull request URL."""
    pull_request = parse_github_pull_request_url(
        "https://github.example-team.org/ml/example-service/pull/17"
    )

    assert pull_request is not None
    assert pull_request.owner == "ml"
    assert pull_request.repo == "example-service"
    assert pull_request.number == 17
    assert pull_request.task_name == "PR #17 ml/example-service"


def test_parse_gitlab_merge_request_url() -> None:
    """Parse a GitLab merge request URL."""
    pull_request = parse_github_pull_request_url(
        "https://gitlab.example.com/ml/platform/example-service/-/merge_requests/17"
    )

    assert pull_request is not None
    assert pull_request.owner == "ml/platform"
    assert pull_request.repo == "example-service"
    assert pull_request.number == 17
    assert pull_request.task_name == "PR #17 ml/platform/example-service"


def test_parse_github_pull_request_url_rejects_non_pr_url() -> None:
    """Reject non pull request URLs."""
    assert parse_github_pull_request_url("https://github.com/example/repo/issues/17") is None
    assert parse_github_pull_request_url("plain task") is None


def test_parse_jira_issue_code_accepts_key() -> None:
    """Parse a Jira issue key from plain text."""
    assert parse_jira_issue_code("ML-2100") == "ML-2100"


def test_parse_jira_issue_code_accepts_browse_url() -> None:
    """Parse a Jira issue key from a browse URL."""
    assert parse_jira_issue_code("https://jira.example-team.org/browse/ML-2100") == "ML-2100"


def test_parse_jira_issue_code_rejects_invalid_value() -> None:
    """Reject an invalid Jira issue reference."""
    assert parse_jira_issue_code("https://jira.example-team.org/browse/ml") is None
    assert parse_jira_issue_code("plain task") is None


def test_parse_date_offset_accepts_iso_date() -> None:
    """Parse an ISO date value."""
    assert parse_date_offset("2026-06-11") == date(2026, 6, 11)


@pytest.mark.parametrize(("value", "offset"), [("-1", -1), ("0", 0), ("1", 1), ("5", 5), ("+5", 5)])
def test_parse_date_offset_accepts_relative_days(value: str, offset: int) -> None:
    """Parse a relative date offset."""
    today = date(2026, 6, 10)
    assert parse_date_offset(value, today=today) == today + timedelta(days=offset)


@pytest.mark.parametrize(
    ("value", "offset"),
    [
        ("monday", 5),
        ("mon", 5),
        ("пн", 5),
        ("понед", 5),
        ("вторник", 6),
        ("вт", 6),
        ("wednesday", 7),
        ("среду", 7),
        ("thurs", 1),
        ("чт", 1),
        ("friday", 2),
        ("  FRI  ", 2),
        ("fr", 2),
        ("ПЯТНИЦА", 2),
        ("пт", 2),
        ("sat", 3),
        ("сб", 3),
        ("sun", 4),
        ("воскресенье", 4),
        ("вс", 4),
    ],
)
def test_parse_date_offset_accepts_next_weekday(value: str, offset: int) -> None:
    """Find the next weekday from a fixed Wednesday."""
    today = date(2026, 6, 10)
    assert parse_date_offset(value, today=today) == today + timedelta(days=offset)


@pytest.mark.parametrize("value", ["t", "x"])
def test_parse_date_offset_rejects_invalid_weekday(value: str) -> None:
    """Reject single letters and strings that are not weekday prefixes."""
    with pytest.raises(ValueError):
        parse_date_offset(value)


def test_parse_date_offset_reports_out_of_range_offset() -> None:
    """Report unrepresentable day offsets as input errors."""
    with pytest.raises(ValueError, match="Day offset is out of range"):
        parse_date_offset("10000000000")


@pytest.mark.parametrize(
    ("value", "offset"),
    [
        ("today", 0),
        ("td", 0),
        ("tomorrow", 1),
        ("tommorow", 1),
        ("tm", 1),
        ("nextday", 1),
        ("nd", 1),
        ("yesterday", -1),
        ("ys", -1),
        ("nextweek", 7),
        ("nw", 7),
        ("nextmonth", 30),
        ("nm", 30),
    ],
)
def test_parse_date_offset_accepts_named_dates(value: str, offset: int) -> None:
    """Parse named dates and their abbreviations."""
    assert parse_date_offset(value) == date.today() + timedelta(days=offset)


def test_parse_date_offset_normalizes_named_dates() -> None:
    """Parse named dates regardless of surrounding whitespace and case."""
    assert parse_date_offset("  TD  ") == date.today()


def test_task_status_from_jira_status_maps_known_values() -> None:
    """Map Jira statuses to task tracker statuses."""
    assert TaskStatus.from_jira_status("Open") == TaskStatus.TODO
    assert TaskStatus.from_jira_status("Открыт") == TaskStatus.TODO
    assert TaskStatus.from_jira_status("Sign with private ECP") == TaskStatus.TODO
    assert TaskStatus.from_jira_status("In Progress") == TaskStatus.IN_PROGRESS
    assert TaskStatus.from_jira_status("В работе") == TaskStatus.IN_PROGRESS
    assert TaskStatus.from_jira_status("Code Review") == TaskStatus.IN_REVIEW
    assert TaskStatus.from_jira_status("Ревью") == TaskStatus.IN_REVIEW
    assert TaskStatus.from_jira_status("Ready for test") == TaskStatus.IN_TEST
    assert TaskStatus.from_jira_status("Готово к тесту") == TaskStatus.IN_TEST
    assert TaskStatus.from_jira_status("Closed") == TaskStatus.DONE
    assert TaskStatus.from_jira_status("Закрыт") == TaskStatus.DONE


def test_task_status_from_jira_status_raises_for_unknown_value() -> None:
    """Raise an error for an unsupported Jira status."""
    with pytest.raises(ValueError, match="Invalid Jira status"):
        TaskStatus.from_jira_status("Blocked")


def test_task_level_from_jira_priority_maps_known_values() -> None:
    """Map Jira priorities to task tracker levels."""
    assert TaskLevel.from_jira_priority("Minor") == TaskLevel.LOW
    assert TaskLevel.from_jira_priority("Минор") == TaskLevel.LOW
    assert TaskLevel.from_jira_priority("Тривиальная") == TaskLevel.LOW
    assert TaskLevel.from_jira_priority("Низкий") == TaskLevel.LOW
    assert TaskLevel.from_jira_priority("Major") == TaskLevel.MEDIUM
    assert TaskLevel.from_jira_priority("Основной") == TaskLevel.MEDIUM
    assert TaskLevel.from_jira_priority("Main") == TaskLevel.MEDIUM
    assert TaskLevel.from_jira_priority("Critical") == TaskLevel.HIGH
    assert TaskLevel.from_jira_priority("Блокер") == TaskLevel.HIGH
    assert TaskLevel.from_jira_priority("High") == TaskLevel.HIGH


def test_task_level_from_jira_priority_raises_for_unknown_value() -> None:
    """Raise an error for an unsupported Jira priority."""
    with pytest.raises(ValueError, match="Invalid Jira priority"):
        TaskLevel.from_jira_priority("Normal")


def test_task_level_from_value_accepts_prefixes() -> None:
    """Parse task level from CLI input prefixes."""
    assert TaskLevel.from_value("l") == TaskLevel.LOW
    assert TaskLevel.from_value("med") == TaskLevel.MEDIUM
    assert TaskLevel.from_value("high") == TaskLevel.HIGH


def test_task_level_from_value_raises_for_unknown_value() -> None:
    """Raise an error for an unsupported task level."""
    with pytest.raises(ValueError, match="Invalid level"):
        TaskLevel.from_value("urgent")
    with pytest.raises(ValueError, match="Invalid level"):
        TaskLevel.from_value(" ")


def test_task_status_from_value_accepts_test_shortcuts() -> None:
    """Parse IN_TEST task status shortcuts."""
    assert TaskStatus.from_value("it") == TaskStatus.IN_TEST
    assert TaskStatus.from_value("test") == TaskStatus.IN_TEST


def test_build_task_applies_defaults() -> None:
    """Build a regular task with default fields."""
    task = build_task("Ship feature")

    assert task == TaskCreate(
        name="Ship feature",
        level=None,
        status=TaskStatus.TODO,
        until=None,
        url=None,
    )


def test_build_task_applies_overrides() -> None:
    """Build a task with CLI overrides."""
    task = build_task(
        "Default",
        default_url="https://github.com/example/repo/pull/17",
        overrides=TaskOverrides(
            name="Review API",
            level="h",
            status="In Progress",
            until=date(2026, 6, 12),
            url="https://jira.example/TASK-1",
        ),
    )

    assert task.name == "Review API"
    assert task.level == TaskLevel.HIGH
    assert task.status == TaskStatus.IN_PROGRESS
    assert task.until == date(2026, 6, 12)
    assert task.url == "https://jira.example/TASK-1"


def test_task_to_notion_properties_omits_empty_level() -> None:
    """Convert task payload without an empty level property."""
    properties = task_to_notion_properties(TaskCreate(name="Ship feature"))

    assert "Level" not in properties


def test_page_to_task_accepts_empty_level() -> None:
    """Convert a Notion page with an empty level."""
    task = page_to_task(
        {
            "id": "task-id",
            "properties": {
                "Task name": {
                    "title": [
                        {
                            "plain_text": "Review PR",
                        },
                    ],
                },
                "Level": {"select": None},
                "Status": {"status": {"name": "TODO"}},
            },
        }
    )

    assert task.level is None


def test_add_auto_creates_regular_task(mock_notion_client: MockNotionClient) -> None:
    """Create a regular task for non pull request input."""
    client = TaskTrackerClient(mock_notion_client)

    result = client.add_auto("Write docs", TaskOverrides(level="low"))
    task = result.task

    assert result.created is True
    assert task.name == "Write docs"
    assert task.level == TaskLevel.LOW
    assert task.url is None
    assert mock_notion_client.tasks == [task]


def test_run_command_adds_task_due_today(
    mock_notion_client: MockNotionClient,
) -> None:
    """Run the today CLI command with today's due date."""
    args = build_parser().parse_args(["today", "Write", "docs"])
    client = TaskTrackerClient(mock_notion_client)

    result = run_command(client, args, build_config())

    assert result.created is True
    assert result.task.name == "Write docs"
    assert result.task.until == date.today()


def test_add_jira_issue_creates_task(
    mock_notion_client: MockNotionClient,
    mock_jira_client: MockJiraClient,
) -> None:
    """Create a Jira-based task from issue metadata."""
    client = TaskTrackerClient(mock_notion_client, mock_jira_client)

    result = client.add_jira_issue(
        "https://jira.example-team.org/browse/ML-2100",
        TaskOverrides(),
    )
    task = result.task

    assert result.created is True
    assert task.name == "Sync model registry"
    assert task.level == TaskLevel.MEDIUM
    assert task.status == TaskStatus.IN_REVIEW
    assert task.url == "https://jira.example-team.org/browse/ML-2100"


def test_add_jira_issue_defaults_missing_priority_to_medium(
    mock_notion_client: MockNotionClient,
    mock_jira_client: MockJiraClient,
) -> None:
    """Create a Jira-based task with medium priority when the field is missing."""
    mock_jira_client.get_issue("ML-2100").raw["fields"].pop("priority")
    client = TaskTrackerClient(mock_notion_client, mock_jira_client)

    result = client.add_jira_issue("ML-2100", TaskOverrides())

    assert result.task.level == TaskLevel.MEDIUM


def test_add_jira_issue_uses_issue_url_for_code_input(
    mock_notion_client: MockNotionClient,
    mock_jira_client: MockJiraClient,
) -> None:
    """Create a Jira-based task with issue URL when input is only a code."""
    client = TaskTrackerClient(mock_notion_client, mock_jira_client)

    result = client.add_jira_issue("ML-2100", TaskOverrides())

    assert result.task.url == "https://jira.example-team.org/browse/ML-2100"


def test_add_jira_issue_does_not_use_input_url(
    mock_notion_client: MockNotionClient,
) -> None:
    """Create a Jira-based task without falling back to input URL."""
    mock_jira_client = MockJiraClient(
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
            )
        ]
    )
    client = TaskTrackerClient(mock_notion_client, mock_jira_client)

    result = client.add_jira_issue(
        "https://jira.example-team.org/browse/ML-2100",
        TaskOverrides(),
    )

    assert result.task.url is None


def test_add_jira_issue_returns_existing_task(
    mock_jira_client: MockJiraClient,
) -> None:
    """Return an existing Jira-based task when URL already exists."""
    existing = Task(
        id="existing",
        name="Existing issue",
        status=TaskStatus.TODO,
        url="https://jira.example-team.org/browse/ML-2100",
    )
    notion_client = MockNotionClient(tasks=[existing])
    client = TaskTrackerClient(notion_client, mock_jira_client)

    result = client.add_jira_issue(
        "https://jira.example-team.org/browse/ML-2100",
        TaskOverrides(name="New name"),
    )

    assert result.created is False
    assert result.task == existing


def test_run_command_adds_jira_issue(
    mock_notion_client: MockNotionClient,
    mock_jira_client: MockJiraClient,
) -> None:
    """Run the Jira CLI command through the command dispatcher."""
    args = build_parser().parse_args(["jira", "ML-2100"])
    client = TaskTrackerClient(mock_notion_client, mock_jira_client)

    result = run_command(client, args, build_config())

    assert result.created is True
    assert result.task.name == "Sync model registry"
    assert result.task.status == TaskStatus.IN_REVIEW


@pytest.mark.parametrize("flag", ["-j", "--json"])
def test_jira_command_outputs_json(
    flag: str,
    mock_notion_client: MockNotionClient,
    mock_jira_client: MockJiraClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Emit a JSON result for new and existing Jira tasks."""
    url = "https://jira.example-team.org/browse/ML-2100"
    monkeypatch.setattr(cli_module, "load_config", build_config)
    monkeypatch.setattr(NotionClient, "from_config", lambda _: nullcontext(mock_notion_client))
    monkeypatch.setattr(
        cli_module.JiraClient, "from_config", lambda _: nullcontext(mock_jira_client)
    )
    monkeypatch.setattr("sys.argv", ["cli", "jira", url, flag])

    for created in (True, False):
        assert cli_module.main() == 0

        captured = capsys.readouterr()
        assert captured.err == ""
        (task,) = mock_notion_client.tasks
        assert json.loads(captured.out) == {
            "task": task.model_dump(mode="json"),
            "created": created,
        }


def test_add_auto_creates_pull_request_task(mock_notion_client: MockNotionClient) -> None:
    """Create a pull request task for a GitHub PR URL."""
    client = TaskTrackerClient(mock_notion_client)

    result = client.add_auto("https://github.com/example/repo/pull/17", TaskOverrides())
    task = result.task

    assert result.created is True
    assert task.name == "PR #17 example/repo"
    assert task.status == TaskStatus.TODO
    assert task.url == "https://github.com/example/repo/pull/17"


def test_add_pull_request_returns_existing_task() -> None:
    """Return an existing task when pull request URL already exists."""
    existing = Task(
        id="existing",
        name="Existing PR",
        level=TaskLevel.MEDIUM,
        status=TaskStatus.TODO,
        url="https://github.com/example/repo/pull/17",
    )
    notion_client = MockNotionClient(tasks=[existing])
    client = TaskTrackerClient(notion_client)
    pull_request = parse_github_pull_request_url(existing.url or "")

    assert pull_request is not None
    result = client.add_pull_request(pull_request, TaskOverrides(name="New name"))

    assert result.created is False
    assert result.task == existing
    assert notion_client.tasks == [existing]


def test_add_pull_request_force_creates_duplicate_task() -> None:
    """Create a pull request task even when the URL already exists."""
    existing = Task(
        id="existing",
        name="Existing PR",
        level=TaskLevel.MEDIUM,
        status=TaskStatus.TODO,
        url="https://github.com/example/repo/pull/17",
    )
    notion_client = MockNotionClient(tasks=[existing])
    client = TaskTrackerClient(notion_client)
    pull_request = parse_github_pull_request_url(existing.url or "")

    assert pull_request is not None
    result = client.add_pull_request(
        pull_request,
        TaskOverrides(name="New name"),
        force=True,
    )

    assert result.created is True
    assert result.task.name == "New name"
    assert result.task.url == existing.url
    assert notion_client.tasks == [existing, result.task]


def test_delete_task_removes_existing_task() -> None:
    """Delete an existing task by internal ID."""
    existing = Task(id="task-id", name="Write docs", status=TaskStatus.TODO)
    notion_client = MockNotionClient(tasks=[existing])
    client = TaskTrackerClient(notion_client)

    result = client.delete_task("task-id")

    assert result.task == existing
    assert notion_client.tasks == []


def test_delete_tasks_removes_multiple_existing_tasks() -> None:
    """Delete multiple existing tasks by internal IDs."""
    first = Task(id="first-id", name="Write docs", status=TaskStatus.TODO)
    second = Task(id="second-id", name="Ship feature", status=TaskStatus.TODO)
    notion_client = MockNotionClient(tasks=[first, second])
    client = TaskTrackerClient(notion_client)

    result = client.delete_tasks(["first-id", "second-id"])

    assert result.tasks == [first, second]
    assert notion_client.tasks == []


def test_delete_task_raises_error_for_missing_id() -> None:
    """Raise an error when deleting a missing task ID."""
    client = TaskTrackerClient(MockNotionClient())

    with pytest.raises(ValueError, match='Task "missing" was not found'):
        client.delete_task("missing")


@pytest.mark.parametrize(("id_flag", "status_flag"), [("-i", "-s"), ("--id", "--status")])
def test_set_status_updates_only_the_status(
    monkeypatch: pytest.MonkeyPatch, id_flag: str, status_flag: str
) -> None:
    """Send a status-only patch and print the task returned by Notion."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Verify the status patch and return the updated page."""
        assert request.method == "PATCH"
        assert request.url.path == "/v1/pages/task-id"
        assert json.loads(request.content) == {
            "properties": {"Status": {"status": {"name": "In progress"}}},
        }
        return httpx.Response(
            200, json=notion_page("task-id", "Write docs", TaskStatus.IN_PROGRESS)
        )

    output = StringIO()
    monkeypatch.setattr(cli_module, "console", Console(file=output, force_terminal=False))
    args = build_parser().parse_args(["set-status", id_flag, "task-id", status_flag, "ip"])
    with httpx.Client(
        base_url="https://api.notion.com/v1",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = TaskTrackerClient(NotionClient(http_client, "database-id", "2022-06-28"))
        result = run_command(client, args, build_config())

    assert isinstance(result, Task)
    assert result.level == TaskLevel.MEDIUM
    cli_module.print_command_result(result)
    assert "Task status updated" in output.getvalue()
    assert "In progress" in output.getvalue()


@pytest.mark.parametrize("flag", ["-j", "--json"])
def test_set_status_command_outputs_json(
    flag: str,
    mock_notion_client: MockNotionClient,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Emit the updated task as a single JSON object on stdout."""
    task = mock_notion_client.create_task(
        TaskCreate(name='Проверить "JSON" [bold]', until=date(2026, 6, 12))
    )
    monkeypatch.setattr(cli_module, "load_config", build_config)
    monkeypatch.setattr(NotionClient, "from_config", lambda _: nullcontext(mock_notion_client))
    monkeypatch.setattr("sys.argv", ["cli", "set-status", "-i", task.id, "-s", "d", flag])

    assert cli_module.main() == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {
        **task.model_dump(mode="json"),
        "status": "Done",
    }


def test_set_status_rejects_invalid_status_and_missing_task(
    mock_notion_client: MockNotionClient,
) -> None:
    """Report invalid status values and missing task IDs."""
    client = TaskTrackerClient(mock_notion_client)

    with pytest.raises(ValueError, match="Invalid status"):
        client.set_task_status("task-id", "unknown")

    with pytest.raises(ValueError, match='Task "task-id" was not found'):
        client.set_task_status("task-id", "Done")


def test_task_badges_omit_missing_until() -> None:
    """Build badges without an empty until placeholder."""
    task = Task(id="task-id", name="Write docs", status=TaskStatus.TODO)

    badges = task_badges(task)

    assert "No until" not in badges.plain
    assert badges.plain == " TODO "


def test_task_badges_add_space_between_badges() -> None:
    """Build badges with one spacer between styled badge spans."""
    task = Task(
        id="task-id",
        name="Write docs",
        level=TaskLevel.HIGH,
        status=TaskStatus.IN_PROGRESS,
        until=date(2026, 6, 12),
    )

    badges = task_badges(task)

    assert badges.plain == " High   In progress   2026-06-12 "
    assert badges.spans[0].end + 1 == badges.spans[1].start
    assert badges.spans[1].end + 1 == badges.spans[2].start


def test_print_task_list_shows_ids_when_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    """Print task IDs under names when requested."""
    output = StringIO()
    monkeypatch.setattr(
        cli_module,
        "console",
        Console(file=output, force_terminal=False, width=120),
    )
    task = Task(id="task-id", name="Write docs", status=TaskStatus.TODO)

    print_task_list([task], show_ids=True)

    rendered = output.getvalue()
    assert "ID" not in rendered
    assert "task-id" in rendered
    assert "Write docs" in rendered


def test_print_task_result_suggests_force_for_existing_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Print force flag hint for an existing task."""
    output = StringIO()
    monkeypatch.setattr(
        cli_module,
        "console",
        Console(file=output, force_terminal=False, width=120),
    )
    task = Task(id="task-id", name="Write docs", status=TaskStatus.TODO)

    print_task_result(TaskAddResult(task=task, created=False))

    rendered = output.getvalue()
    assert "Task already exists" in rendered
    assert "Use --force to create it anyway" in rendered


def test_page_to_task_accepts_notion_in_progress_status() -> None:
    """Convert a Notion page with an in-progress status."""
    task = page_to_task(
        {
            "id": "task-id",
            "properties": {
                "Task name": {
                    "title": [
                        {
                            "plain_text": "Review PR",
                        },
                    ],
                },
                "Level": {"select": {"name": "Medium"}},
                "Status": {"status": {"name": "In progress"}},
            },
        }
    )

    assert task.status == TaskStatus.IN_PROGRESS


def test_notion_client_lists_tasks_by_view() -> None:
    """Query a Notion view by display name and return its task pages."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Return mocked Notion API responses."""
        requests.append(request)
        if request.method == "GET" and request.url.path == "/v1/views":
            return httpx.Response(
                200,
                json={"results": [{"object": "view", "id": "view-id"}], "has_more": False},
            )
        if request.method == "GET" and request.url.path == "/v1/views/view-id":
            return httpx.Response(200, json={"id": "view-id", "name": "Сегодня"})
        if request.method == "POST" and request.url.path == "/v1/views/view-id/queries":
            return httpx.Response(
                200,
                json={
                    "id": "query-id",
                    "results": [{"object": "page", "id": "task-id"}],
                    "has_more": False,
                    "next_cursor": None,
                },
            )
        if request.method == "GET" and request.url.path == "/v1/pages/task-id":
            return httpx.Response(200, json=notion_page("task-id", "Write tests"))
        if request.method == "DELETE" and request.url.path == "/v1/views/view-id/queries/query-id":
            return httpx.Response(200, json={"id": "query-id", "deleted": True})
        return httpx.Response(404, json={"message": "not found"})

    http_client = httpx.Client(
        base_url="https://api.notion.com/v1",
        transport=httpx.MockTransport(handler),
    )
    client = NotionClient(http_client, "database-id", "2022-06-28")

    tasks = client.list_tasks_by_view("Сегодня")

    assert [task.name for task in tasks] == ["Write tests"]
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", "/v1/views"),
        ("GET", "/v1/views/view-id"),
        ("POST", "/v1/views/view-id/queries"),
        ("GET", "/v1/pages/task-id"),
        ("DELETE", "/v1/views/view-id/queries/query-id"),
    ]
    assert [request.headers["Notion-Version"] for request in requests] == [
        "2025-09-03",
        "2025-09-03",
        "2025-09-03",
        "2022-06-28",
        "2025-09-03",
    ]


def test_notion_client_raises_error_for_missing_view() -> None:
    """Raise an error when a Notion view display name is missing."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Return mocked Notion API responses."""
        if request.method == "GET" and request.url.path == "/v1/views":
            return httpx.Response(
                200,
                json={"results": [{"object": "view", "id": "view-id"}], "has_more": False},
            )
        if request.method == "GET" and request.url.path == "/v1/views/view-id":
            return httpx.Response(200, json={"id": "view-id", "name": "Сегодня"})
        return httpx.Response(404, json={"message": "not found"})

    http_client = httpx.Client(
        base_url="https://api.notion.com/v1",
        transport=httpx.MockTransport(handler),
    )
    client = NotionClient(http_client, "database-id", "2022-06-28")

    with pytest.raises(NotionError, match='View "missing" was not found'):
        client.list_tasks_by_view("missing")


def test_notion_client_deletes_task_by_id() -> None:
    """Archive a Notion page by internal task ID for older API versions."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Return mocked Notion API responses."""
        requests.append(request)
        if request.method == "PATCH" and request.url.path == "/v1/pages/task-id":
            payload = json.loads(request.content)
            assert payload == {"archived": True}
            return httpx.Response(200, json=notion_page("task-id", "Write docs"))
        return httpx.Response(404, json={"message": "not found"})

    http_client = httpx.Client(
        base_url="https://api.notion.com/v1",
        transport=httpx.MockTransport(handler),
    )
    client = NotionClient(http_client, "database-id", "2022-06-28")

    task = client.delete_task("task-id")

    assert task is not None
    assert task.id == "task-id"
    assert task.name == "Write docs"
    assert [(request.method, request.url.path) for request in requests] == [
        ("PATCH", "/v1/pages/task-id"),
    ]


def test_notion_client_deletes_task_by_id_for_new_api() -> None:
    """Move a Notion page to trash by internal task ID for newer API versions."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Return mocked Notion API responses."""
        requests.append(request)
        if request.method == "PATCH" and request.url.path == "/v1/pages/task-id":
            payload = json.loads(request.content)
            assert payload == {"in_trash": True}
            return httpx.Response(200, json=notion_page("task-id", "Write docs"))
        return httpx.Response(404, json={"message": "not found"})

    http_client = httpx.Client(
        base_url="https://api.notion.com/v1",
        transport=httpx.MockTransport(handler),
    )
    client = NotionClient(http_client, "database-id", "2026-03-11")

    task = client.delete_task("task-id")

    assert task is not None
    assert task.id == "task-id"
    assert task.name == "Write docs"
    assert [(request.method, request.url.path) for request in requests] == [
        ("PATCH", "/v1/pages/task-id"),
    ]


def test_notion_client_returns_none_when_deleted_task_is_missing() -> None:
    """Return no task when a deleted task ID is missing."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Return mocked Notion API responses."""
        return httpx.Response(404, json={"message": "not found"})

    http_client = httpx.Client(
        base_url="https://api.notion.com/v1",
        transport=httpx.MockTransport(handler),
    )
    client = NotionClient(http_client, "database-id", "2022-06-28")

    assert client.delete_task("missing") is None


def test_notion_client_returns_none_when_deleted_task_is_archived() -> None:
    """Return no task when a deleted task is already archived."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Return mocked Notion API responses."""
        return httpx.Response(
            400,
            json={"message": "Can't edit block that is archived. You must unarchive it."},
        )

    http_client = httpx.Client(
        base_url="https://api.notion.com/v1",
        transport=httpx.MockTransport(handler),
    )
    client = NotionClient(http_client, "database-id", "2026-03-11")

    assert client.delete_task("archived") is None


def test_notion_client_creates_task_in_data_source_for_new_api() -> None:
    """Create a task under the first database data source for new Notion APIs."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Return mocked Notion API responses."""
        requests.append(request)
        if request.method == "GET" and request.url.path == "/v1/databases/database-id":
            return httpx.Response(
                200,
                json={"id": "database-id", "data_sources": [{"id": "data-source-id"}]},
            )
        if request.method == "POST" and request.url.path == "/v1/pages":
            payload = json.loads(request.content)
            assert payload["parent"] == {"data_source_id": "data-source-id"}
            return httpx.Response(200, json=notion_page("task-id", "Write tests"))
        return httpx.Response(404, json={"message": "not found"})

    http_client = httpx.Client(
        base_url="https://api.notion.com/v1",
        transport=httpx.MockTransport(handler),
    )
    client = NotionClient(http_client, "database-id", "2026-03-11")

    task = client.create_task(TaskCreate(name="Write tests"))

    assert task.name == "Write tests"
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", "/v1/databases/database-id"),
        ("POST", "/v1/pages"),
    ]


def test_views_api_version_keeps_newer_configured_version() -> None:
    """Keep a configured Notion API version when it already supports views."""
    assert views_api_version("2026-03-11") == "2026-03-11"


def build_config(views: dict[str, ViewConfig] | None = None) -> TaskTrackerConfig:
    """Build a test task tracker configuration."""
    return TaskTrackerConfig(
        notion=NotionConfig(
            base_url="https://api.notion.com/v1",
            api_token="secret",
            api_version="2025-09-03",
        ),
        jira=JiraConfig(
            base_url="https://jira.example.com/rest/api/2",
            api_token="secret",
        ),
        database=DatabaseConfig(id="database-id", name="Task Tracker"),
        views=views or {},
    )


def notion_page(page_id: str, name: str, status: TaskStatus = TaskStatus.TODO) -> dict[str, object]:
    """Build a minimal Notion page object for tests."""
    return {
        "id": page_id,
        "properties": {
            "Task name": {"title": [{"plain_text": name}]},
            "Level": {"select": {"name": "Medium"}},
            "Status": {"status": {"name": status.value}},
        },
    }
