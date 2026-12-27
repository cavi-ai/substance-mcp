"""Run one native Designer graph transaction, preserving its input packages."""

import hashlib
import json
import tempfile
import time
from contextlib import suppress
from pathlib import Path

import anyio.to_thread
from cavi_mcp_core import apps, proc

from .. import receipts
from ..core import host_script, workspace
from ..core.lock import FileLock
from . import bridge, runner
from .graph_models import GraphRecipe

IN_APP = "cavi_substance_mcp.designer.graph_native"
LOCK_NAME = ".cavi-designer-authoring.lock"


def executable():
    directory = runner.installation().bin_dir
    for name in ('Adobe Substance 3D Designer', 'Adobe Substance 3D Designer.exe',
                 'Adobe Substance 3D Designer.cmd'):
        path = directory / name
        if path.is_file():
            return path.resolve()
    raise RuntimeError('Designer native application not found beside its CLIs')


class AppLock(FileLock):
    """Fail before launch if another cooperating Designer authoring request owns the app."""

    def __init__(self, root):
        super().__init__(Path(root) / LOCK_NAME)

    def __enter__(self):
        if not self.try_lock():
            raise RuntimeError('Another Designer authoring request is active; nothing launched')
        return self

    def __exit__(self, *_):
        self.release()


def recipe_data(recipe):
    value = recipe.model_dump(mode='json')
    # Creation has high-precision defaults; edits preserve undeclared source settings.
    for name in ('identifier', 'resolution', 'precision', 'seed'):
        if name not in recipe.model_fields_set:
            value.pop(name)
    return value


def package_source(name, root):
    if name.startswith('builtin:'):
        resources = runner.installation().resources
        if resources is None:
            raise RuntimeError('Designer built-in resources were not found')
        suffix = name.removeprefix('builtin:')
        path = (resources / suffix).with_suffix('.sbs').resolve()
        if (not path.is_relative_to(resources) or not path.is_file()
                or path.parent.name not in ('packages', 'templates')):
            raise ValueError('Built-in package must name an installed packages/ or templates/ SBS')
        return path
    return workspace.input_file(root, name, {'.sbs'})


def libraries(operations, root):
    result = {}
    for operation in operations:
        if operation['action'] != 'instance':
            continue
        name = operation['package']
        path = package_source(name, root)
        result[name] = str(path)
    return result


# Node definition IDs and schemas per (Designer executable, version); filled on first use.
CATALOG = {}


def query_source(action, path, root):
    if not path:
        return None
    if action in ('inspect', 'catalog'):
        return package_source(path, root)
    return workspace.input_file(root, path, {'.sbs'})


def catalog_store(key):
    digest = hashlib.sha256(repr(key).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f'cavi-designer-catalog-{digest}.json'


def load_catalog(key):
    path = catalog_store(key)
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    definitions = data.get('definitions')
    if not isinstance(definitions, list) or not all(isinstance(item, str) for item in definitions):
        return None
    return {'definitions': definitions, 'schemas': {}}


def save_catalog(key, definitions):
    """Publish the optional disk cache without exposing a partial write to readers."""
    path = catalog_store(key)
    with suppress(OSError), tempfile.TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / path.name
        staged.write_text(json.dumps({'definitions': definitions}))
        staged.replace(path)


async def _native(app, folder, request, timeout_seconds):
    """Run one request in a fresh Designer whose files live in ``folder``; its result."""
    request_path = folder / '.graph-request.json'
    response = folder / '.graph-response.json'
    script = folder / '.graph-driver.py'
    host_script.prepare(script, request_path, response, IN_APP, request)
    result = await proc.run([app, '--startup-script', script, '--quit'], timeout_seconds)
    if result.returncode != 0:
        raise RuntimeError(runner.failure(result, 'Designer graph authoring'))
    if not response.is_file():
        raise RuntimeError('Designer did not produce a complete graph response')
    reply = host_script.envelope(response, 'Designer')
    if not reply['ok']:
        host_script.raise_error(str(reply.get('error')))
    for private in (request_path, response, script):
        private.unlink()
    return reply.get('result')


def _refuse_running():
    raise RuntimeError(
        'Designer is running or its state is unknown; nothing launched. '
        'Install the live plugin with `cavi-substance-designer-mcp plugin install` '
        'and restart Designer, or save and close that instance before batch authoring.')


async def _dispatch(app, folder, request, timeout_seconds):
    running = apps.running(app)
    if running is False:
        return await _native(app, folder, request, timeout_seconds)
    if await anyio.to_thread.run_sync(bridge.available):
        if request['action'] not in ('create', 'edit'):
            return await anyio.to_thread.run_sync(bridge.call, request, timeout_seconds)
        output = Path(request['output'])
        with tempfile.TemporaryDirectory(prefix='.cavi-designer-result-', dir=folder.parent) as tmp:
            staged = Path(tmp) / output.name
            result = await anyio.to_thread.run_sync(
                bridge.call, {**request, 'output': str(staged)}, timeout_seconds)
            if not staged.is_file() or staged.stat().st_size == 0:
                raise RuntimeError('Designer did not save the authored SBS package')
            staged.replace(output)
            return result
    _refuse_running()


def _request(action, source=None, output=None, query='', offset=0, limit=100):
    return {'action': action, 'recipe': recipe_data(GraphRecipe()),
            'path': str(source) if source else None, 'output': output, 'libraries': {},
            'query': query, 'offset': offset, 'limit': limit}


async def query(action, path=None, query='', offset=0, limit=100, timeout_seconds=300):
    """Inspect a package or search node definitions; writes nothing but the app lock.

    The catalog without a package is read once per Designer version and searched here."""
    if action not in ('inspect', 'catalog'):
        raise ValueError('Unknown graph query')
    if action == 'inspect' and path is None:
        raise ValueError('inspect needs path')
    root = workspace.root(create=True)
    source = query_source(action, path, root)
    app = executable()

    async def run(request):
        with AppLock(root), tempfile.TemporaryDirectory(prefix='cavi-designer-') as temp:
            return await _dispatch(app, Path(temp), request, timeout_seconds)

    if source is not None:
        digest = receipts.sha256_file(source)
        value = await run(_request(action, source, None, query, offset, limit))
        if receipts.sha256_file(source) != digest:
            raise RuntimeError('Source package changed during the query; query again')
        return {**value, 'action': action}
    key = (str(app), await runner.version(runner.installation().require('sbsrender')), str(root))
    if key not in CATALOG:
        cached = load_catalog(key)
        if cached is None:
            value = await run(_request('catalog', limit=10**9))
            cached = {'definitions': value['definitions'], 'schemas': {}}
            save_catalog(key, cached['definitions'])
        CATALOG[key] = cached
    known = CATALOG[key]
    found = [item for item in known['definitions'] if query.lower() in item.lower()]
    result = {'action': action, 'definitions': found[offset:offset + limit],
              'total': len(found), 'offset': offset}
    if query in known['definitions']:
        if query not in known['schemas']:
            value = await run(_request('catalog', query=query, limit=1))
            known['schemas'][query] = value.get('node_schema')
        result['node_schema'] = known['schemas'][query]
    return result


async def invoke(action, directory, path=None, recipe=None, query='', offset=0, limit=100,
                 timeout_seconds=300):
    root = workspace.root(create=True)
    if action not in ('create', 'edit', 'inspect', 'catalog'):
        raise ValueError('Unknown graph action')
    if action in ('edit', 'inspect') and path is None:
        raise ValueError(f'{action} needs path')
    if action == 'create' and path is not None:
        raise ValueError('create does not accept a source path')
    recipe = GraphRecipe.model_validate(recipe or {})
    data = recipe_data(recipe)
    source = query_source(action, path, root)
    source_hash = receipts.sha256_file(source) if source else None
    dependencies = libraries(data['operations'], root)
    app = executable()
    started = time.monotonic()
    with AppLock(root), workspace.new_output_directory(root, directory) as folder:
        output = folder / 'material.sbs'
        value = await _dispatch(app, folder, {
            'action': action, 'recipe': data, 'path': str(source) if source else None,
            'output': str(output), 'libraries': dependencies, 'query': query,
            'offset': offset, 'limit': limit,
        }, timeout_seconds)
        if source and receipts.sha256_file(source) != source_hash:
            raise RuntimeError('Source package changed during authoring; inspect the source')
        report = folder / 'graph.json'
        report.write_text(json.dumps(value, allow_nan=False, indent=2), encoding='utf-8')
        files = [report]
        if action in ('create', 'edit'):
            if not output.is_file() or output.stat().st_size == 0:
                raise RuntimeError('Designer did not save the authored SBS package')
            files.append(output)
        all_sources = {**dependencies, **({path: str(source)} if source else {})}
        manifest = receipts.write_manifest(
            folder, 'designer', 'graph_' + action, root,
            inputs=[Path(p) for p in all_sources.values() if Path(p).is_relative_to(root)],
            external=[receipts.app_resource(name, Path(p))
                      for name, p in all_sources.items() if not Path(p).is_relative_to(root)],
            outputs=files, parameters={'recipe': data}, seconds=time.monotonic()-started)
        return {**value, 'action': action, 'directory': workspace.rel(root, folder),
                'package': workspace.rel(root, output) if output in files else None,
                'manifest': workspace.rel(root, manifest),
                'report': workspace.rel(root, report)}
