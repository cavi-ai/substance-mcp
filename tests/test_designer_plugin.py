import asyncio
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cavi_substance_mcp.designer import bridge, cli, graph, plugin


class PluginInstallTests(unittest.TestCase):
    def test_install_writes_a_plugin_stub(self):
        with tempfile.TemporaryDirectory() as folder:
            result = cli.install(folder)
            path = Path(result["path"])
            self.assertTrue(path.is_file())
            text = path.read_text(encoding="utf-8")
            self.assertIn("initializeSDPlugin", text)
            self.assertIn("cavi_substance_mcp.designer.plugin", text)
            cli.uninstall(folder)
            self.assertFalse(path.exists())


class LiveBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_running_designer_without_plugin_is_refused(self):
        with patch.object(graph.apps, "running", return_value=True), \
                patch.object(graph.bridge, "available", return_value=False), \
                self.assertRaisesRegex(RuntimeError, "plugin install"):
            await graph._dispatch(Path("/Designer"), Path("/tmp"), {"action": "inspect"}, 1)

    async def test_running_designer_uses_the_live_plugin(self):
        with patch.object(graph.apps, "running", return_value=True), \
                patch.object(graph.bridge, "available", return_value=True), \
                patch.object(graph.bridge, "call", return_value={"graphs": []}) as call:
            result = await graph._dispatch(
                Path("/Designer"), Path("/tmp"), {"action": "inspect"}, 1)
        self.assertEqual(result, {"graphs": []})
        call.assert_called_once()

    async def test_live_call_yields_the_event_loop(self):
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()

        def call(*args):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(2):
                raise TimeoutError("the event loop could not release the live call")
            return {"graphs": []}

        with patch.object(graph.apps, "running", return_value=True), \
                patch.object(bridge, "available", return_value=True), \
                patch.object(bridge, "call", side_effect=call):
            task = asyncio.create_task(
                graph._dispatch(Path("/Designer"), Path("/tmp"), {"action": "inspect"}, 5))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertFalse(task.done())
            finally:
                release.set()
                self.assertEqual(await task, {"graphs": []})

    def test_plugin_skips_an_expired_queued_request(self):
        qt = SimpleNamespace(QObject=object, Signal=Mock())
        with patch.object(plugin, "_qt", return_value=qt):
            invoker = plugin._invoker_class()
        box = {"done": threading.Event()}
        with patch.object(plugin, "run") as run:
            invoker._run(None, ({"action": "edit"}, time.monotonic() - 1, box))
        run.assert_not_called()
        self.assertTrue(box["done"].is_set())
        self.assertIsInstance(box["error"], TimeoutError)

    def test_bridge_sends_the_callers_deadline(self):
        request = {"action": "edit"}
        with patch.object(bridge, "load_state", return_value={"port": 9, "token": "abc"}), \
                patch.object(bridge.time, "monotonic", return_value=50), \
                patch.object(bridge, "_request", return_value={"ok": True, "result": {}}) as send:
            bridge.call(request, 1)
        self.assertEqual(send.call_args.args[3:], ({"request": request, "deadline": 51}, 1))

    def test_bridge_state_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "designer-bridge.json"
            path.write_text(json.dumps({"port": 9, "token": "abc"}), encoding="utf-8")
            with patch.dict("os.environ", {"CAVI_DESIGNER_BRIDGE_STATE": str(path)}):
                self.assertEqual(bridge.load_state(), {"port": 9, "token": "abc"})
