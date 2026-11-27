from __future__ import annotations

import asyncio
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock


PLUGIN_MAIN = Path(__file__).resolve().parents[1] / "main.py"
SPEC = importlib.util.spec_from_file_location("omnibot_plugin_limit_filter_test", PLUGIN_MAIN)
assert SPEC is not None and SPEC.loader is not None
OMNIBOT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OMNIBOT)

import limit_filter  # noqa: E402


class FakeLogger:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def info(self, message: str, *args) -> None:
        self.messages.append(("info", message % args if args else message))

    def warning(self, message: str, *args) -> None:
        self.messages.append(("warning", message % args if args else message))

    def error(self, message: str, *args) -> None:
        self.messages.append(("error", message % args if args else message))


class LimitFilterMatchTest(unittest.TestCase):
    def test_normalizes_emoji_fullwidth_and_punctuation(self) -> None:
        self.assertEqual(
            "您今天已经签到过了",
            limit_filter.normalize_text("✅ 您今天已经签到过了！"),
        )
        self.assertEqual(
            "todayisdone",
            limit_filter.normalize_text("ＴＯＤＡＹ　is-done!"),
        )

    def test_matches_rewritten_reply_by_similarity(self) -> None:
        pattern = limit_filter.match_limit_pattern(
            "抱歉，您今天已经签到过了，明天再来吧～",
            ["您今天已经签到过了"],
            76,
        )
        self.assertEqual("您今天已经签到过了", pattern)

    def test_matches_contains_even_below_similarity_threshold(self) -> None:
        pattern = limit_filter.match_limit_pattern(
            "====\n今日已签到\n====",
            ["今日已签到"],
            100,
        )
        self.assertEqual("今日已签到", pattern)

    def test_ignores_too_short_rule(self) -> None:
        self.assertIsNone(
            limit_filter.match_limit_pattern("今天已经签到过了", ["签到"], 0)
        )

    def test_extracts_main_command(self) -> None:
        self.assertEqual("/sign", limit_filter.extract_command_key("/sign"))
        self.assertEqual(
            "/guess",
            limit_filter.extract_command_key("/guess 大 100"),
        )
        self.assertEqual(
            "/sign",
            limit_filter.extract_command_key("[CQ:at,qq=999] /sign"),
        )
        self.assertEqual("", limit_filter.extract_command_key("   "))

    def test_split_command_returns_normalized_arguments(self) -> None:
        self.assertEqual(("/bind", "key-a"), limit_filter.split_command("/bind key-a"))
        self.assertEqual(
            ("/bind", "key-b"),
            limit_filter.split_command("[CQ:reply,id=5] /bind  key-b"),
        )
        self.assertEqual(("/sign", ""), limit_filter.split_command("/sign"))
        self.assertEqual(("", ""), limit_filter.split_command("   "))


class LimitFilterStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "limit_filter.json"
        self.store = limit_filter.LimitFilterStore(self.path)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_default_rules_cover_sign_and_daily_limits(self) -> None:
        rules = self.store.rules
        self.assertIn("您今天已经签到过了", rules)
        self.assertIn("今日已签到", rules)
        self.assertIn("今天最多可抽奖", rules)

    def test_record_then_find_block_for_same_user_and_command(self) -> None:
        record = self.store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )

        self.assertIsNotNone(record)
        found = self.store.find_block(
            platform="aiocqhttp",
            user_id="10001",
            command="/sign",
        )
        self.assertIsNotNone(found)
        self.assertEqual("张三", found["nickname"])
        self.assertEqual("✅ 您今天已经签到过了！", found["reply"])

    def test_different_user_or_command_is_not_blocked(self) -> None:
        self.store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )

        self.assertIsNone(
            self.store.find_block(
                platform="aiocqhttp",
                user_id="10002",
                command="/sign",
            )
        )
        self.assertIsNone(
            self.store.find_block(
                platform="aiocqhttp",
                user_id="10001",
                command="/lottery",
            )
        )

    def test_drop_commands_removes_argument_scopes_only_for_target(self) -> None:
        for command in ("/fl", "/fl pc7pbx33", "/sign"):
            self.store.record_hit(
                platform="aiocqhttp",
                user_id="10001",
                nickname="张三",
                command=command,
                pattern="您今天已经签到过了",
                reply="已经参与过了",
            )

        self.assertEqual(2, self.store.drop_commands({"/fl"}))
        self.assertIsNone(
            self.store.find_block(
                platform="aiocqhttp",
                user_id="10001",
                command="/fl pc7pbx33",
            )
        )
        self.assertIsNotNone(
            self.store.find_block(
                platform="aiocqhttp",
                user_id="10001",
                command="/sign",
            )
        )

    def test_expired_natural_day_record_is_removed(self) -> None:
        self.store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )
        key = limit_filter.record_key("aiocqhttp", "10001", "/sign")
        self.store._records[key]["date"] = "2000-01-01"

        self.assertIsNone(
            self.store.find_block(
                platform="aiocqhttp",
                user_id="10001",
                command="/sign",
            )
        )
        self.assertNotIn(key, self.store._records)

    def test_clear_user_command_removes_record(self) -> None:
        self.store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )

        self.assertTrue(
            self.store.clear_user_command(
                platform="aiocqhttp",
                user_id="10001",
                command="/sign",
            )
        )
        self.assertFalse(
            self.store.clear_user_command(
                platform="aiocqhttp",
                user_id="10001",
                command="/sign",
            )
        )

    def test_increment_hit_counts_repeated_blocks(self) -> None:
        self.store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )

        first = self.store.increment_hit(
            platform="aiocqhttp",
            user_id="10001",
            command="/sign",
        )
        second = self.store.increment_hit(
            platform="aiocqhttp",
            user_id="10001",
            command="/sign",
        )

        self.assertEqual(2, first["hit_count"])
        self.assertEqual(3, second["hit_count"])
        self.assertIsNone(
            self.store.increment_hit(
                platform="aiocqhttp",
                user_id="10002",
                command="/sign",
            )
        )

    def test_clear_user_removes_all_commands_and_keeps_other_users(self) -> None:
        for command in ("/sign", "/lottery"):
            self.store.record_hit(
                platform="aiocqhttp",
                user_id="10001",
                nickname="张三",
                command=command,
                pattern="您今天已经签到过了",
                reply="✅ 您今天已经签到过了！",
            )
        self.store.record_hit(
            platform="aiocqhttp",
            user_id="10002",
            nickname="李四",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )

        cleared = self.store.clear_user(
            platform="aiocqhttp",
            user_id="10001",
        )

        self.assertEqual(2, cleared)
        self.assertIsNone(
            self.store.find_block(
                platform="aiocqhttp",
                user_id="10001",
                command="/sign",
            )
        )
        self.assertIsNone(
            self.store.find_block(
                platform="aiocqhttp",
                user_id="10001",
                command="/lottery",
            )
        )
        self.assertIsNotNone(
            self.store.find_block(
                platform="aiocqhttp",
                user_id="10002",
                command="/sign",
            )
        )

        reloaded = limit_filter.LimitFilterStore(self.path)
        self.assertIsNone(
            reloaded.find_block(
                platform="aiocqhttp",
                user_id="10001",
                command="/sign",
            )
        )
        self.assertIsNotNone(
            reloaded.find_block(
                platform="aiocqhttp",
                user_id="10002",
                command="/sign",
            )
        )

    def test_clear_user_can_scope_to_platform_or_all_platforms(self) -> None:
        for platform in ("aiocqhttp", "qq_official"):
            self.store.record_hit(
                platform=platform,
                user_id="10001",
                nickname="张三",
                command="/sign",
                pattern="您今天已经签到过了",
                reply="✅ 您今天已经签到过了！",
            )

        self.assertEqual(
            1,
            self.store.clear_user(
                platform="aiocqhttp",
                user_id="10001",
            ),
        )
        self.assertIsNotNone(
            self.store.find_block(
                platform="qq_official",
                user_id="10001",
                command="/sign",
            )
        )
        self.assertEqual(1, self.store.clear_user(user_id="10001"))
        self.assertIsNone(
            self.store.find_block(
                platform="qq_official",
                user_id="10001",
                command="/sign",
            )
        )

    def test_state_is_persisted_and_reloaded(self) -> None:
        self.store.set_rules(["您今天已经签到过了", "今日可玩次数已用完"])
        self.store.record_hit(
            platform="qq_official",
            user_id="OPENID",
            nickname="李四",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )

        reloaded = limit_filter.LimitFilterStore(self.path)
        self.assertEqual(
            ["您今天已经签到过了", "今日可玩次数已用完"],
            reloaded.rules,
        )
        record = reloaded.find_block(
            platform="qq_official",
            user_id="OPENID",
            command="/sign",
        )
        self.assertIsNotNone(record)
        self.assertEqual("李四", record["nickname"])

    def test_corrupt_file_is_backed_up_and_defaults_restored(self) -> None:
        self.path.write_text("{not-json", encoding="utf-8")

        store = limit_filter.LimitFilterStore(self.path)

        self.assertEqual(
            list(limit_filter.DEFAULT_PATTERNS),
            store.rules,
        )
        self.assertTrue(
            self.path.with_suffix(self.path.suffix + ".corrupt").exists()
        )

    def test_rules_reject_short_entries_and_duplicates(self) -> None:
        saved = self.store.set_rules(["签到", "今日已签到", "今日已签到"])
        self.assertEqual(["今日已签到"], saved)


class FakeSession:
    def __init__(self) -> None:
        self.session_id = "123456"
        self.message_type = OMNIBOT.MessageType.GROUP_MESSAGE
        self.platform_id = "bot-1"


class FakeEvent:
    def __init__(self, user_id: str = "10001", message: str = "/sign") -> None:
        self.message_str = message
        self.message_obj = SimpleNamespace(
            group_id="123456",
            message_id="msg-1",
            raw_message=None,
            sender=SimpleNamespace(name="张三"),
        )
        self.session = FakeSession()
        self.stopped = False

    def get_message_type(self):
        return OMNIBOT.MessageType.GROUP_MESSAGE

    def get_platform_name(self) -> str:
        return "aiocqhttp"

    def get_group_id(self) -> str:
        return "123456"

    def get_sender_id(self) -> str:
        return "10001"

    def get_sender_name(self) -> str:
        return "张三"

    def get_self_id(self) -> str:
        return "999"

    def stop_event(self) -> None:
        self.stopped = True


class LimitFilterGatewayTest(unittest.IsolatedAsyncioTestCase):
    def make_plugin(self):
        plugin = object.__new__(OMNIBOT.OmniBotGateway)
        plugin.config = {
            "enabled": True,
            "forward_to_omnibot": True,
            "forward_private": True,
            "site_url": "https://example.test",
            "omnibot_site_url": "https://example.test",
            "qq_bot_secret": "{{SECRET_zhh6ndfn}}",
            "limit_filter_enabled": True,
            "log_all_messages": False,
            "stop_event_after_forward": True,
        }
        plugin.logger = FakeLogger()
        plugin._limit_filter_store = limit_filter.LimitFilterStore(
            Path(tempfile.mkdtemp()) / "limit_filter.json"
        )
        plugin._session_by_group = {}
        plugin._session_by_user = {}
        plugin._session_seen_at = {}
        plugin._recall_tasks = set()
        plugin._recall_warnings = set()
        plugin._forward_queue = asyncio.Queue()
        plugin._build_raw_message = lambda event: "[CQ:at,qq=999] /sign"
        plugin._send_reply = AsyncMock()
        plugin._enqueue_forward = Mock(return_value=True)
        plugin._post_to_omnibot = AsyncMock(
            return_value=("✅ 您今天已经签到过了！", {})
        )
        plugin._register_guess_result_watch = Mock()
        return plugin

    async def test_first_reply_records_then_second_request_is_blocked(self) -> None:
        plugin = self.make_plugin()
        # 这里只验证过滤池命中计数，关闭去重避免 3 秒内重复指令被静默丢弃。
        plugin.config["dedupe_enabled"] = False
        event = FakeEvent()
        payload = {
            "message_type": "group",
            "group_id": "123456",
            "user_id": "10001",
        }

        await plugin._process_forward_item(event, payload)
        self.assertEqual(1, plugin._post_to_omnibot.await_count)
        record = plugin._limit_filter_store.find_block(
            platform="aiocqhttp",
            user_id="10001",
            command="/sign",
        )
        self.assertIsNotNone(record)
        self.assertEqual(1, record["hit_count"])

        plugin._send_reply.reset_mock()
        await plugin.on_qq_message(event)

        self.assertTrue(event.stopped)
        plugin._enqueue_forward.assert_not_called()
        plugin._send_reply.assert_awaited_once()
        args = plugin._send_reply.await_args.args
        self.assertEqual("✅ 您今天已经签到过了！", args[1])
        record = plugin._limit_filter_store.find_block(
            platform="aiocqhttp",
            user_id="10001",
            command="/sign",
        )
        self.assertEqual(2, record["hit_count"])

        await plugin.on_qq_message(event)
        record = plugin._limit_filter_store.find_block(
            platform="aiocqhttp",
            user_id="10001",
            command="/sign",
        )
        self.assertEqual(3, record["hit_count"])

    async def test_other_user_or_command_still_forwards(self) -> None:
        plugin = self.make_plugin()
        plugin._limit_filter_store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )

        other_command = FakeEvent(message="/lottery")
        await plugin.on_qq_message(other_command)
        self.assertFalse(other_command.stopped)
        plugin._enqueue_forward.assert_called_once()

        plugin._enqueue_forward.reset_mock()
        other_user = FakeEvent()
        other_user.get_sender_id = lambda: "10002"  # type: ignore[method-assign]
        await plugin.on_qq_message(other_user)
        plugin._enqueue_forward.assert_called_once()

    async def test_successful_reply_clears_stale_record(self) -> None:
        plugin = self.make_plugin()
        plugin._post_to_omnibot = AsyncMock(return_value=("✅ 签到成功", {}))
        payload = {
            "message_type": "group",
            "group_id": "123456",
            "user_id": "10001",
        }
        plugin._limit_filter_store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )
        event = FakeEvent()

        # 发送前复查命中过滤池：本地回放提示，不再请求站点。
        await plugin._process_forward_item(event, payload)
        plugin._post_to_omnibot.assert_not_awaited()
        plugin._send_reply.assert_awaited_once()

        # 站点明确返回成功时清除陈旧记录，允许后续再次转发。
        plugin._observe_limit_reply(event, payload, "✅ 签到成功")

        self.assertIsNone(
            plugin._limit_filter_store.find_block(
                platform="aiocqhttp",
                user_id="10001",
                command="/sign",
            )
        )

    async def test_disabled_filter_never_blocks(self) -> None:
        plugin = self.make_plugin()
        plugin.config["limit_filter_enabled"] = False
        plugin._limit_filter_store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/sign",
            pattern="您今天已经签到过了",
            reply="✅ 您今天已经签到过了！",
        )

        event = FakeEvent()
        await plugin.on_qq_message(event)

        self.assertFalse(event.stopped)
        plugin._enqueue_forward.assert_called_once()

    def test_fl_is_never_locally_filtered(self) -> None:
        # 固定抽奖可能有多个活动，参与状态必须由站点按参与码判定，
        # 插件不能把 /fl 的回复缓存后跨活动回放。
        for message in ("/fl PC7PBX33", "/固定抽奖 PC7PBX33", "/fl"):
            self.assertEqual(
                "",
                OMNIBOT.OmniBotGateway._limit_filter_scope(message),
            )
        self.assertEqual(
            "/sign",
            OMNIBOT.OmniBotGateway._limit_filter_scope("/sign"),
        )

    async def test_stale_fl_record_never_blocks_any_campaign(self) -> None:
        plugin = self.make_plugin()
        plugin._limit_filter_store.record_hit(
            platform="aiocqhttp",
            user_id="10001",
            nickname="张三",
            command="/fl pc7pbx33",
            pattern="你已在参与名单中",
            reply="ℹ️ 你已在参与名单中，无需重复参与。",
        )

        for message in ("/fl PC7PBX33", "/fl BYHC946Y", "/fl"):
            self.assertIsNone(
                plugin._limit_block_for_event(
                    FakeEvent(message=message),
                    "10001",
                )
            )

    async def test_fl_reply_is_never_cached(self) -> None:
        plugin = self.make_plugin()

        plugin._observe_limit_reply(
            FakeEvent(message="/fl BYHC946Y"),
            {"user_id": "10001"},
            "ℹ️ 你已在参与名单中，无需重复参与。",
        )

        self.assertEqual([], plugin._limit_filter_store.to_state()["records"])

    async def test_fl_dedupe_treats_code_case_insensitively(self) -> None:
        plugin = self.make_plugin()
        first = FakeEvent(message="/fl PC7PBX33")
        second = FakeEvent(message="/fl pc7pbx33")

        self.assertFalse(
            plugin._should_drop_duplicate(first, first.message_str)
        )
        self.assertTrue(
            plugin._should_drop_duplicate(second, second.message_str)
        )

    async def test_joined_campaign_does_not_block_another_campaign(self) -> None:
        plugin = self.make_plugin()
        plugin.config["dedupe_enabled"] = False
        payload = {
            "message_type": "group",
            "group_id": "123456",
            "user_id": "10001",
        }

        plugin._post_to_omnibot = AsyncMock(
            return_value=("ℹ️ 你已在参与名单中，无需重复参与。", {})
        )
        joined = FakeEvent(message="/fl PC7PBX33")
        await plugin._process_forward_item(joined, payload)
        self.assertEqual(1, plugin._post_to_omnibot.await_count)
        self.assertEqual([], plugin._limit_filter_store.to_state()["records"])

        plugin._post_to_omnibot = AsyncMock(
            return_value=("✅ 参与成功，祝你好运！", {})
        )
        plugin._send_reply.reset_mock()
        other = FakeEvent(message="/fl BYHC946Y")
        await plugin._process_forward_item(other, payload)

        self.assertEqual(1, plugin._post_to_omnibot.await_count)
        plugin._send_reply.assert_awaited_once()
        self.assertEqual("✅ 参与成功，祝你好运！", plugin._send_reply.await_args.args[1])


if __name__ == "__main__":
    unittest.main()
