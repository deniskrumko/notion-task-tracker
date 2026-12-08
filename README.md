# notion-task-tracker

Notion-based task tracker automatization

# Notion task fields

This is how I manage my current task tracker:

- `Task name`: str - task name. Required.
- `Level`: str - task level (Low, Medium, High). Default: `None`.
- `Status`: str - task status (TODO, Planning, In Progress, In review, Done). Default: `TODO`.
- `Until`: date - task deadline. Default: `None`.
- `URL`: str - task URL (Github, Jira). Default: `None`.

# Configuration

Create `~/.config/notion-task-tracker/config.toml`:

```toml
[notion]
base_url = "https://api.notion.com/v1"
api_token = "<notion-api-token>"
api_version = "2022-06-28"

[database]
id = "<notion-database-id>"
name = "Task Tracker"
```

# Git hooks

Enable the repository hooks once after cloning.

```bash
make hooks
```

The pre-push hook runs `gitleaks git -v` followed by `make check`.
A failed command blocks the push.

# CLI Usage

## List tasks

List all tasks in the task tracker:

```bash
uv run cli list
```

Params:
- `--view <view>`: view to use (specified in config)

## Delete tasks

Delete one or more tasks by their internal Notion page IDs:

```bash
uv run cli delete <task_id> [<task_id> ...]
```

If the task ID does not exist, the command prints an error:

```text
Task "<task_id>" was not found.
```

## Auto-adding tasks

Add task to task tracker with auto-detection algorithm:

```bash
uv run cli add <any>
```

Algorithm:
- If <any> is a link to github pull request - create pull request task
- Otherwise - create regular task and use <any> as a task name

## Pull Request

Add pull request to task tracker in "TODO" state if it doesn't exist with PR link in URL field:

```bash
uv run cli pr https://github.com/example/pull/17
```

## Scan a Notion export for secrets

With `gitleaks` on your `PATH`, run the installed CLI from the directory containing the export.

```bash
nt scan "Notion export.zip"
```

Use `cli` if you have no `nt` alias. You can also pass a plain file or an absolute path.
Gitleaks reads the export directly and scans archives up to eight levels deep.
Each run writes `gitleaks.html` beside the source and opens it in your default browser.
The report lists file paths, line numbers, matched rules and full secret values.
A new scan in the same directory replaces the previous report.

Exit codes are `0` for a clean scan, `2` for a completed scan with findings,
`1` for a scan error, and `130` for an interrupted scan.

# Global CLI params for creating tasks

For each command you can specify the following global CLI params and it will override auto-detection:

- `-n`, `--name`: specify task name and paste it as is
- `-l`, `--level`: specify task level (Low, Medium, High). Accepts shorthand (`l`, `m`, `h`).
- `-s`, `--status`: specify task status (TODO, Planning, In Progress, In review, Done)
- `-u`, `--until`: specify task deadline (format: `YYYY-MM-DD`). Accepts integer values like -1, 0, 1 that represent days offset from today (0 is current day, -1 is yesterday, 1 is tomorrow and so on).
- `-u`, `--url`: specify task URL
