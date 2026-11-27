from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


PLUGIN_MAIN = Path(__file__).resolve().parents[1] / "main.py"
SPEC = importlib.util.spec_from_file_location(
    "omnibot_plugin_panel_lifecycle_test",
    PLUGIN_MAIN,
)
assert SPEC is not None and SPEC.loader is not None
OMNIBOT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OMNIBOT)


class FakeLogger:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def info(self, message: str, *args) -> None:
        self.messages.append(("info", message % args if args else message))

    def debug(self, message: str, *args) -> None:
        self.messages.append(("debug", message % args if args else message))

    def warning(self, message: str, *args) -> None:
        self.messages.append(("warning", message % args if args else message))

    def error(self, message: str, *args) -> None:
        self.messages.append(("error", message % args if args else message))


class CommandPanelLifecycleTest(unittest.IsolatedAsyncioTestCase):
    def make_plugin(self, **config):
        plugin = object.__new__(OMNIBOT.OmniBotGateway)
        plugin.config = config
        plugin.logger = FakeLogger()
        plugin._panel_sync_task = None
        plugin._panel_sync_state = {}
        plugin._panel_sync_skipped = 0
        return plugin

    async def test_plugin_loaded_starts_panel_sync_after_hot_reload(self):
        plugin = self.make_plugin(enabled=True)
        calls: list[str] = []

        plugin._start_forward_worker = lambda: calls.append("forward")
        plugin._start_command_panel_sync = lambda: calls.append("panel")

        await plugin.on_plugin_loaded()

        self.assertEqual(["forward", "panel"], calls)

    async def test_plugin_loaded_does_nothing_when_disabled(self):
        plugin = self.make_plugin(enabled=False)
        calls: list[str] = []

        plugin._start_forward_worker = lambda: calls.append("forward")
        plugin._start_command_panel_sync = lambda: calls.append("panel")

        await plugin.on_plugin_loaded()

        self.assertEqual([], calls)

    def test_panel_sync_skip_reasons_are_logged(self):
        plugin = self.make_plugin(
            enabled=False,
            command_panel_sync_enabled=False,
            omnibot_site_url="",
            qq_bot_secret="",
        )

        plugin._start_command_panel_sync()

        self.assertEqual("warning", plugin.logger.messages[0][0])
        self.assertIn("插件未启用", plugin.logger.messages[0][1])
        self.assertIn("未开启“同步 QQ 官方指令面板”", plugin.logger.messages[0][1])
        self.assertIn("未配置 OmniBot 站点地址", plugin.logger.messages[0][1])
        self.assertIn("未配置 QQ 安全密钥", plugin.logger.messages[0][1])

    def test_panel_sync_interval_floor_is_30_minutes(self):
        plugin = self.make_plugin(command_panel_sync_interval=60)
        self.assertEqual(1800, plugin.command_panel_sync_interval)

        plugin = self.make_plugin()
        self.assertEqual(1800, plugin.command_panel_sync_interval)

    def make_sync_plugin(self):
        plugin = self.make_plugin(
            enabled=True,
            command_panel_sync_enabled=True,
            omnibot_site_url="https://example.test",
            qq_bot_secret="{{SECRET_panelsync}}",
            command_panel_target_type="all",
            command_panel_remark="panel-remark",
            command_panel_max_items=20,
        )
        manifest_state = {
            "revision": "rev-1",
            "items": [
                {"type": "command", "name": "sign", "desc": "执行每日签到"}
            ],
        }
        token_calls: list[str] = []
        detail_calls: list[str] = []
        panel_state = {
            "items": [dict(item) for item in manifest_state["items"]],
            "remark": "panel-remark",
        }

        async def fake_manifest():
            return {
                "status": "ok",
                "revision": manifest_state["revision"],
                "items": [dict(item) for item in manifest_state["items"]],
            }

        async def fake_token(platform):
            token_calls.append("token")
            return "token-value"

        async def fake_list(token, remark):
            return {"panel_id": "pid-1", "target_type": "all"}, 0

        async def fake_api(token, method, path, payload=None, params=None):
            detail_calls.append(f"{method} {path}")
            if method == "PUT":
                panel = (payload or {}).get("panel") or {}
                if isinstance(panel.get("items"), list):
                    panel_state["items"] = [dict(item) for item in panel["items"]]
                if panel.get("remark"):
                    panel_state["remark"] = panel["remark"]
                return {}
            return {
                "panel": {
                    "items": [dict(item) for item in panel_state["items"]],
                    "remark": panel_state["remark"],
                },
                "group_openids": [],
            }

        plugin._find_qq_official_platform = lambda: object()
        plugin._fetch_command_panel_manifest = fake_manifest
        plugin._get_qq_access_token = fake_token
        plugin._list_qq_panels = fake_list
        plugin._qq_api_request = fake_api
        return plugin, manifest_state, token_calls, detail_calls

    async def test_unchanged_revision_skips_qq_openapi(self):
        plugin, _, token_calls, detail_calls = self.make_sync_plugin()

        self.assertFalse(await plugin._sync_qq_command_panel())
        self.assertEqual(1, len(token_calls))
        self.assertEqual(1, len(detail_calls))

        self.assertFalse(await plugin._sync_qq_command_panel())
        self.assertEqual(1, len(token_calls))
        self.assertEqual(1, len(detail_calls))

    async def test_changed_revision_triggers_full_sync(self):
        plugin, manifest_state, token_calls, detail_calls = self.make_sync_plugin()

        await plugin._sync_qq_command_panel()
        manifest_state["revision"] = "rev-2"
        manifest_state["items"] = [
            {"type": "command", "name": "sign", "desc": "签到一下"}
        ]

        self.assertTrue(await plugin._sync_qq_command_panel())
        self.assertEqual(2, len(token_calls))
        self.assertIn("PUT /v2/panels/pid-1", detail_calls)

    async def test_periodic_full_verify_runs_even_with_same_revision(self):
        plugin, _, token_calls, _ = self.make_sync_plugin()

        await plugin._sync_qq_command_panel()
        plugin._panel_sync_skipped = OMNIBOT.PANEL_SYNC_FULL_VERIFY_EVERY

        await plugin._sync_qq_command_panel()
        self.assertEqual(2, len(token_calls))


if __name__ == "__main__":
    unittest.main()
