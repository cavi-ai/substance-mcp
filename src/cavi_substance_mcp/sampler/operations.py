"""Operations and batch jobs that run inside Sampler's embedded Python.

launch.py starts Sampler with the core/host_script.py driver, which calls ``run`` with
the request. Sampler's interpreter has no third-party packages and cannot see the
host-side modules, so this module and everything it imports stay standard library only
and never import launch, runner, lock, batch, job or anything under core except
workspace; the driver installs the mcp-core modules workspace needs.
tests/test_import_closure.py enforces both.
"""

import json  # noqa: F401 -- sibling modules use this after exec
import math
import re
import shutil  # noqa: F401 -- sibling modules use this after exec
import subprocess  # noqa: F401 -- sibling modules use this after exec
import tempfile  # noqa: F401 -- sibling modules use this after exec
import time
import xml.etree.ElementTree as ET  # noqa: F401 -- sibling modules use this after exec
from pathlib import Path

from .. import receipts
from ..core.workspace import existing, input_file, new_output_directory, rel
from . import names as filenames
from . import targets  # noqa: F401 -- sibling modules use this after exec
from .names import (
    BLEND_MODES,
    EXPORT_FORMATS,  # noqa: F401 -- sibling modules use this after exec
    IMPORT_OPTIONS,
    MATERIAL_TYPES,  # noqa: F401 -- sibling modules use this after exec
    MUTATING,  # noqa: F401 -- sibling modules use this after exec
    PROJECT,
    RESOURCE,
    USAGE,
)

IMAGES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".tga", ".exr", ".hdr", ".bmp", ".psd"}
RESOURCE_FILES = {".sbsar", ".sbs"}
USAGE_LABEL = re.compile(r"^[^@\x00-\x1f\x7f]{1,64}$")
_BATCH = {"active": False}
_CURRENT = {"path": None}
# The installed Sampler's version, supplied by the host with each request.
_APP = {"version": None, "cooker": None}
_GROUP_KEY = "cavi_exposure_groups"
def _wait_file(path: Path, timeout: float = 120) -> Path:
    deadline = time.monotonic() + timeout
    while not path.is_file() and time.monotonic() < deadline:
        time.sleep(0.1)
    if not path.is_file():
        raise RuntimeError(f"Sampler did not write {path.name}")
    return path


def _wait_changed(path: Path, before: int | None, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file() and path.stat().st_mtime_ns != before:
            return
        time.sleep(0.05)
    raise RuntimeError("Sampler did not finish saving the project")


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _map_names(stem: str) -> set[str]:
    """Every trailing run of a file stem's words, joined: ``Rock_Base_Color`` gives
    ``color``, ``basecolor`` and ``rockbasecolor``."""
    words = [word for word in re.split(r"[^a-z0-9]+", stem.lower()) if word]
    return {"".join(words[index:]) for index in range(len(words))}


def _missing_maps(files: list[Path], expected) -> list[str]:
    names = set().union(*(_map_names(item.stem) for item in files))
    return [name for name in expected if _squash(name) not in names]


def _wait_files(directory: Path, timeout: float = 600, expected=(), poll: float = 0.2,
                grace: float = 3.0, settle: float = 1.0) -> list[Path]:
    """Wait for a finished export: every expected map present and no file still growing.

    Files count as finished once no size has changed for ``settle`` seconds, so a pause
    in Sampler's flush longer than one poll does not end the wait. Files that are settled
    but still lack an expected map fail after ``grace`` seconds instead of waiting out the
    full timeout, because the export controller has already returned.
    """
    deadline = time.monotonic() + timeout
    previous, changed_at, settled_since = None, time.monotonic(), None
    while True:
        files = sorted(
            item for item in directory.rglob("*")
            if item.is_file() and not item.is_symlink() and item.stat().st_size
        )
        sizes = {item: item.stat().st_size for item in files}
        now = time.monotonic()
        missing = _missing_maps(files, expected)
        if sizes != previous:
            changed_at, settled_since = now, None
        elif files and now - changed_at >= min(settle, timeout):
            if not missing:
                return files
            settled_since = settled_since or now
            if now - settled_since >= min(grace, timeout):
                break
        previous = sizes
        if now >= deadline:
            break
        time.sleep(poll)
    if not files:
        raise RuntimeError("Sampler exported no files")
    if missing:
        raise RuntimeError(
            "Sampler export is incomplete; missing maps: " + ", ".join(missing)
            + "; found: " + ", ".join(item.name for item in files[:16])
        )
    raise RuntimeError("Sampler export files were still changing when the wait ended")


def _display(root: Path, path) -> str | None:
    if not path:
        return None
    try:
        return rel(root, path)
    except (OSError, ValueError):
        return str(path)


def _name(value, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    try:
        return filenames.plain_name(value)
    except ValueError:
        raise ValueError(f"{label} must be a plain file name") from None


def _resource_label(value, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    value = value.strip()
    if not RESOURCE.fullmatch(value) or value.startswith("-"):
        raise ValueError(f"{label} must be a printable resource name")
    return value


def _position(value) -> int:
    if type(value) is not int or not 0 <= value <= 100000:
        raise ValueError("position must be a non-negative integer")
    return value


def _list(value, label: str, limit=256) -> list:
    if not isinstance(value, list) or not value or len(value) > limit:
        raise ValueError(f"{label} must be a non-empty list of at most {limit} items")
    return value


def _jsonable(value, depth=0):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if depth > 4:
        return str(value)[:256]
    if isinstance(value, (list, tuple)):
        return [_jsonable(item, depth + 1) for item in value[:256]]
    if isinstance(value, dict):
        return {
            str(key)[:128]: _jsonable(item, depth + 1)
            for key, item in list(value.items())[:256]
        }
    if hasattr(value, "id") and hasattr(value, "label"):
        return {"id": _get(value, "id"), "label": _get(value, "label")}
    return str(value)[:256]


def _get(value, name, default=None):
    try:
        return getattr(value, name)
    except Exception:  # noqa: BLE001 -- optional native properties vary by version
        return default


def _call(value, name):
    method = _get(value, name)
    if not callable(method):
        return None
    try:
        return method()
    except Exception:  # noqa: BLE001 -- optional native methods
        return None


def _enum(value):
    if value is None:
        return None
    name = _get(value, "name")
    if isinstance(name, str):
        return name
    text = str(value)
    return text.rsplit(".", 1)[-1].rsplit(":", 1)[-1].strip("<> ")


def _members(enum) -> list[str]:
    members = _get(enum, "__members__")
    if isinstance(members, dict):
        return sorted(str(name) for name in members)
    found = []
    for name in dir(enum):
        if name.startswith("_"):
            continue
        value = _get(enum, name)
        if isinstance(value, enum) or (isinstance(value, str) and value == name):
            found.append(name)
    return sorted(set(found))


def _usage(value):
    if hasattr(value, "id"):
        return _get(value, "id")
    return _enum(value)


def _resource_name(value):
    name = _get(value, "name")
    return name if isinstance(name, str) else str(name)


def _metadata(asset) -> dict:
    metadata = _get(asset, "metadata")
    custom = _get(metadata, "custom_metadata")
    if isinstance(custom, dict) and _GROUP_KEY in custom:
        custom = {key: value for key, value in custom.items() if key != _GROUP_KEY}
    return {
        "name": _jsonable(_get(metadata, "name")),
        "author": _jsonable(_get(metadata, "author")),
        "category": _jsonable(_get(metadata, "category")),
        "description": _jsonable(_get(metadata, "description")),
        "tags": _jsonable(_get(metadata, "tags")),
        "physical_size": _jsonable(_get(metadata, "physical_size")),
        "custom_metadata": _jsonable(custom),
    }


def _asset(asset) -> dict:
    return {
        "name": _jsonable(_get(asset, "name")),
        "type": _enum(_get(asset, "type")),
        "material_model": _enum(_get(asset, "material_model")),
        "resolution": _jsonable(_get(asset, "document_resolution")),
        "metadata": _metadata(asset),
        "layer_count": len(_get(asset, "get_layers", list)() or []),
    }


def _parameter_info(item) -> dict:
    return {
        "identifier": _jsonable(_get(item, "identifier")),
        "label": _jsonable(_get(item, "label")),
        "type": _enum(_get(item, "type")),
        "widget": _enum(_get(item, "widget_type")),
        "value": _jsonable(_get(item, "value")),
        "default": _jsonable(_get(item, "default_value")),
        "min": _jsonable(_get(item, "min_value")),
        "max": _jsonable(_get(item, "max_value")),
        "enum_values": _jsonable(_call(item, "enum_values")),
        "value_labels": _jsonable(_call(item, "value_labels")),
        "visible": bool(_get(item, "visible", False)),
    }


def _usage_id(value):
    if isinstance(value, str):
        return value
    return _get(value, "id")


def _usage_label(value):
    if isinstance(value, str):
        return value
    return _get(value, "label")


def _usage_map(asset):
    found = {}
    for layer in asset.get_layers():
        for attribute in ("output_usages", "applied_channels", "blend_applied_channels"):
            for usage in _get(layer, attribute, []) or []:
                uid, label = _usage_id(usage), _usage_label(usage)
                for key in {uid, label}:
                    if not key:
                        continue
                    found.setdefault(key, {})
                    if uid:
                        found[key][uid] = usage
    return found


def _resolve_usage(asset, name: str):
    mapping = _usage_map(asset)
    matches = mapping.get(name, {})
    if not matches:
        known = ", ".join(sorted(mapping)[:64]) or "none"
        raise ValueError(f"Usage {name!r} not found; known: {known}")
    if len(matches) > 1:
        raise ValueError(
            f"Usage {name!r} is ambiguous; use one of: " + ", ".join(sorted(matches))
        )
    return next(iter(matches.values()))


def _usage_labels(layer):
    labels = {}
    for attribute in ("output_usages", "applied_channels", "blend_applied_channels"):
        for usage in _get(layer, attribute, []) or []:
            uid, label = _usage_id(usage), _usage_label(usage)
            if uid and label:
                labels[str(uid)] = label
    return labels


def _layer(layer) -> dict:
    parameters = [
        _parameter_info(item) for item in list(_get(layer, "parameters", []) or [])[:128]
    ]
    blend_parameters = [
        _parameter_info(item) for item in list(_get(layer, "blend_parameters", []) or [])[:128]
    ]
    return {
        "name": _jsonable(_get(layer, "name")),
        "type": _enum(_get(layer, "type")),
        "position": _jsonable(_get(layer, "position")),
        "output_usages": [_usage(item) for item in _get(layer, "output_usages", []) or []],
        "applied_channels": [_usage(item) for item in _get(layer, "applied_channels", []) or []],
        "blend_applied_channels": [
            _usage(item) for item in _get(layer, "blend_applied_channels", []) or []
        ],
        "blend_mode": _enum(_get(layer, "blend_mode")),
        "image_names": _jsonable(_get(layer, "image_names")),
        "presets": _jsonable(_get(layer, "presets")),
        "parameters": parameters,
        "blend_parameters": blend_parameters,
        "usage_labels": _usage_labels(layer),
    }


def _slug(value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
    return text or "asset"


def _find_layer(asset, name: str, position: int | None = None):
    layers = list(asset.get_layers())
    matches = [item for item in layers if _get(item, "name") == name]
    if position is not None:
        matches = [item for item in matches if _get(item, "position") == position]
    if not matches:
        available = ", ".join(
            f"{_get(item, 'name')}@{_get(item, 'position')}" for item in layers[:64]
        ) or "none"
        raise ValueError(f"Layer {name!r} not found; layers: {available}")
    if len(matches) > 1:
        raise ValueError(f"Layer {name!r} is ambiguous; provide position")
    return matches[0]


def _parameter_in(parameters, identifier: str):
    matches = [item for item in parameters if _get(item, "identifier") == identifier]
    if not matches:
        matches = [item for item in parameters if _get(item, "label") == identifier]
    if not matches:
        available = ", ".join(
            str(_get(item, "identifier")) for item in parameters[:64]
        ) or "none"
        raise ValueError(f"Parameter {identifier!r} not found; parameters: {available}")
    if len(matches) > 1:
        raise ValueError(f"Parameter {identifier!r} is ambiguous")
    return matches[0]


def _parameter(layer, identifier: str):
    return _parameter_in(list(_get(layer, "parameters", []) or []), identifier)


def _bounds(parameter, value) -> None:
    low, high = _get(parameter, "min_value"), _get(parameter, "max_value")
    color = _enum(_get(parameter, "widget_type")) == "color"
    values = value if isinstance(value, list) else [value]
    for index, item in enumerate(values):
        if not isinstance(item, (int, float)) or isinstance(item, bool):
            continue
        floor = low[index] if isinstance(low, (list, tuple)) and index < len(low) else low
        ceiling = high[index] if isinstance(high, (list, tuple)) and index < len(high) else high
        # Sampler reports zero placeholders for color-picker bounds, including
        # components whose current/default values are nonzero.
        if color and floor == 0 and ceiling == 0:
            continue
        if isinstance(floor, (int, float)) and item < floor:
            raise ValueError(f"{_get(parameter, 'identifier')} is below {floor}")
        if isinstance(ceiling, (int, float)) and item > ceiling:
            raise ValueError(f"{_get(parameter, 'identifier')} is above {ceiling}")


def _parameter_value(parameter, value):
    kind = _enum(_get(parameter, "type"))
    identifier = _get(parameter, "identifier")
    if kind == "string":
        if not isinstance(value, str):
            raise ValueError(f"{identifier} expects a string")
        return value
    if kind == "image":
        raise ValueError(f"{identifier} is an image parameter and is not supported")
    match = re.fullmatch(r"(float|integer)([1-4])?", kind or "")
    if not match:
        raise ValueError(f"{identifier} has unsupported type {kind}")
    size = int(match.group(2) or 1)
    if size == 1 and match.group(1) == "integer" and isinstance(value, str):
        labels = _call(parameter, "enum_values") or []
        found = None
        for entry in labels:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2 and str(entry[0]) == value:
                found = entry[1]
                break
        if found is None:
            names = ", ".join(str(entry[0]) for entry in labels[:64]
                              if isinstance(entry, (list, tuple)) and entry) or "none"
            raise ValueError(f"{identifier} has no label {value!r}; labels: {names}")
        value = found
    items = value if isinstance(value, list) else [value]
    if len(items) != size:
        raise ValueError(f"{identifier} expects {size} value(s)")
    converted = []
    for item in items:
        if match.group(1) == "integer":
            if isinstance(item, bool):
                item = int(item)
            if type(item) is not int:
                raise ValueError(f"{identifier} expects integers")
        else:
            if isinstance(item, bool) or type(item) not in (int, float) or not math.isfinite(item):
                raise ValueError(f"{identifier} expects finite numbers")
            item = float(item)
        converted.append(item)
    choices = _call(parameter, "enum_values") or []
    allowed = [entry[1] for entry in choices
               if isinstance(entry, (list, tuple)) and len(entry) >= 2]
    if size == 1 and match.group(1) == "integer" and allowed:
        if converted[0] not in allowed:
            raise ValueError(f"{identifier} expects a declared choice")
    elif size == 1 and _enum(_get(parameter, "widget_type")) == "toggle_button":
        if converted[0] not in (0, 1):
            raise ValueError(f"{identifier} expects zero or one")
    else:
        _bounds(parameter, converted)
    return converted[0] if size == 1 else converted


def _open(ssa, root: Path, name: str | None) -> Path | None:
    if name is None:
        return None
    candidate = (root / name).resolve()
    if _CURRENT.get("path") == candidate:
        return candidate
    path = input_file(root, name, PROJECT)
    try:
        current = ssa.get_project_path()
    except Exception:  # noqa: BLE001 -- optional native call
        current = ""
    if current:
        try:
            if Path(current).resolve() == path:
                return path
        except OSError:
            pass
    opened = ssa.open_project(str(path))
    if not opened:
        raise RuntimeError(f"Sampler did not open {rel(root, path)}")
    ssa.wait_for_computation()
    return path


def _find_asset(ssa, name: str | None):
    assets = list(ssa.get_project_assets())
    if name is None:
        selected = ssa.get_selected_asset()
        if selected is not None:
            return selected
        if assets:
            return assets[0]
        raise ValueError("project has no assets")
    matches = [item for item in assets if _get(item, "name") == name]
    if not matches:
        raise ValueError(
            f"Asset {name!r} not found; assets: "
            + ", ".join(sorted({_resource_name(item) for item in assets})[:64])
        )
    if len(matches) > 1:
        raise ValueError(f"Asset {name!r} is ambiguous; rename one of the duplicates")
    return matches[0]


def _save(ssa) -> None:
    if _BATCH["active"]:
        return
    try:
        target = Path(ssa.get_project_path())
    except Exception:  # noqa: BLE001 -- optional native call
        target = None
    before = target.stat().st_mtime_ns if target is not None and target.is_file() else None
    if not ssa.save_project():
        raise RuntimeError("Sampler did not save the project")
    if target is not None:
        if before is None:
            _wait_file(target)
        else:
            _wait_changed(target, before)


def _save_job_project(ssa, path: Path) -> None:
    before = path.stat().st_mtime_ns if path.is_file() else None
    ssa.save_project_as(str(path))
    if before is None:
        _wait_file(path)
    else:
        _wait_changed(path, before)


def _resource(kind: str, name: str, getter):
    found = [item for item in getter(name) if _resource_name(item) == name]
    if not found:
        available = sorted({_resource_name(item) for item in getter("")})[:64]
        raise ValueError(f"{kind} {name!r} not found; available: {', '.join(available)}")
    return found[0]






_LAYER_ACTIONS = (
    "set_parameters", "expose", "apply_preset", "set_channels", "set_blend_parameters",
    "remove_layer",
)



_SIBLINGS = (
    "operations_inspect.py",
    "operations_layers.py",
    "operations_export.py",
    "operations_jobs.py",
)
for _sibling in _SIBLINGS:
    _path = Path(__file__).with_name(_sibling)
    exec(compile(_path.read_text(encoding="utf-8"), _sibling, "exec"), globals())

_LAYER_CHECKS = {
    "set_parameters": _Preflight.set_parameters,
    "expose": _Preflight.expose,
    "apply_preset": _Preflight.apply_preset,
    "set_channels": _Preflight.set_channels,
    "set_blend_parameters": _Preflight.set_blend_parameters,
    "remove_layer": _Preflight.remove_layer,
}



def _create_project(ssa, root, args) -> dict:
    name = _name(args.get("name"), "name")
    started = time.monotonic()
    with new_output_directory(root, args.get("directory")) as directory:
        project = directory / f"{name}.ssa"
        ssa.create_project(name, str(project))
        if not list(ssa.get_project_assets()):
            ssa.create_asset(name, ssa.MaterialModel.asm,
                             ssa.PredefinedPreset.base_material, select_asset=True)
        ssa.save_project_as(str(project))
        _wait_file(project)
        ssa.wait_for_computation()
        manifest_path = receipts.write_manifest(
            directory, "sampler", "create_project", root, outputs=[project],
            parameters={"name": name}, seconds=time.monotonic() - started,
            version=_APP["version"],
        )
    return {
        "project": rel(root, project),
        "directory": rel(root, directory),
        "name": name,
        "assets": [_asset(item) for item in ssa.get_project_assets()],
        "manifest": rel(root, manifest_path),
    }


def _save_as(ssa, root, args) -> dict:
    source = _open(ssa, root, args.get("project"))
    if source is None:
        raise ValueError("project is required for action=save_as")
    name = _name(args.get("name") or source.stem, "name")
    started = time.monotonic()
    with new_output_directory(root, args.get("directory")) as directory:
        target = directory / f"{name}.ssa"
        ssa.save_project_as(str(target))
        _wait_file(target)
        manifest_path = receipts.write_manifest(
            directory, "sampler", "save_as", root, inputs=[source], outputs=[target],
            parameters={"name": name}, seconds=time.monotonic() - started,
            version=_APP["version"],
        )
    return {
        "source": rel(root, source),
        "project": rel(root, target),
        "directory": rel(root, directory),
        "manifest": rel(root, manifest_path),
    }


def _create_asset(ssa, root, args) -> dict:
    name = _name(args.get("name"), "name")
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=create")
    if any(_get(item, "name") == name for item in ssa.get_project_assets()):
        raise ValueError(f"Asset {name!r} already exists in the project")
    model_name = args.get("model") or "asm"
    if model_name not in ("asm", "openpbr"):
        raise ValueError("model must be asm or openpbr")
    model = getattr(ssa.MaterialModel, model_name)
    preset_name = args.get("preset")
    if preset_name is not None:
        preset_name = _resource_label(preset_name, "preset")
    if bool(args.get("empty", False)):
        if model_name != "asm" or preset_name is not None:
            raise ValueError("empty assets do not take model or preset")
        asset = ssa.create_asset(name, select_asset=True)
    elif preset_name is None:
        asset = ssa.create_asset(name, model, ssa.PredefinedPreset.base_material,
                                 select_asset=True)
    else:
        predefined = getattr(
            ssa.PredefinedPreset,
            preset_name.strip().lower().replace(" ", "_").replace("-", "_"),
            None,
        )
        if predefined is not None:
            asset = ssa.create_asset(name, model, predefined, select_asset=True)
        else:
            custom = ssa.get_preset(model, preset_name)
            if custom is None:
                raise ValueError(f"Preset {preset_name!r} not found")
            asset = ssa.create_asset(name, custom, select_asset=True)
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _asset(asset),
        "saved": True,
    }


def _delete_asset(ssa, root, args) -> dict:
    name = _name(args.get("asset"), "asset")
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=delete")
    asset = _find_asset(ssa, name)
    removed = bool(ssa.delete_asset(asset))
    if not removed:
        raise RuntimeError(f"Sampler did not delete asset {name!r}")
    ssa.wait_for_computation()
    _save(ssa)
    return {"project": rel(root, path), "deleted": name, "saved": True}


def _import_images(ssa, root, args) -> dict:
    names = _list(args.get("images"), "images")
    paths = [input_file(root, name, IMAGES) for name in names]
    option = args.get("import_option", "use_as_bitmap")
    if option not in IMPORT_OPTIONS:
        raise ValueError(f"import_option must be one of: {', '.join(IMPORT_OPTIONS)}")
    insert_above = bool(args.get("insert_above", False))
    position = _position(args.get("position", 0))
    asset_name = args.get("asset")
    asset_name = _name(asset_name, "asset") if asset_name else None
    project = _open(ssa, root, args.get("project"))
    if project is None:
        raise ValueError("project is required for action=import_images")
    asset = _find_asset(ssa, asset_name)
    layer = asset.import_images(
        [str(item) for item in paths], position, getattr(ssa.ImageImportOption, option),
        insert_above=insert_above,
    )
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, project),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _layer(layer),
        "images": [rel(root, item) for item in paths],
        "saved": True,
    }


def _import_textures(ssa, root, args) -> dict:
    images = args.get("images")
    if not isinstance(images, dict) or not images or len(images) > 64:
        raise ValueError("images must be a non-empty object with at most 64 usages")
    paths = {}
    for usage, name in images.items():
        if not isinstance(usage, str) or not USAGE.fullmatch(usage):
            raise ValueError(f"Invalid usage name: {usage}")
        paths[usage] = input_file(root, name, IMAGES)
    insert_above = bool(args.get("insert_above", True))
    position = _position(args.get("position", 0))
    asset_name = args.get("asset")
    asset_name = _name(asset_name, "asset") if asset_name else None
    project = _open(ssa, root, args.get("project"))
    if project is None:
        raise ValueError("project is required for action=import_textures")
    asset = _find_asset(ssa, asset_name)
    layer = asset.import_textures(
        {usage: str(path) for usage, path in paths.items()}, position,
        insert_above=insert_above,
    )
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, project),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _layer(layer),
        "images": {usage: rel(root, path) for usage, path in paths.items()},
        "saved": True,
    }


def _insert_filter(ssa, root, args) -> dict:
    name = _resource_label(args.get("filter"), "filter")
    insert_above = bool(args.get("insert_above", True))
    position = _position(args.get("position", 0))
    asset_name = args.get("asset")
    asset_name = _name(asset_name, "asset") if asset_name else None
    project = _open(ssa, root, args.get("project"))
    if project is None:
        raise ValueError("project is required for action=insert_filter")
    asset = _find_asset(ssa, asset_name)
    resource = _resource("Filter", name, ssa.get_filters)
    layer = asset.insert_filter(resource, position, insert_above=insert_above)
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, project),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _layer(layer),
        "saved": True,
    }


def _insert_material(ssa, root, args) -> dict:
    name = _resource_label(args.get("material"), "material")
    blend = args.get("blend_mode", "blend_normal")
    if blend not in BLEND_MODES:
        raise ValueError(f"blend_mode must be one of: {', '.join(BLEND_MODES)}")
    insert_above = bool(args.get("insert_above", True))
    position = _position(args.get("position", 0))
    asset_name = args.get("asset")
    asset_name = _name(asset_name, "asset") if asset_name else None
    project = _open(ssa, root, args.get("project"))
    if project is None:
        raise ValueError("project is required for action=insert_material")
    asset = _find_asset(ssa, asset_name)
    resource = _resource("Material", name, ssa.get_materials)
    layer = asset.insert_material(
        resource, position, getattr(ssa.BlendMode, blend), insert_above=insert_above
    )
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, project),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _layer(layer),
        "saved": True,
    }











def _set_metadata(ssa, root, args) -> dict:
    asset_name = _name(args.get("asset"), "asset")
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=set_metadata")
    asset = _find_asset(ssa, asset_name)
    metadata = _get(asset, "metadata")
    if metadata is None:
        raise RuntimeError("Sampler asset has no metadata object")
    author = args.get("author")
    category = args.get("category")
    description = args.get("description")
    tags = args.get("tags")
    physical = args.get("physical_size")
    custom = args.get("custom_metadata")
    if all(value is None for value in (author, category, description, tags, physical, custom)):
        raise ValueError("set_metadata needs at least one field")
    if author is not None:
        metadata.author = str(author)
    if category is not None:
        metadata.category = str(category)
    if description is not None:
        metadata.description = str(description)
    if tags is not None:
        if not isinstance(tags, list) or len(tags) > 64 or any(
            not isinstance(item, str) or len(item) > 64 for item in tags
        ):
            raise ValueError("tags must be a list of up to 64 short strings")
        metadata.tags = list(tags)
    if physical is not None:
        if (
            not isinstance(physical, (list, tuple))
            or len(physical) != 3
            or any(type(item) not in (int, float) or not math.isfinite(item)
                   for item in physical)
        ):
            raise ValueError("physical_size must be three finite numbers")
        metadata.physical_size = tuple(float(item) for item in physical)
    if custom is not None:
        if not isinstance(custom, dict) or len(custom) > 64:
            raise ValueError("custom_metadata must be an object with at most 64 entries")
        for key, value in custom.items():
            simple = (bool, int, float, str, type(None))
            if not isinstance(key, str) or not isinstance(value, simple):
                raise TypeError("custom_metadata keys and values must be simple JSON values")
        if _GROUP_KEY in custom:
            raise ValueError("custom_metadata contains a reserved key")
        existing_custom = dict(_get(metadata, "custom_metadata") or {})
        replacement = dict(custom)
        if _GROUP_KEY in existing_custom:
            replacement[_GROUP_KEY] = existing_custom[_GROUP_KEY]
        metadata.custom_metadata = replacement
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _jsonable(_get(asset, "name")),
        "metadata": _metadata(asset),
        "saved": True,
    }


def _channels(ssa, root, args, activate: bool) -> dict:
    asset_name = _name(args.get("asset"), "asset")
    channels = _list(args.get("channels"), "channels", 64)
    for item in channels:
        if not isinstance(item, str) or not USAGE.fullmatch(item):
            raise ValueError(f"Invalid channel name: {item}")
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for channel changes")
    asset = _find_asset(ssa, asset_name)
    method = _get(asset, "activate_channels" if activate else "deactivate_channels")
    if not callable(method):
        raise TypeError("Sampler asset does not support channel changes")
    method(channels)
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _jsonable(_get(asset, "name")),
        "channels": channels,
        "activated": activate,
        "saved": True,
    }





def _import_resource(ssa, root, args) -> dict:
    project = args.get("project")
    if project is not None:
        candidate = (root / project).resolve()
        if _CURRENT.get("path") != candidate:
            input_file(root, project, PROJECT)
    path = input_file(root, args.get("path"), RESOURCE_FILES)
    source_manifest = args.get("source_manifest")
    expected = args.get("expected_sha256")
    if expected is not None:
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
            raise ValueError("expected_sha256 must be 64 hexadecimal characters")
        expected = expected.lower()
    source, manifest_path = None, None
    if source_manifest is not None:
        manifest_path = input_file(root, source_manifest, {".json"})
        source = receipts.verify_file(receipts.load(manifest_path), root, path, "outputs")
    if expected is not None:
        actual = receipts.record(path, root)
        if actual["sha256"] != expected:
            raise ValueError("resource sha256 does not match expected_sha256")
        source = source or actual
    resources = ssa.import_resources(str(path))
    if source is not None and receipts.sha256_file(path) != source["sha256"]:
        # Sampler read the file after it was hashed; refuse rather than report it verified.
        raise ValueError(f"{rel(root, path)} changed while it was imported; nothing was saved")
    result = {
        "path": rel(root, path),
        "resources": [
            {"name": _resource_name(item), "label": _jsonable(_get(item, "label"))}
            for item in resources
        ],
    }
    if source_manifest is not None or expected is not None:
        result.update(verified=True, source=source)
        if manifest_path is not None:
            result["source_manifest"] = rel(root, manifest_path)
    return result










def execute_in_sampler(operation: str, arguments: dict, workspace_path: str,
                       version: str | None = None) -> dict:
    import substance_sampler as ssa

    if not isinstance(arguments, dict):
        raise TypeError("Parameters must be an object")
    _APP["version"] = version
    root = existing(workspace_path)
    actions = {
        "inspect_project": _inspect_project,
        "inspect_asset": _inspect_asset,
        "catalog": _catalog,
        "probe": _probe,
        "create_project": _create_project,
        "save_as": _save_as,
        "create_asset": _create_asset,
        "delete_asset": _delete_asset,
        "import_images": _import_images,
        "import_textures": _import_textures,
        "insert_filter": _insert_filter,
        "insert_material": _insert_material,
        "set_parameters": _set_parameters,
        "expose": _expose,
        "apply_preset": _apply_preset,
        "set_metadata": _set_metadata,
        "activate_channels": lambda ssa, root, args: _channels(ssa, root, args, True),
        "deactivate_channels": lambda ssa, root, args: _channels(ssa, root, args, False),
        "set_channels": _set_channels,
        "set_blend_parameters": _set_blend_parameters,
        "remove_layer": _remove_layer,
        "import_resource": _import_resource,
        "capture": _capture,
        "export": _export,
    }
    try:
        action = actions[operation]
    except KeyError:
        raise ValueError(f"Unknown operation: {operation}") from None
    return action(ssa, root, arguments)


def run(request: dict):
    """Answer one launch request: a preflight, a batch job or a single operation."""
    _APP["cooker"] = request.get("cooker")
    if "preflight" in request:
        return preflight_job(request["preflight"], request["workspace"], request["project"])
    if "job" in request:
        return execute_job(request["job"], request["workspace"], request.get("version"))
    return execute_in_sampler(request["operation"], request.get("arguments") or {},
                              request["workspace"], request.get("version"))
