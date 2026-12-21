import shutil
from io import BytesIO
from unittest.mock import Mock
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from app import cli
from secret_scan.client import GitleaksClient
from secret_scan.mock import MockGitleaksClient
from secret_scan.resources import Finding


@pytest.mark.skipif(shutil.which("gitleaks") is None, reason="requires Gitleaks")
def test_cli_scans_nested_notion_export(tmp_path, monkeypatch, capsys):
    """Scan a nested Notion export by its relative path using the real Gitleaks."""
    token = "ghp_" + "aB6jm78xmZQWrOT1JuIC4uBNMiiUZvTDE8es"
    nested = BytesIO()
    with ZipFile(nested, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("Team/RedPanda in Kolesa Group.md", f"# RedPanda\nexample = {token}\n")
    source = tmp_path / "Notion export.zip"
    with ZipFile(source, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("ExportBlock-1.zip", nested.getvalue())
        archive.writestr("Team/Another page.md", f"example = {token}\n")

    load_config = Mock(side_effect=AssertionError("scan must work offline"))
    browser = Mock(return_value=True)
    monkeypatch.setattr(cli, "load_config", load_config)
    monkeypatch.setattr("app.scan.webbrowser.open", browser)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["nt", "scan", source.name])

    assert cli.main() == 2
    load_config.assert_not_called()
    report = tmp_path / "gitleaks.html"
    browser.assert_called_once_with(report.as_uri())
    html = report.read_text()
    assert "ExportBlock-1.zip!Team/RedPanda in Kolesa Group.md" in html
    assert "Team/Another page.md" in html
    assert "github-pat</td><td>2</td>" in html
    assert html.count(token) == 2
    assert {p.name for p in tmp_path.iterdir()} == {source.name, report.name}
    assert token not in capsys.readouterr().out


@pytest.mark.parametrize("name", ["missing.zip", "broken.zip"])
def test_cli_rejects_invalid_input(tmp_path, monkeypatch, capsys, name):
    """Reject missing files and malformed ZIPs without writing a report."""
    source = tmp_path / name
    if name == "broken.zip":
        source.write_bytes(b"PK\x03\x04invalid")
    monkeypatch.setattr("sys.argv", ["nt", "scan", str(source)])

    assert cli.main() == 1
    assert source.name in capsys.readouterr().err
    assert not (tmp_path / "gitleaks.html").exists()


def test_cli_preserves_input_named_like_report(tmp_path, monkeypatch, capsys):
    """Reject a scan when the report path points to the input file."""
    source = tmp_path / "gitleaks.html"
    source.write_text("Input document")
    monkeypatch.setattr("sys.argv", ["nt", "scan", str(source)])

    assert cli.main() == 1
    assert "would overwrite the input file" in capsys.readouterr().err
    assert source.read_text() == "Input document"


@pytest.mark.parametrize("existing_report", [False, True])
def test_cli_skips_report_on_clean_scan(tmp_path, monkeypatch, capsys, existing_report):
    """Print a clean result without creating, replacing or opening a report."""
    source = tmp_path / "page.md"
    source.write_text("Demo")
    report = tmp_path / "gitleaks.html"
    if existing_report:
        report.write_text("Previous report")
    scanner = MockGitleaksClient([])
    browser = Mock()
    monkeypatch.setattr(GitleaksClient, "from_path", Mock(return_value=scanner))
    monkeypatch.setattr("app.scan.webbrowser.open", browser)
    monkeypatch.setattr("sys.argv", ["nt", "scan", str(source)])

    assert cli.main() == 0
    assert scanner.calls == [source.resolve()]
    assert capsys.readouterr().out.strip() == "No secrets found."
    browser.assert_not_called()
    if existing_report:
        assert report.read_text() == "Previous report"
    else:
        assert not report.exists()


def test_cli_scans_plain_file_and_replaces_report(tmp_path, monkeypatch, capsys):
    """Replace the previous report with escaped findings even if the browser fails."""
    source = tmp_path / "page.md"
    source.write_text("Demo")
    report = tmp_path / "gitleaks.html"
    report.write_text("Previous report")
    scanner = MockGitleaksClient(
        [
            Finding(
                File=str(source.resolve()),
                RuleID="synthetic",
                Secret="<script>&demo",
                StartLine=2,
                EndLine=4,
            )
        ]
    )
    browser = Mock(return_value=False)
    monkeypatch.setattr(GitleaksClient, "from_path", Mock(return_value=scanner))
    monkeypatch.setattr("app.scan.webbrowser.open", browser)
    monkeypatch.setattr("sys.argv", ["nt", "scan", str(source)])

    assert cli.main() == 2
    browser.assert_called_once_with(report.as_uri())
    html = report.read_text()
    assert "Previous report" not in html
    assert "&lt;script&gt;&amp;demo" in html
    assert "<td>2–4</td>" in html
    assert scanner.calls == [source.resolve()]
    assert "Could not open the report in your browser" in capsys.readouterr().out
