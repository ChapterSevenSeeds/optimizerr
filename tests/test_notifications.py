from __future__ import annotations

import logging

import pytest

import notifications
from config import settings


class FakeNotifier:
    def __init__(self, *, result: bool = True, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def notify(self, *, title: str, body: str) -> bool:
        self.calls.append((title, body))
        if self.error is not None:
            raise self.error
        return self.result


def test_send_notification_skips_when_no_urls_are_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeNotifier()
    monkeypatch.setattr(settings, "notification_urls", [])
    monkeypatch.setattr(notifications, "notifier", fake)

    notifications.send_notification("Title", "Body")

    assert fake.calls == []


def test_send_notification_sends_when_urls_are_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeNotifier()
    monkeypatch.setattr(settings, "notification_urls", ["json://example"])
    monkeypatch.setattr(notifications, "notifier", fake)

    notifications.send_notification("Title", "Body")

    assert fake.calls == [("Title", "Body")]


def test_send_notification_logs_warning_when_notifier_returns_false(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(settings, "notification_urls", ["json://example"])
    monkeypatch.setattr(notifications, "notifier", FakeNotifier(result=False))

    with caplog.at_level(logging.WARNING, logger="notifications"):
        notifications.send_notification("Title", "Body")

    assert "Failed to send notification: Title" in caplog.text


def test_send_notification_logs_error_when_notifier_raises(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(settings, "notification_urls", ["json://example"])
    monkeypatch.setattr(notifications, "notifier", FakeNotifier(error=RuntimeError("transport down")))

    with caplog.at_level(logging.ERROR, logger="notifications"):
        notifications.send_notification("Title", "Body")

    assert "Failed to send notification: transport down" in caplog.text
