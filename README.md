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

## Scan Notion pages for secrets

Run from the repository root with `gitleaks` on your `PATH`.

```bash
uv run cli scan
```

The command uses the `[notion]` connection to discover shared pages and database rows.
It checks page properties and nested block text, including code and links.
Notion search can take time to index newly shared pages. The scan skips comments and file contents.

The HTML report is written to `artifacts/scan/report.html` and includes full secret values
and links to the Notion pages. The git-ignored `artifacts/` directory also holds downloaded
text and checkpoints. Rerun the same command to resume after an interruption or retry failed work.
A new scan reads current page text and reuses previous findings when its hash matches.
Downloads and Gitleaks checks run concurrently with four workers by default.
Use `uv run cli scan --workers 8` to set a different limit or `--workers 1` to run sequentially.

Exit codes are `0` for a clean scan, `2` for a completed scan with findings,
`1` for an incomplete scan or error, and `130` for an interrupted scan.

# Global CLI params for creating tasks

For each command you can specify the following global CLI params and it will override auto-detection:

- `-n`, `--name`: specify task name and paste it as is
- `-l`, `--level`: specify task level (Low, Medium, High). Accepts shorthand (`l`, `m`, `h`).
- `-s`, `--status`: specify task status (TODO, Planning, In Progress, In review, Done)
- `-u`, `--until`: specify task deadline (format: `YYYY-MM-DD`). Accepts integer values like -1, 0, 1 that represent days offset from today (0 is current day, -1 is yesterday, 1 is tomorrow and so on).
- `-u`, `--url`: specify task URL
