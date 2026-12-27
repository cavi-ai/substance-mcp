"""Opt-in native Painter bake and advanced-layer test."""

import asyncio
import os
import sys
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from native_workspace import native_workspace

MESH = ('o Surface\nv -1 -1 0\nv 1 -1 0\nv 1 1 0\nv -1 1 0\n'
        'vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\nvn 0 0 1\nusemtl Surface\n'
        'f 1/1/1 2/2/1 3/3/1\nf 1/1/1 3/3/1 4/4/1\n')


@unittest.skipUnless(os.environ.get('CAVI_PAINTER_NATIVE_BAKE') == '1',
                     'Set CAVI_PAINTER_NATIVE_BAKE=1 for an idle licensed macOS Painter')
class PainterNativeBakeTests(unittest.TestCase):
    def test_bake_one_map_and_one_advanced_layer(self):
        with native_workspace() as folder:
            asyncio.run(self.exercise(Path(folder)))

    async def exercise(self, root):
        (root / 'plane.obj').write_text(MESH)
        parameters = StdioServerParameters(
            command=sys.executable, args=['-m', 'cavi_substance_mcp.painter.server'],
            env={**os.environ, 'CAVI_SUBSTANCE_WORKSPACE': str(root)})
        async with stdio_client(parameters) as (reader, writer), ClientSession(
                reader, writer, read_timeout_seconds=300) as session:
            await session.initialize()

            async def call(tool, args):
                reply = await session.call_tool(tool, args)
                self.assertFalse(reply.is_error, str(reply.content))
                return reply.structured_content

            self.assertFalse((await call('painter_status', {}))['open'],
                             'Save and close the current project before this test')
            ownership = await call('session_control', {'action': 'inspect'})
            token = (await call('session_control', {
                'action': 'claim', 'owner': 'native-bake-test',
                'expected_project': ownership['project_id'], 'ttl_seconds': 600}))['lease_id']
            try:
                await call('project', {'action': 'create', 'mesh_path': 'plane.obj',
                           'default_texture_resolution': 512, 'lease_id': token})
                group = await call('layer_edit', {
                    'action': 'group', 'texture_set': 'Surface', 'name': 'Bake group',
                    'lease_id': token})
                self.assertTrue(group['uid'])
                started = await call('bake', {
                    'action': 'start', 'maps': ['ao'], 'resolution': 128, 'lease_id': token})
                self.assertTrue(started['started'])
                status = await call('bake_status', {})
                for _ in range(60):
                    if not status.get('busy'):
                        break
                    await asyncio.sleep(1)
                    status = await call('bake_status', {})
                self.assertFalse(status.get('busy'))
                self.assertIn(status.get('status'), {'Success', 'Unknown'})
            finally:
                await call('project', {'action': 'close', 'expected_file': None,
                                      'discard_unsaved': True, 'lease_id': token})
                await call('session_control', {'action': 'release', 'lease_id': token})
