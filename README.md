# notion-task-tracker

Notion-based task tracker automatization

# Notion task fields

This is how I manage my current task tracker:

- `Task name`: str - task name. Required.
- `Level`: str - task level (Low, Medium, High). Default: `None`.
- `Status`: str - task status (TODO, In progress, In review, In test, Done, Won't do). Default: `TODO`.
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
- `-j`, `--json` output a JSON array of tasks, including their IDs.

## Delete tasks

Delete one or more tasks by their internal Notion page IDs:

```bash
uv run cli delete <task_id> [<task_id> ...]
```

If the task ID does not exist, the command prints an error:

```text
Task "<task_id>" was not found.
```

## Set task status

Use `uv run cli list --id` to find the internal Notion page ID.

```bash
uv run cli set-status --id <task_id> --status "In progress"
uv run cli set-status -i <task_id> -s d
```

Status names are case-insensitive. Shorthand such as `ip` for `In progress`
and `d` for `Done` works too.

Use `-j` or `--json` to write the updated task as a single JSON object to stdout.

```bash
uv run cli set-status -i <task_id> -s d -j | jq -r '.status'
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
If no secrets are found, the CLI prints `No secrets found.` and leaves any previous report untouched.
If secrets are found, the CLI writes `gitleaks.html` beside the source, replacing any previous
report, and opens it in your default browser.
The report lists file paths, line numbers, matched rules and full secret values.

Exit codes are `0` for a clean scan, `2` for a completed scan with findings,
`1` for a scan error, and `130` for an interrupted scan.

# Global CLI params for creating tasks

For each command you can specify the following global CLI params and it will override auto-detection:

- `-n`, `--name`: specify task name and paste it as is
- `-l`, `--level`: specify task level (Low, Medium, High). Accepts shorthand (`l`, `m`, `h`).
- `-s`, `--status`: specify task status (TODO, In progress, In review, In test, Done, Won't do)
- Use `-u` or `--until` to set a task deadline with any of these formats.
  - An ISO date such as `2026-12-11`.
  - A day offset such as `-1` for yesterday, `0` for today, `1` for tomorrow, or `+5` for five days from today.
  - A weekday in English or Russian, with full names and abbreviations such as `friday`, `fri`, `fr`, `пятница`, `пт`, or `понед`. The deadline is the next occurrence of that weekday. If the weekday is today, the deadline is seven days away.
  - A named offset such as `nextday` or `nd` for one day, `nextweek` or `nw` for seven days, and `nextmonth` or `nm` for 30 days.
- `-u`, `--url`: specify task URL
