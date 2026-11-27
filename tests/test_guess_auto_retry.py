from __future__ import annotations

import asyncio
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


PLUGIN_MAIN = Path(__file__).resolve().parents[1] / "main.py"
SPEC = importlib.util.spec_from_file_location(
    "omnibot_plugin_guess_auto_retry_test",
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

    def info(self, message: str, *args) -> None:
        self._record("info", message, *args)

    def warning(self, message: str, *args) -> None:
        self._record("warning", message, *args)

    def error(self, message: str, *args) -> None:
        self._record("error", message, *args)


def make_plugin(**config) -> object:
    defaults = {
        "enabled": True,
        "guess_auto_retry_enabled": True,
        "guess_auto_retry_interval_seconds": 15,
        "guess_auto_retry_max_wait_seconds": 600,
        "reply_prefix": "",
    }
    defaults.update(config)
    plugin = object.__new__(OMNIBOT.OmniBotGateway)
    plugin.config = defaults
    plugin.logger = FakeLogger()
    plugin._guess_retry_tasks = set()
    plugin._guess_retry_pending = {}
    plugin._guess_retry_dup_notice_at = {}
    return plugin


class GuessAutoRetryTest(unittest.IsolatedAsyncioTestCase):
    def test_parse_guess_bet_args(self) -> None:
        self.assertEqual(
            ("大", "100"),
            OMNIBOT.OmniBotGateway._parse_guess_bet_args("/guess 大 100"),
        )
        self.assertEqual(
            ("小", "50"),
            OMNIBOT.OmniBotGateway._parse_guess_bet_args("/猜大小 小 50"),
        )
        self.assertIsNone(
            OMNIBOT.OmniBotGateway._parse_guess_bet_args("/guess"),
        )
        self.assertIsNone(
            OMNIBOT.OmniBotGateway._parse_guess_bet_args("/guess 大 0"),
        )

    def test_detects_closed_reply(self) -> None:
        self.assertTrue(
            OMNIBOT.OmniBotGateway._is_guess_closed_reply(
                "原因：本期已经封盘，请等待下一期。"
            )
        )
        self.assertFalse(
            OMNIBOT.OmniBotGateway._is_guess_closed_reply("魔力值不足。")
        )

    def test_detects_transient_busy_reply(self) -> None:
        self.assertTrue(
            OMNIBOT.OmniBotGateway._is_guess_retry_transient_reply(
                "⏳ 当前排队人数较多，请稍后再试。"
            )
        )
        self.assertTrue(
            OMNIBOT.OmniBotGateway._is_guess_retry_transient_reply(
                "本期已经封盘，请等待下一期。"
            )
        )
        self.assertFalse(
            OMNIBOT.OmniBotGateway._is_guess_retry_transient_reply(
                "❌ 下注失败\n魔力值不足。"
            )
        )

    async def test_closed_reply_schedules_retry_and_replaces_failure(self) -> None:
        plugin = make_plugin()
        sent: list[str] = []
        started = asyncio.Event()

        async def fake_send_reply(event, reply_text, is_group, user_id):
            sent.append(reply_text)

        async def fake_loop(**kwargs):
            started.set()

        plugin._send_reply = fake_send_reply
        plugin._run_guess_retry_loop = fake_loop
        event = SimpleNamespace(session=object())
        payload = {
            "message_type": "group",
            "user_id": 10001,
            "raw_message": "/guess 大 100",
        }

        handled = await plugin._maybe_schedule_guess_retry(
            event,
            payload,
            "❌ [猜大小下注失败]\n原因：本期已经封盘，请等待下一期。",
        )
        await asyncio.wait_for(started.wait(), timeout=1)

        self.assertTrue(handled)
        self.assertEqual(1, len(sent))
        self.assertIn("已为你预约下一期", sent[0])
        self.assertIn("大 100 魔力", sent[0])
        self.assertNotIn("下注失败", sent[0])

    async def test_non_closed_reply_does_not_schedule(self) -> None:
        plugin = make_plugin()
        plugin._send_reply = AsyncMock()

        handled = await plugin._maybe_schedule_guess_retry(
            SimpleNamespace(session=object()),
            {"message_type": "group", "user_id": 10001},
            "❌ 下注失败\n魔力值不足。",
        )

        self.assertFalse(handled)
        plugin._send_reply.assert_not_awaited()
        self.assertEqual(set(), plugin._guess_retry_tasks)

    async def test_duplicate_same_bet_only_schedules_once(self) -> None:
        plugin = make_plugin()
        sent: list[str] = []
        started = asyncio.Event()

        async def fake_send_reply(event, reply_text, is_group, user_id):
            sent.append(reply_text)

        async def fake_loop(**kwargs):
            started.set()
            await asyncio.sleep(3600)

        plugin._send_reply = fake_send_reply
        plugin._run_guess_retry_loop = fake_loop
        payload = {
            "platform": "aiocqhttp",
            "message_type": "group",
            "group_id": "88888",
            "user_id": 10001,
            "raw_message": "/guess 大 100",
        }

        for _ in range(3):
            handled = await plugin._maybe_schedule_guess_retry(
                SimpleNamespace(session=object()),
                payload,
                "本期已经封盘，请等待下一期。",
            )
            self.assertTrue(handled)
            await asyncio.wait_for(started.wait(), timeout=1)

        self.assertIn("已为你预约下一期", sent[0])
        self.assertEqual(
            1,
            sum("已为你预约下一期" in item for item in sent),
        )
        self.assertLessEqual(len(sent), 2)
        self.assertEqual(1, len(plugin._guess_retry_pending))

    async def test_different_amount_gets_separate_retry(self) -> None:
        plugin = make_plugin()
        sent: list[str] = []

        async def fake_send_reply(event, reply_text, is_group, user_id):
            sent.append(reply_text)

        async def fake_loop(**kwargs):
            await asyncio.sleep(3600)

        plugin._send_reply = fake_send_reply
        plugin._run_guess_retry_loop = fake_loop
        base = {
            "platform": "aiocqhttp",
            "message_type": "group",
            "group_id": "88888",
            "user_id": 10001,
        }

        for amount in ("100", "200"):
            await plugin._maybe_schedule_guess_retry(
                SimpleNamespace(session=object()),
                dict(base, raw_message=f"/guess 大 {amount}"),
                "本期已经封盘，请等待下一期。",
            )

        self.assertEqual(2, len(sent))
        self.assertEqual(2, len(plugin._guess_retry_pending))

    async def test_pending_limit_per_user(self) -> None:
        plugin = make_plugin(guess_auto_retry_max_pending_per_user=1)
        sent: list[str] = []

        async def fake_send_reply(event, reply_text, is_group, user_id):
            sent.append(reply_text)

        async def fake_loop(**kwargs):
            await asyncio.sleep(3600)

        plugin._send_reply = fake_send_reply
        plugin._run_guess_retry_loop = fake_loop
        base = {
            "platform": "aiocqhttp",
            "message_type": "group",
            "group_id": "88888",
            "user_id": 10001,
        }

        for amount in ("100", "200"):
            self.assertTrue(
                await plugin._maybe_schedule_guess_retry(
                    SimpleNamespace(session=object()),
                    dict(base, raw_message=f"/guess 大 {amount}"),
                    "本期已经封盘，请等待下一期。",
                )
            )

        self.assertEqual(2, len(sent))
        self.assertIn("本次未登记", sent[1])
        self.assertEqual(1, len(plugin._guess_retry_pending))

    async def test_retry_key_cleared_after_task_finishes(self) -> None:
        plugin = make_plugin()
        sent: list[str] = []

        async def fake_send_reply(event, reply_text, is_group, user_id):
            sent.append(reply_text)

        async def fake_loop(**kwargs):
            return None

        plugin._send_reply = fake_send_reply
        plugin._run_guess_retry_loop = fake_loop
        payload = {
            "platform": "aiocqhttp",
            "message_type": "group",
            "group_id": "88888",
            "user_id": 10001,
            "raw_message": "/guess 大 100",
        }

        for _ in range(2):
            await plugin._maybe_schedule_guess_retry(
                SimpleNamespace(session=object()),
                payload,
                "本期已经封盘，请等待下一期。",
            )
            await asyncio.sleep(0)
            await asyncio.sleep(0)

        self.assertEqual(2, len(sent))
        self.assertEqual({}, plugin._guess_retry_pending)

    async def test_disabled_auto_retry_does_not_intercept(self) -> None:
        plugin = make_plugin(guess_auto_retry_enabled=False)

        handled = await plugin._maybe_schedule_guess_retry(
            SimpleNamespace(session=object()),
            {
                "message_type": "group",
                "user_id": 10001,
                "raw_message": "/guess 大 100",
            },
            "本期已经封盘，请等待下一期。",
        )

        self.assertFalse(handled)

    async def test_retry_loop_resubmits_until_success(self) -> None:
        plugin = make_plugin()
        posts: list[dict] = []
        notices: list[str] = []
        replies = [
            "本期已经封盘，请等待下一期。",
            "✅ [猜大小下注成功]\n期号：202611270001",
        ]

        async def fake_post(payload):
            posts.append(payload)
            return replies.pop(0), {}

        async def fake_sleep(seconds):
            return None

        async def fake_notice(session, user_id, is_group, text):
            notices.append(text)

        plugin._post_to_omnibot = fake_post
        plugin._guess_retry_sleep = fake_sleep
        plugin._send_session_notice = fake_notice
        plugin._register_guess_result_watch = lambda metadata: None

        await plugin._run_guess_retry_loop(
            session=object(),
            user_id="10001",
            is_group=True,
            payload={"message_type": "group", "user_id": 10001},
            side_text="大",
            amount="100",
            max_wait_seconds=60,
        )

        self.assertEqual(2, len(posts))
        self.assertEqual(1, len(notices))
        self.assertIn("下注成功", notices[0])

    async def test_retry_loop_sends_real_failure_and_stops(self) -> None:
        plugin = make_plugin()
        notices: list[str] = []

        async def fake_post(payload):
            return "❌ 下注失败\n魔力值不足。", {}

        async def fake_sleep(seconds):
            return None

        async def fake_notice(session, user_id, is_group, text):
            notices.append(text)

        plugin._post_to_omnibot = fake_post
        plugin._guess_retry_sleep = fake_sleep
        plugin._send_session_notice = fake_notice
        plugin._register_guess_result_watch = lambda metadata: None

        await plugin._run_guess_retry_loop(
            session=object(),
            user_id="10001",
            is_group=True,
            payload={"message_type": "group", "user_id": 10001},
            side_text="大",
            amount="100",
            max_wait_seconds=60,
        )

        self.assertEqual(["❌ 下注失败\n魔力值不足。"], notices)

    async def test_retry_loop_keeps_waiting_when_queue_busy(self) -> None:
        plugin = make_plugin()
        posts: list[dict] = []
        notices: list[str] = []
        replies = [
            "⏳ 当前排队人数较多，请稍后再试。",
            "✅ [猜大小下注成功]\n期号：202611270001",
        ]

        async def fake_post(payload):
            posts.append(payload)
            return replies.pop(0), {}

        async def fake_sleep(seconds):
            return None

        async def fake_notice(session, user_id, is_group, text):
            notices.append(text)

        plugin._post_to_omnibot = fake_post
        plugin._guess_retry_sleep = fake_sleep
        plugin._send_session_notice = fake_notice
        plugin._register_guess_result_watch = lambda metadata: None

        await plugin._run_guess_retry_loop(
            session=object(),
            user_id="10001",
            is_group=True,
            payload={"message_type": "group", "user_id": 10001},
            side_text="大",
            amount="100",
            max_wait_seconds=60,
        )

        self.assertEqual(2, len(posts))
        self.assertEqual(["✅ [猜大小下注成功]\n期号：202611270001"], notices)

    async def test_retry_loop_times_out(self) -> None:
        plugin = make_plugin()
        notices: list[str] = []

        async def fake_notice(session, user_id, is_group, text):
            notices.append(text)

        plugin._send_session_notice = fake_notice

        await plugin._run_guess_retry_loop(
            session=object(),
            user_id="10001",
            is_group=True,
            payload={"message_type": "group", "user_id": 10001},
            side_text="大",
            amount="100",
            max_wait_seconds=0,
        )

        self.assertEqual(1, len(notices))
        self.assertIn("自动续投超时", notices[0])
        self.assertIn("/guess 大 100", notices[0])

    async def test_session_notice_sends_plain_text(self) -> None:
        plugin = make_plugin(reply_prefix="[Omni] ")
        captured: list[object] = []

        async def fake_send(session, chain):
            captured.append(chain)
            return True, ""

        plugin._find_platform_for_session = lambda session: None
        plugin._send_session_chain = fake_send

        await plugin._send_session_notice(object(), "10001", True, "已续投")

        self.assertEqual(1, len(captured))
        chain = captured[0]
        self.assertEqual("[Omni]已续投", chain.chain[0].text)
        self.assertFalse(chain.use_markdown_)


if __name__ == "__main__":
    unittest.main()
