from __future__ import annotations

import logging
from pathlib import Path

import pytest

from config import Settings


def test_settings_parse_comma_separated_paths_and_notification_urls(tmp_path: Path) -> None:
    library_a = tmp_path / "Movies"
    library_b = tmp_path / "Shows"
    library_a.mkdir()
    library_b.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    settings = Settings.model_validate(
        {
            "libraries": f"{library_a}, {library_b}",
            "output_dir": str(output_dir),
            "notification_urls": "json://one, mailto://two",
        }
    )

    assert settings.libraries == [library_a, library_b]
    assert settings.notification_urls == ["json://one", "mailto://two"]


def test_settings_reject_missing_or_relative_paths(tmp_path: Path) -> None:
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    library = tmp_path / "library"
    library.mkdir()

    with pytest.raises(ValueError, match="absolute and exist"):
        Settings.model_validate({"libraries": str(tmp_path / "missing"), "output_dir": str(output_dir)})
    with pytest.raises(ValueError, match="absolute and exist"):
        Settings.model_validate({"libraries": str(library), "output_dir": "relative-output"})


def test_settings_log_summary_hides_notification_url_values(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    library = tmp_path / "Movies"
    library.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    settings = Settings.model_validate(
        {
            "libraries": str(library),
            "output_dir": str(output_dir),
            "scan_interval_seconds": 123,
            "copy_bwlimit_kbps": 4567,
            "notification_urls": (
                "json://user:secret-token@example.com/path, "
                "mailto://user:another-secret@example.com?to=dest@example.com"
            ),
            "http_host": "127.0.0.1",
            "http_port": 9999,
        }
    )
    logger = logging.getLogger("tests.config")

    with caplog.at_level(logging.INFO, logger="tests.config"):
        settings.log_summary(logger)

    assert f"Libraries: {library}" in caplog.text
    assert f"Output directory: {output_dir}" in caplog.text
    assert "Scan interval: 123 seconds" in caplog.text
    assert "Copy bandwidth limit: 4567 KiB/s" in caplog.text
    assert "Notification URLs: 2 configured (values redacted)" in caplog.text
    assert "HTTP stats host: 127.0.0.1" in caplog.text
    assert "HTTP stats port: 9999" in caplog.text
    assert "secret-token" not in caplog.text
    assert "another-secret" not in caplog.text
    assert "example.com" not in caplog.text


def test_settings_log_summary_reports_when_notifications_are_disabled(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    library = tmp_path / "Movies"
    library.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    settings = Settings.model_validate(
        {
            "libraries": str(library),
            "output_dir": str(output_dir),
            "notification_urls": "",
        }
    )
    logger = logging.getLogger("tests.config")

    with caplog.at_level(logging.INFO, logger="tests.config"):
        settings.log_summary(logger)

    assert "Notification URLs: none" in caplog.text
