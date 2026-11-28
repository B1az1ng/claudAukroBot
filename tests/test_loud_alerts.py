"""Only flips worth LOUD_ALERT_MIN_PROFIT (4 000 CZK) ring (2026-11-24).

A 17 900 CZK iPhone 17 Pro alert was sent at 21:40 and read 23 hours later,
lost among quieter alerts.  Everything else is sent "without sound"."""

from __future__ import annotations

from typing import Any

import pytest

import config
import notifier_bot


class _Bot:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def send_message(self, chat_id: Any, text: str, **kwargs: Any) -> Any:
        self.calls.append({"text": text, **kwargs})

        class _Message:
            message_id = len(self.calls)

        return _Message()


@pytest.mark.parametrize(
    ("profit", "rings"),
    [(4_000, True), (6_500, True), (3_999, False), (1_500, False), (None, False)],
)
def test_threshold(monkeypatch: pytest.MonkeyPatch, profit: int | None, rings: bool) -> None:
    monkeypatch.setattr(config, "LOUD_ALERT_MIN_PROFIT", 4_000, raising=False)
    assert notifier_bot._rings(profit) is rings


def test_messages_are_silent_unless_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notifier_bot, "SEND_MIN_INTERVAL", 0)
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)
    bot = _Bot()
    notifier_bot._send_html(bot, "summary")  # type: ignore[arg-type]
    notifier_bot._send_html(bot, "🔥 deal", silent=False)  # type: ignore[arg-type]
    assert bot.calls[0].get("disable_notification") is True
    assert "disable_notification" not in bot.calls[1]
