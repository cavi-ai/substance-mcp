import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cavi_substance_mcp.designer import bridge, cli, graph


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

    def test_bridge_state_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "designer-bridge.json"
            path.write_text(json.dumps({"port": 9, "token": "abc"}), encoding="utf-8")
            with patch.dict("os.environ", {"CAVI_DESIGNER_BRIDGE_STATE": str(path)}):
                self.assertEqual(bridge.load_state(), {"port": 9, "token": "abc"})
