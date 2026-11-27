from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


PLUGIN_MAIN = Path(__file__).resolve().parents[1] / "main.py"
SPEC = importlib.util.spec_from_file_location(
    "omnibot_plugin_inbound_gate_test",
    PLUGIN_MAIN,
)
assert SPEC is not None and SPEC.loader is not None
OMNIBOT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OMNIBOT)


class FakeLogger:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def _record(self, level: str, message: str, *args) -> None:
        self.messages.append((level, message % args if args else message))

    def debug(self, message: str, *args) -> None:
        self._record("debug", message, *args)

    def info(self, message: str, *args) -> None:
        self._record("info", message, *args)

    def warning(self, message: str, *args) -> None:
        self._record("warning", message, *args)

    def error(self, message: str, *args) -> None:
        self._record("error", message, *args)


class FakeEvent:
    def __init__(self, raw_text: str = "", user_id: str = "10001") -> None:
        self.raw_text = raw_text
        self.user_id = user_id
        self.message_str = raw_text
        self.stopped = False
        self.message_obj = SimpleNamespace(
            group_id="123456",
            message_id="msg-1",
            raw_message=None,
        )
        self.session = SimpleNamespace(
            session_id="123456",
            message_type=OMNIBOT.MessageType.GROUP_MESSAGE,
        )

    def get_message_type(self):
        return OMNIBOT.MessageType.GROUP_MESSAGE

    def get_platform_name(self) -> str:
        return "aiocqhttp"

    def get_sender_id(self) -> str:
        return self.user_id

    def get_sender_name(self) -> str:
        return "张三"

    def get_self_id(self) -> str:
        return "999"

    def stop_event(self) -> None:
        self.stopped = True


def make_plugin(**config) -> object:
    defaults = {
        "enabled": True,
        "forward_to_omnibot": True,
        "forward_private": True,
        "omnibot_site_url": "https://example.test",
        "qq_bot_secret": "{{SECRET_gate0001}}",
        "log_all_messages": False,
        "limit_filter_enabled": False,
        "stop_event_after_forward": True,
    }
    defaults.update(config)
    plugin = object.__new__(OMNIBOT.OmniBotGateway)
    plugin.config = defaults
    plugin.logger = FakeLogger()
    plugin._dedupe_seen = {}
    plugin._limit_filter_store = None
    plugin._qq_panel_command_names = {
        item["name"] for item in OMNIBOT.DEFAULT_PANEL_ITEMS
    }
    plugin._remember_session = lambda *args, **kwargs: None
    plugin._build_raw_message = lambda event: (
        plugin._restore_qq_panel_command_slash(event.raw_text)
    )
    plugin._build_onebot_event = lambda *args, **kwargs: {"user_id": "10001"}

    def fake_enqueue(event, payload):
        event.stop_event()
        return True

    plugin._enqueue_forward = Mock(side_effect=fake_enqueue)
    return plugin


class InboundGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_plain_chat_is_not_forwarded_and_local_ai_allowed(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("今天天气不错")

        await plugin.on_qq_message(event)

        plugin._enqueue_forward.assert_not_called()
        self.assertFalse(event.stopped)

    async def test_image_only_message_is_not_forwarded(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("[CQ:image,file=abc.jpg]")

        await plugin.on_qq_message(event)

        plugin._enqueue_forward.assert_not_called()
        self.assertFalse(event.stopped)

    async def test_slash_command_is_forwarded(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("/sign")

        await plugin.on_qq_message(event)

        plugin._enqueue_forward.assert_called_once()
        self.assertTrue(event.stopped)

    async def test_quoted_command_is_forwarded(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("[CQ:reply,id=5] /sign")

        await plugin.on_qq_message(event)

        plugin._enqueue_forward.assert_called_once()

    async def test_qq_panel_command_without_slash_is_forwarded(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("sign")

        await plugin.on_qq_message(event)

        plugin._enqueue_forward.assert_called_once()

    async def test_transfer_message_is_forwarded(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("[CQ:at,qq=12345] + 100")

        await plugin.on_qq_message(event)

        plugin._enqueue_forward.assert_called_once()

    async def test_gate_can_be_disabled(self) -> None:
        plugin = make_plugin(inbound_gate_enabled=False)
        event = FakeEvent("随便聊聊")

        await plugin.on_qq_message(event)

        plugin._enqueue_forward.assert_called_once()


class DedupeTest(unittest.IsolatedAsyncioTestCase):
    def test_duplicate_command_is_silently_dropped(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("/sign")

        self.assertFalse(plugin._should_drop_duplicate(event, "/sign"))
        self.assertTrue(plugin._should_drop_duplicate(event, "/sign"))

    async def test_duplicate_command_stops_event_without_reply(self) -> None:
        plugin = make_plugin()
        first = FakeEvent("/sign")
        second = FakeEvent("/sign")

        await plugin.on_qq_message(first)
        await plugin.on_qq_message(second)

        self.assertEqual(1, plugin._enqueue_forward.call_count)
        self.assertTrue(second.stopped)

    def test_different_users_are_independent(self) -> None:
        plugin = make_plugin()
        first = FakeEvent("/sign", user_id="10001")
        second = FakeEvent("/sign", user_id="10002")

        self.assertFalse(plugin._should_drop_duplicate(first, "/sign"))
        self.assertFalse(plugin._should_drop_duplicate(second, "/sign"))

    def test_bind_uses_arguments_in_key(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("/bind")

        self.assertFalse(plugin._should_drop_duplicate(event, "/bind key-a"))
        self.assertFalse(plugin._should_drop_duplicate(event, "/bind key-b"))
        self.assertTrue(plugin._should_drop_duplicate(event, "/bind key-a"))

    def test_lottery_redpacket_and_grab_skip_dedupe(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("/lottery")

        for command in ("/lottery", "/rp p 10 100", "/grab"):
            self.assertFalse(plugin._should_drop_duplicate(event, command))
            self.assertFalse(plugin._should_drop_duplicate(event, command))

    def test_guess_and_transfer_cool_down(self) -> None:
        plugin = make_plugin()
        event = FakeEvent("/guess")

        self.assertFalse(plugin._should_drop_duplicate(event, "/guess 大 100"))
        self.assertTrue(plugin._should_drop_duplicate(event, "/guess 小 100"))
        self.assertFalse(plugin._should_drop_duplicate(event, "/transfer @x + 100"))
        self.assertTrue(plugin._should_drop_duplicate(event, "/transfer @x + 200"))

    def test_expired_entry_allows_request_again(self) -> None:
        plugin = make_plugin(dedupe_cooldown_seconds=3)
        event = FakeEvent("/sign")

        self.assertFalse(plugin._should_drop_duplicate(event, "/sign"))
        key = ("aiocqhttp", "10001", "/sign", "")
        plugin._dedupe_seen[key] -= 5
        self.assertFalse(plugin._should_drop_duplicate(event, "/sign"))

    def test_dedupe_can_be_disabled(self) -> None:
        plugin = make_plugin(dedupe_enabled=False)
        event = FakeEvent("/sign")

        self.assertFalse(plugin._should_drop_duplicate(event, "/sign"))
        self.assertFalse(plugin._should_drop_duplicate(event, "/sign"))


if __name__ == "__main__":
    unittest.main()
