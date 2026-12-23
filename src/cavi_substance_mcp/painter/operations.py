"""Trusted operations evaluated inside Painter's Python interpreter."""

import hashlib
import math
import os
import re
import secrets
import struct
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

try:
    receipts  # noqa: B018 -- the payload bundle defines it before this source runs
except NameError:  # imported on the host (tests, simulator setup)
    from .. import receipts

try:
    native_brush  # noqa: B018 -- bundled before operations in Painter
except NameError:
    from . import native_brush

try:
    workspace_paths  # noqa: B018 -- bundled before operations in Painter
except NameError:
    from ..core import workspace as workspace_paths

# Bump when Lease state or methods change. The version is part of the attribute name, so a
# payload never reuses an object built from other code; a lease held under an older version
# is not carried over and has to be claimed again.
LEASE_VERSION = 3
LEASE_ATTR = f"_cavi_mcp_lease_v{LEASE_VERSION}"
BREAK_IDLE_SECONDS = 300
READ_ONLY = frozenset({"status", "texture_sets", "layer_stack", "export_presets", "shelf",
                       "bake_settings", "bake_status", "parameters"})
NORMAL_MAP_FORMATS = ("OpenGL", "DirectX")
# v2 adds the stop handle and lost-end-event bookkeeping, which older callbacks never set.
BAKE_ATTR = "_cavi_mcp_bake_v2"
# Idle time after which a bake whose end event never arrived is considered finished.
BAKE_GRACE_SECONDS = 15.0
RELOAD_ATTR = "_cavi_mcp_reload_v1"
CREATED_ATTR = "_cavi_mcp_created_v1"
MESH_EXTENSIONS = {".fbx", ".obj", ".gltf", ".glb"}
HIGH_POLY_EXTENSIONS = {".fbx", ".obj", ".dae", ".ply", ".usd", ".usda", ".usdc", ".usdz",
                        ".gltf", ".glb"}
CHANNELS = {"base_color": "BaseColor", "roughness": "Roughness", "metallic": "Metallic",
            "normal": "Normal", "height": "Height", "emissive": "Emissive", "opacity": "Opacity",
            "ao": "AO", **{f"user{i}": f"User{i}" for i in range(8)}}
BAKE_MAPS = {"normal": "Normal", "world_space_normal": "WorldSpaceNormal", "id": "ID",
             "ao": "AO", "curvature": "Curvature", "position": "Position",
             "thickness": "Thickness", "height": "Height", "opacity": "Opacity",
             "bent_normals": "BentNormals"}
SHELF_USAGES = {"smart_material": "SMART_MATERIAL", "smart_mask": "SMART_MASK",
                "material": "BASE_MATERIAL", "generator": "GENERATOR", "texture": "TEXTURE",
                "environment": "ENVIRONMENT", "brush": "BRUSH", "filter": "FILTER",
                "color_lut": "COLOR_LUT"}
MESH_FORMATS = ("fbx", "obj", "gltf", "usd", "dae", "ply")
EFFECTS = ("levels", "filter", "anchor_point", "color_selection", "compare_mask")
MASK_ONLY = {"smart_mask", "generator", "color_selection", "compare_mask"}
EFFECT_KEYS = {
    "levels": {"input_min", "input_max", "gamma", "output_min", "output_max", "clamp"},
    "color_selection": {"colors", "tolerance", "hardness", "output_value", "background"},
    "compare_mask": {"left_operand", "right_operand", "operation", "constant", "tolerance",
                     "hardness"},
}
# parameters key -> (params field, layerstack enum)
EFFECT_ENUMS = {"background": ("background_color", "ColorSelectionBackgroundColor"),
                "left_operand": ("left_operand", "CompareMaskEffectOperand"),
                "right_operand": ("right_operand", "CompareMaskEffectOperand"),
                "operation": ("operation", "CompareMaskEffectOperation")}
PROJECTION_MODES = ("UV", "Triplanar", "Planar")
FILTERING_MODES = ("BilinearHQ", "BilinearSharp", "Nearest")
UV_WRAP_MODES = ("RepeatNone", "RepeatHorizontally", "RepeatVertically", "Repeat")
SHAPE_CROP_MODES = ("CroppedToShape", "ExtendsOutsideShape")
SCALE_MODES = ("Factors", "CustomPhysicalSize")
PROJECTION_FIELDS = {
    "UV": {"filtering_mode", "uv_wrapping_mode", "uv_transformation"},
    "Triplanar": {"filtering_mode", "shape_crop_mode", "hardness", "uv_transformation",
                  "projection_3d"},
    "Planar": {"filtering_mode", "uv_wrapping_mode", "shape_crop_mode", "uv_transformation",
               "projection_3d"},
}
SYMMETRY_MODES = ("Mirror", "Radial")
SYMMETRY_AXES = ("X", "Y", "Z")
SYMMETRY_3D = {"Triplanar", "Planar"}
MIRROR_SYMMETRY_FIELDS = {"axis", "flip_u", "flip_v", "axis_position"}
RADIAL_SYMMETRY_FIELDS = MIRROR_SYMMETRY_FIELDS | {"count", "angle_span"}
UV_TRANSFORM_FIELDS = {"scale_mode", "scale", "rotation", "offset"}
ANTIALIASING = ("none", "2x2", "4x4", "8x8")
MAX_DEPTH = 8
SBSAR_LIMIT = 512 * 1024 * 1024
MAX_NODES = 512
# Painter export JSON: srcMapType documentMap/meshMap/virtualMap names; True = color source.
DOCUMENT_MAPS = {
    "basecolor": ("baseColor", True), "height": ("height", False),
    "specular": ("specular", True), "opacity": ("opacity", False),
    "emissive": ("emissive", True), "displacement": ("displacement", False),
    "glossiness": ("glossiness", False), "roughness": ("roughness", False),
    "anisotropylevel": ("anisotropylevel", False), "anisotropyangle": ("anisotropyangle", False),
    "transmissive": ("transmissive", False), "scattering": ("scattering", False),
    "reflection": ("reflection", False), "ior": ("ior", False), "metallic": ("metallic", False),
    "normal": ("normal", True), "ambientocclusion": ("ambientOcclusion", False),
    "diffuse": ("diffuse", True), "specularlevel": ("specularlevel", False),
    "blendingmask": ("blendingmask", False),
    **{f"user{i}": (f"user{i}", False) for i in range(8)},
}
MESH_MAPS = {"ambient_occlusion": False, "curvature": False, "thickness": False, "id": True,
             "position": True, "world_space_normals": True, "normal_base": True,
             "bent_normals": True}
VIRTUAL_MAPS = {"normal_opengl": ("Normal_OpenGL", True),
                "normal_directx": ("Normal_DirectX", True),
                "ao_mixed": ("AO_Mixed", False)}
EXPORT_FORMATS = {"png": ("8", "16"), "tga": ("8",), "tiff": ("8", "16", "32f"),
                  "exr": ("16f", "32f"), "jpeg": ("8",)}
PADDING = ("infinite", "passthrough", "transparent", "color", "diffusion")
DILATED_PADDING = ("transparent", "color", "diffusion")
NAME_TOKENS = {"$textureSet", "$mesh", "$project", "$udim", "$sceneMaterial", "$colorSpace",
               "$uvTileName"}
CUSTOM_PRESET = "cavi_maps"


class Lease:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.token = None
        self.owner = None
        self.project = None
        self.expires = 0.0
        self.touched = 0.0

    def clear(self):
        self.token, self.owner, self.project, self.expires = None, None, None, 0.0

    def active(self):
        return self.token is not None and self.clock() < self.expires

    def status(self, project):
        now = self.clock()
        return {
            "active": self.active(),
            "owner": self.owner,
            "project_id": project,
            "claimed_project_id": self.project,
            "expires_in": max(0.0, self.expires - now),
            "idle_seconds": max(0.0, now - self.touched) if self.token else 0.0,
        }

    def matches(self, token):
        # Compare bytes: compare_digest raises TypeError on non-ASCII str.
        return (isinstance(token, str) and self.token is not None
                and secrets.compare_digest(token.encode("utf-8", "surrogatepass"),
                                           self.token.encode()))

    def require(self, token, project):
        if not self.matches(token):
            raise RuntimeError("A valid lease_id is required; inspect and claim the session")
        if self.clock() >= self.expires:
            raise RuntimeError("The edit lease expired; inspect and claim the session again")
        if project != self.project:
            raise RuntimeError("The project changed; release the lease and inspect before claiming")

    def control(self, params, project):
        with self.lock:
            project = project() if callable(project) else project
            action = params.get("action")
            if action == "inspect":
                return self.status(project)
            if action == "release":
                if not self.matches(params.get("lease_id")):
                    raise RuntimeError("A matching lease_id is required to release ownership")
                self.clear()
                return self.status(project)
            if action == "break":
                if params.get("expected_project") != project:
                    raise RuntimeError("The inspected project changed; inspect the session again")
                if not self.active():
                    raise RuntimeError("No active lease to break; claim the session instead")
                idle = self.clock() - self.touched
                if idle < BREAK_IDLE_SECONDS:
                    raise RuntimeError(
                        f"Lease of {self.owner} was used {idle:.0f} s ago; "
                        f"break requires {BREAK_IDLE_SECONDS} s idle"
                    )
                previous = self.owner
                self.clear()
                return {**self.status(project), "previous_owner": previous}
            if action not in {"claim", "renew"}:
                raise ValueError("Unknown session action")
            ttl = params.get("ttl_seconds", 600)
            if type(ttl) is not int or not 30 <= ttl <= 3600:
                raise ValueError("Lease duration must be an integer from 30 to 3600 seconds")
            if action == "renew":
                self.require(params.get("lease_id"), project)
            else:
                owner = params.get("owner")
                if not isinstance(owner, str) or not owner.strip() or len(owner) > 128:
                    raise ValueError("Owner must be a nonempty label of at most 128 characters")
                if params.get("expected_project") != project:
                    raise RuntimeError("The inspected project changed; inspect the session again")
                if self.active():
                    raise RuntimeError(f"Application is owned by {self.owner}; wait for release")
                self.token, self.owner, self.project = secrets.token_urlsafe(32), owner, project
            now = self.clock()
            self.expires, self.touched = now + ttl, now
            result = self.status(project)
            if action == "claim":
                result["lease_id"] = self.token
            return result

    @contextmanager
    def edit(self, token, identity):
        with self.lock:
            self.require(token, identity())
            self.touched = self.clock()
            try:
                yield
                # Owned saves and project transitions may change the project identity.
                self.project = identity()
            finally:
                self.touched = self.clock()


def shared_lease(module):
    """The one Lease of this Painter process, shared by every payload of this version."""
    registry = vars(module)
    with registry.setdefault("_cavi_mcp_lease_lock", threading.RLock()):
        lease = registry.get(LEASE_ATTR)
        if lease is None:
            lease = registry[LEASE_ATTR] = Lease()
        return lease


def required(params, key, kind=str):
    if key not in params:
        raise ValueError(f"Missing required parameter: {key}")
    value = params[key]
    if kind is not None and not isinstance(value, kind):
        raise ValueError(f"Parameter {key} has the wrong type")
    return value


def unit_value(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("Channel values must be finite numbers between 0 and 1")
    return float(value)


TEXTURE_KINDS = {".png": "PNG", ".exr": "EXR", ".tif": "TIFF", ".tiff": "TIFF"}
TEXTURE_LIMIT = 1024 ** 3


def color_texture(workspace, name, folder):
    """Copy a PNG, EXR or TIFF into folder; return its receipt, the copy and whether it is float."""
    path = workspace_paths.input_file(workspace, name, set(TEXTURE_KINDS))
    kind = TEXTURE_KINDS[path.suffix.lower()]
    copy = folder / ("color" + path.suffix.lower())
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as source, copy.open("xb") as target:
        while chunk := source.read(1 << 20):
            size += len(chunk)
            if size > TEXTURE_LIMIT:
                raise ValueError(f"{kind} exceeds 1 GiB")
            digest.update(chunk)
            target.write(chunk)
    # Read the private copy so the header matches the bytes Painter imports.
    with copy.open("rb") as stream:
        try:
            width, height, linear = image_header(stream, kind)
        except (KeyError, IndexError, ValueError, struct.error):
            raise ValueError(f"Expected a {kind} color texture") from None
    if not 1 <= width <= 8192 or not 1 <= height <= 8192:
        raise ValueError(f"{kind} dimensions must be 1 to 8192 pixels")
    return ({"path": str(path), "width": width, "height": height,
             "sha256": digest.hexdigest()}, copy, linear)


def image_header(stream, kind):
    """Width, height and float samples from a PNG IHDR, EXR dataWindow or TIFF first IFD."""
    head = stream.read(1 << 16)
    if kind == "PNG" and head[:16] == b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR":
        return (*struct.unpack(">II", head[16:24]), False)
    if kind == "EXR" and head[:4] == b"\x76\x2f\x31\x01":
        at = 8
        while head[at]:
            name_end = head.index(b"\0", at)
            value = head.index(b"\0", name_end + 1) + 5
            size = struct.unpack_from("<i", head, value - 4)[0]
            if head[at:name_end] == b"dataWindow" and size == 16:
                x0, y0, x1, y1 = struct.unpack_from("<4i", head, value)
                return x1 - x0 + 1, y1 - y0 + 1, True
            at = value + size
    if kind == "TIFF" and head[:4] in (b"II*\0", b"MM\0*"):
        order = "<" if head[:2] == b"II" else ">"
        stream.seek(struct.unpack_from(order + "I", head, 4)[0])
        tags = {}
        for _ in range(min(struct.unpack(order + "H", stream.read(2))[0], 1024)):
            tag, field, _count, value = struct.unpack(order + "HHI4s", stream.read(12))
            tags[tag] = struct.unpack_from(order + ("H" if field == 3 else "I"), value)[0]
        # 256 ImageWidth, 257 ImageLength, 339 SampleFormat (3 = IEEE float).
        return tags[256], tags[257], tags.get(339) == 3
    raise ValueError(kind)


@contextmanager
def new_output_directory(folder):
    """Create `folder` for one operation's output; remove it again if the operation fails.

    A directory that already existed (FileExistsError) is never touched. One that holds a
    receipt manifest is a completed output and is kept. If removal fails, the leftovers are
    named in the error.
    """
    folder.mkdir(mode=0o700)
    try:
        yield folder
    except BaseException as exc:
        if (folder / receipts.MANIFEST).exists():
            raise
        left = workspace_paths.remove_tree(folder)
        if not isinstance(exc, Exception):
            raise
        note = (f"could not remove the incomplete output: {', '.join(left)}" if left
                else "incomplete output directory removed")
        reason = str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {exc}"
        raise RuntimeError(f"{reason}; {note}") from exc


def texture_resolution(value):
    if value is None:
        return None
    if type(value) is not int or value < 256 or value > 8192 or value & (value - 1):
        raise ValueError("default_texture_resolution must be a power of two from 256 to 8192")
    return value


def power_of_two(value, name, low=256, high=8192):
    if type(value) is not int or not low <= value <= high or value & (value - 1):
        raise ValueError(f"{name} must be a power of two from {low} to {high}")
    return value.bit_length() - 1


def flag(params, key, default):
    value = params.get(key, default)
    if type(value) is not bool:
        raise ValueError(f"{key} must be a boolean")
    return value


def names_list(params, key, limit=64):
    value = params.get(key)
    if value is None:
        return None
    if (not isinstance(value, list) or not 1 <= len(value) <= limit
            or any(not isinstance(item, str) or not item for item in value)
            or len(set(value)) != len(value)):
        raise ValueError(f"{key} must be a list of 1 to {limit} unique nonempty strings")
    return value


def plain(value):
    if value is None or type(value) in (bool, int, float, str):
        return value
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return str(value)


def shared(module, name):
    registry = vars(module)
    with registry.setdefault("_cavi_mcp_lease_lock", threading.RLock()):
        return registry.setdefault(name, {})


def file_url(path):
    try:
        from PySide6.QtCore import QUrl
    except ImportError:
        return path.as_uri()
    return QUrl.fromLocalFile(str(path)).toString()


def remember(module, params, uids):
    created = shared(module, CREATED_ATTR)
    key = hashlib.sha256(str(params.get("lease_id")).encode()).hexdigest()
    if created.get("lease") != key:
        created.clear()
        created.update(lease=key, uids=set())
    created["uids"].update(uids)


def created_by_lease(module, params, uid):
    created = shared(module, CREATED_ATTR)
    key = hashlib.sha256(str(params.get("lease_id")).encode()).hexdigest()
    return created.get("lease") == key and uid in created.get("uids", ())


def forget(module, uids):
    """Drop uids of deleted nodes from the lease's created set."""
    created = shared(module, CREATED_ATTR)
    if "uids" in created:
        created["uids"].difference_update(uids)


def subtree(layerstack, node):
    """The node and everything deleting it would remove: sub-layers, effects, mask effects."""
    found, pending = [], [node]
    while pending and len(found) <= MAX_NODES:
        item = pending.pop()
        found.append(item)
        if isinstance(item, layerstack.GroupLayerNode):
            pending.extend(item.sub_layers())
        if isinstance(item, layerstack.LayerNode):
            pending.extend(item.content_effects())
            if item.has_mask():
                pending.extend(item.mask_effects())
    return found





def execute(operation: str, params: dict, workspace: str) -> dict:
    try:
        return {"ok": True, "result": dispatch(operation, params, workspace)}
    except Exception as exc:  # noqa: BLE001 -- envelope boundary
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def dispatch(operation: str, params: dict, workspace: str) -> dict:
    import substance_painter
    from substance_painter import project

    if not isinstance(params, dict):
        raise TypeError("Parameters must be an object")
    session = shared_lease(substance_painter)

    def identity():
        value = (os.getpid(), str(project.get_uuid()) if project.is_open() else None,
                 project.file_path() if project.is_open() else None)
        return hashlib.sha256(repr(value).encode()).hexdigest()

    if operation == "session_control":
        return session.control(params, identity)
    if operation in READ_ONLY or (
        operation == "export_textures" and flag(params, "dry_run", True)
    ):
        return _execute(operation, params, workspace)
    with session.edit(params.get("lease_id"), identity):
        if operation != "brush":
            native_brush.invalidate(substance_painter)
        return _execute(operation, params, workspace)








def assign_mesh_maps(texture_set, maps, root):
    """Import workspace images (e.g. Designer bakes) and bind them as mesh maps, all or none."""
    from substance_painter import resource, textureset

    folder = Path(tempfile.mkdtemp(prefix=".cavi-meshmap-", dir=root()))
    imported, previous = [], {}
    try:
        try:
            for label, name in maps.items():
                (folder / label).mkdir()
                copy = color_texture(root(), name, folder / label)[1]
                imported.append((label, resource.import_project_resource(
                    str(copy), resource.Usage.TEXTURE, name=f"cavi_{label}_{uuid.uuid4().hex}"
                ).identifier()))
        finally:
            left = workspace_paths.remove_tree(folder)
        for label, identifier in imported:
            usage = getattr(textureset.MeshMapUsage, BAKE_MAPS[label])
            old = texture_set.get_mesh_map_resource(usage)
            texture_set.set_mesh_map_resource(usage, identifier)
            previous[usage] = old
    except Exception as exc:
        restored = "previous mesh maps restored"
        for usage, old in reversed(previous.items()):
            try:
                texture_set.set_mesh_map_resource(usage, old)
            except Exception as restore_error:  # noqa: BLE001 -- report native partial effects
                restored = f"restoring {usage.name} failed ({restore_error}); inspect mesh maps"
        kept = ", ".join(identifier.url() for _, identifier in imported)
        raise RuntimeError(
            f"Mesh maps failed ({type(exc).__name__}: {exc}); {restored}"
            + (f"; imported resources {kept} kept (no Painter API removes them)" if kept else "")
            + (f"; could not remove {', '.join(left)}" if left else "")) from exc











def replace_resources(resource, pairs):
    """Swap resources project-wide in one native operation; nothing changes on error."""
    if not pairs:
        return
    result = resource.replace_project_resources(pairs)
    if result.status != resource.UpdateProjectStatus.SUCCESS:
        raise RuntimeError("Nothing replaced: " + "; ".join(
            f"{error.old_resource_id.url()}: {', '.join(error.details)}"
            for error in result.errors))



DISPLAY_SETTERS = {"environment": "set_environment_resource",
                   "color_lut": "set_color_lut_resource", "tone_mapping": "set_tone_mapping"}


def display_state(display):
    try:
        tone = display.get_tone_mapping()
    except RuntimeError:  # color-managed projects have no tone mapping
        tone = None
    return {"environment": display.get_environment_resource(),
            "color_lut": display.get_color_lut_resource(), "tone_mapping": tone}




_SIBLINGS = (
    "operations_project.py",
    "operations_export.py",
    "operations_layers.py",
    "operations_bake.py",
)
if __package__:
    for _sibling in _SIBLINGS:
        _path = Path(__file__).with_name(_sibling)
        exec(compile(_path.read_text(encoding="utf-8"), _sibling, "exec"), globals())

# Operations that run in any Painter state, and those that need an open, idle project.
_ANY_STATE = {
    "status": _status,
    "bake_status": lambda op, params, ws, root: _bake_status(__import__("substance_painter")),
    "bake_cancel": _cancel_bake,
    "shelf": lambda op, params, ws, root: _shelf(params),
    "open_project": _open_or_create,
    "create_project": _open_or_create,
    "close_project": _close,
}
_OPEN_AND_IDLE = {
    "brush": lambda op, params, ws, root: _brush(params, root),
    "layer_stack": lambda op, params, ws, root: _layers(op, params, root),
    "create_fill_layer": lambda op, params, ws, root: _layers(op, params, root),
    "create_texture_fill": lambda op, params, ws, root: _layers(op, params, root),
    "layer_edit": lambda op, params, ws, root: _layer_edit(params, root),
    "bake": lambda op, params, ws, root: _bake(params, root),
    "bake_settings": lambda op, params, ws, root: _bake_settings(params),
    "parameters": lambda op, params, ws, root: _parameters(params),
    "capture": lambda op, params, ws, root: _capture(params, root),
    "reload_mesh": _reload_mesh,
    "texture_sets": _texture_sets,
    "texture_set_settings": _texture_set_settings,
    "initialize_channels": _initialize_channels,
    "export_presets": _export_presets,
    "save": _save,
    "save_copy": _save_copy,
    "save_as": _save_as,
    "save_template": _save_template,
    "export_mesh": _export_mesh,
    "update_resources": _update_resources,
    "display": _display,
    "export_textures": lambda op, params, ws, root: _export(params, root),
}


def _execute(operation: str, params: dict, workspace: str) -> dict:
    import substance_painter
    from substance_painter import project

    def root():
        return Path(workspace).resolve(strict=True)

    handler = _ANY_STATE.get(operation)
    if handler is None:
        if baking_now(substance_painter, project):
            raise RuntimeError("Painter is baking and not idle; poll bake action=status")
        if not project.is_open() or project.is_busy():
            raise RuntimeError("Painter must have an open project and be idle")
        handler = _OPEN_AND_IDLE.get(operation)
        if handler is None:
            raise ValueError(f"Unknown operation: {operation}")
    return handler(operation, params, workspace, root)


def texture_sets_named(textureset, names):
    known = {item.name(): item for item in textureset.all_texture_sets()}
    if names is None:
        return list(known.values())
    missing = [name for name in names if name not in known]
    if missing:
        raise ValueError(f"Texture Set not found: {', '.join(missing)}")
    return [known[name] for name in names]






def snapshot_sbsar(path: Path, folder: Path | None = None):
    """Read an .sbsar exactly once: enforce the size cap, hash it, optionally copy it.

    Returns (sha256, size, copy path or None). Whatever is hashed here is what a caller
    importing the copy gets, however the original changes afterwards.
    """
    digest, size, copy = hashlib.sha256(), 0, None
    with path.open("rb") as source:
        target = None
        if folder is not None:
            copy = Path(folder) / "source.sbsar"
            target = copy.open("xb")
        try:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > SBSAR_LIMIT:
                    raise ValueError("sbsar exceeds 512 MiB")
                digest.update(chunk)
                if target is not None:
                    target.write(chunk)
        finally:
            if target is not None:
                target.close()
    return digest.hexdigest(), size, copy


def _sbsar_entry(path: Path, root: Path, folder: Path | None = None):
    digest, size, copy = snapshot_sbsar(path, folder)
    relative = Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    return {"path": relative, "size": size, "sha256": digest}, copy


def _receipt_source(path: Path, root: Path, manifest_name, expected,
                    entry=None) -> tuple[dict, Path | None]:
    if expected is not None:
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
            raise ValueError("expected_sha256 must be 64 hexadecimal characters")
        expected = expected.lower()
    manifest_path = None
    if manifest_name is not None:
        manifest_path = workspace_paths.input_file(root, manifest_name, {".json"})
    if entry is None:
        entry, _ = _sbsar_entry(path, root)
    if expected is not None and entry["sha256"] != expected:
        raise ValueError("sbsar sha256 does not match expected_sha256")
    if manifest_path is not None:
        try:
            manifest = receipts.load(manifest_path)
        except ValueError as exc:
            raise ValueError(f"source_manifest is unreadable: {exc}") from exc
        try:
            found = receipts.find(manifest, root, path)
        except ValueError:
            raise ValueError(f"{path.name} is not an output of source_manifest") from None
        if found.get("size") != entry["size"] or found.get("sha256") != entry["sha256"]:
            raise ValueError(f"{path.name} does not match source_manifest")
    return entry, manifest_path


def _receipt_provenance(manifest_name, file_name, root: Path) -> list[dict]:
    if (manifest_name is None) != (file_name is None):
        raise ValueError("source_manifest and source_file must be provided together")
    if manifest_name is None:
        return []
    source = workspace_paths.input_file(root, file_name, {".sbsar"})
    entry, manifest_path = _receipt_source(source, root, manifest_name, None)
    return [{"manifest": receipts.record(manifest_path, root), "file": entry}]


def _painter_version():
    try:
        import substance_painter

        return getattr(substance_painter, "__version__", None)
    except Exception:  # noqa: BLE001 -- optional native attribute
        return None



def _shelf(params):
    from substance_painter import resource

    query = params.get("query", "")
    if not isinstance(query, str) or len(query) > 128:
        raise ValueError("query must be a string of at most 128 characters")
    usage = params.get("usage")
    if usage is not None and usage not in SHELF_USAGES:
        raise ValueError(f"usage must be one of {', '.join(SHELF_USAGES)}")
    limit = params.get("limit", 50)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    wanted = None if usage is None else getattr(resource.Usage, SHELF_USAGES[usage])
    labels = {getattr(resource.Usage, name): label for label, name in SHELF_USAGES.items()}
    found, truncated = [], False
    for item in resource.search(query):
        usages = item.usages()
        if wanted is not None and wanted not in usages:
            continue
        if len(found) == limit:
            truncated = True
            break
        found.append({"name": item.gui_name(), "url": item.identifier().url(),
                      "usages": [labels.get(u, u.name.lower()) for u in usages],
                      "type": item.type().name.lower(), "category": item.category()})
    return {"resources": found, "truncated": truncated}


def find_resource(resource, spec, usage):
    wanted = getattr(resource.Usage, SHELF_USAGES[usage])
    if not isinstance(spec, str) or not spec.strip() or len(spec) > 256:
        raise ValueError(f"resource must name a {usage} or give its resource:// URL")
    if spec.startswith("resource://"):
        found = resource.Resource.retrieve(resource.ResourceID.from_url(spec))
        if not found:
            raise ValueError(f"Resource not found: {spec}")
        item = found[0]
    else:
        matches = {}
        for item in resource.search(spec):
            rid = item.identifier()
            if spec in (item.gui_name(), rid.name) and wanted in item.usages():
                matches.setdefault((rid.context, rid.name), item)
        if not matches:
            raise ValueError(f"No {usage} named {spec}; use inspect action=shelf")
        if len(matches) > 1:
            urls = [item.identifier().url() for item in list(matches.values())[:5]]
            raise ValueError(f"Ambiguous {usage} name; pass one URL: {', '.join(urls)}")
        item = next(iter(matches.values()))
    if wanted not in item.usages():
        raise ValueError(f"Resource is not a {usage}")
    return item


def check_parameters(values):
    if values is None:
        return {}
    if not isinstance(values, dict) or len(values) > 64:
        raise ValueError("parameters must be an object with at most 64 entries")
    converted = {}
    for key, value in values.items():
        if type(value) is bool:
            value = int(value)
        elif isinstance(value, list):
            if not 1 <= len(value) <= 4 or any(
                    type(x) not in (int, float) or not math.isfinite(x) for x in value):
                raise ValueError(f"Parameter {key} lists must hold 1 to 4 finite numbers")
            value = tuple(value)
        elif type(value) is float and not math.isfinite(value):
            raise ValueError(f"Parameter {key} must be finite")
        elif type(value) not in (int, float, str):
            raise ValueError(f"Parameter {key} has an unsupported type")
        converted[key] = value
    return converted


def apply_parameters(source, values):
    if not values:
        return []
    properties = source.get_properties()
    for key in values:
        if key not in properties:
            raise ValueError(f"Unknown parameter {key}; available: "
                             f"{', '.join(sorted(properties)[:30])}")
        if properties[key].widget_type() == "Color":
            raise ValueError(f"Color parameter {key} is not supported")
    source.set_parameters(values)
    return sorted(values)


def node_by_uid(layerstack, uid, texture_set, label="uid"):
    if type(uid) is not int:
        raise ValueError(f"{label} must be an integer")
    try:
        node = layerstack.get_node_by_uid(uid)
    except ValueError as exc:
        raise ValueError(f"No layer stack node with {label} {uid}") from exc
    if node.get_texture_set().name() != texture_set:
        raise ValueError(f"Node {uid} belongs to another Texture Set")
    return node


def insert_position(layerstack, stack, params):
    texture_set = params["texture_set"]
    parent, above = params.get("parent_uid"), params.get("above_uid")
    if parent is not None and above is not None:
        raise ValueError("Use parent_uid or above_uid, not both")
    if parent is not None:
        node = node_by_uid(layerstack, parent, texture_set, "parent_uid")
        if not isinstance(node, layerstack.GroupLayerNode):
            raise ValueError("parent_uid must be a group layer")
        return (layerstack.InsertPosition.inside_node(node, layerstack.NodeStack.Substack),
                node.sub_layers())
    if above is not None:
        node = node_by_uid(layerstack, above, texture_set, "above_uid")
        if not isinstance(node, layerstack.LayerNode):
            raise ValueError("above_uid must be a layer, not an effect")
        owner = node.get_parent()
        return (layerstack.InsertPosition.above_node(node),
                owner.sub_layers() if owner is not None else layerstack.get_root_layer_nodes(stack))
    return (layerstack.InsertPosition.from_textureset_stack(stack),
            layerstack.get_root_layer_nodes(stack))


def new_name(params, siblings):
    name = required(params, "name")
    if not name.strip() or len(name) > 63:
        raise ValueError("Layer name must be nonempty and at most 63 characters")
    if any(node.get_name() == name for node in siblings):
        raise ValueError("A layer with this name already exists at that position")
    return name


def channel_type(textureset, stack, label):
    if label not in CHANNELS:
        raise ValueError(f"Unknown channel {label}; use {', '.join(CHANNELS)}")
    channel = getattr(textureset.ChannelType, CHANNELS[label])
    if channel not in stack.all_channels():
        raise ValueError(f"Texture Set has no {label} channel; add it in Painter first")
    return channel


def channel_label(channel):
    from substance_painter import textureset

    # ChannelType aliases: Roughness is SpecularRoughness, Metallic is BaseMetalness.
    for label, name in CHANNELS.items():
        if channel == getattr(textureset.ChannelType, name):
            return label
    return channel.name


def uniform_color(colormanagement, stack, channel, value):
    if isinstance(value, (list, tuple)):
        if len(value) != 3:
            raise ValueError("Color values must contain three values between 0 and 1")
        rgb = [unit_value(item) for item in value]
    else:
        rgb = [unit_value(value)] * 3
    srgb = stack.all_channels()[channel].format().name.startswith("sRGB")
    generic = colormanagement.GenericColorSpace
    space = generic.sRGB if srgb else generic.Raw
    return colormanagement.Color(*rgb, space)


def discard(layerstack, nodes, title):
    if not nodes:
        return "no node created"
    try:
        with layerstack.ScopedModification(title):
            for node in nodes:
                layerstack.delete_node(node)
        return "new nodes removed"
    except Exception as exc:  # noqa: BLE001 -- report native partial effects
        return f"cleanup failed ({exc}); inspect the layer stack"


def readable(read):
    try:
        return read()
    except Exception:  # noqa: BLE001 -- one unreadable field must not hide the tree
        return None


def describe(node, context, depth):
    layerstack, source = context["layerstack"], context["source"]
    context["count"] += 1
    item = {"uid": node.uid(), "name": node.get_name(), "type": type(node).__name__,
            "visible": node.is_visible()}
    if node.has_blending():
        if node.is_in_mask_stack():
            item["blend_mode"] = readable(lambda: node.get_blending_mode().name)
            item["opacity"] = readable(node.get_opacity)
        else:
            item["blending"] = {
                label: {"mode": readable(lambda c=channel: node.get_blending_mode(c).name),
                        "opacity": readable(lambda c=channel: node.get_opacity(c))}
                for label, channel in context["channels"]}
    if isinstance(node, (layerstack.FillLayerNode, layerstack.FillEffectNode)):
        item["projection_mode"] = readable(lambda: node.get_projection_mode().name)
        mode = node.source_mode
        item["source_mode"] = getattr(mode, "name", None)
        if mode == source.SourceMode.Split:
            item["channels"] = {}
            active = node.active_channels
            for label, channel in context["channels"]:
                if channel not in active:
                    continue
                value = readable(lambda c=channel: node.get_source(c))
                description = {"type": type(value).__name__}
                if isinstance(value, source.SourceBitmap):
                    description.update(resource_url=value.resource_id.url(),
                                       color_space=str(value.get_color_space()))
                elif isinstance(value, source.SourceUniformColor):
                    color = value.get_color()
                    description.update(value=list(color.value_raw),
                                       color_space=str(color.color_space))
                item["channels"][label] = description
        elif mode == source.SourceMode.Material:
            material = node.get_material_source()
            item["material_url"] = (material.resource_id.url()
                                    if isinstance(material, source.SourceSubstance) else None)
    if isinstance(node, layerstack.GeneratorEffectNode):
        generator = node.get_source()
        item["resource_url"] = generator.resource_id.url() if generator is not None else None
    if isinstance(node, layerstack.LayerNode):
        if node.has_mask():
            item["mask"] = {"background": node.get_mask_background().name,
                            "enabled": node.is_mask_enabled(),
                            "effects": walk(node.mask_effects(), context, depth + 1)}
        effects = node.content_effects()
        if effects:
            item["effects"] = walk(effects, context, depth + 1)
    if isinstance(node, layerstack.GroupLayerNode):
        item["layers"] = walk(node.sub_layers(), context, depth + 1)
    return item


def walk(nodes, context, depth):
    if depth > MAX_DEPTH and nodes:
        context["truncated"] = True
        return []
    items = []
    for node in nodes:
        if context["count"] >= MAX_NODES:
            context["truncated"] = True
            break
        items.append(describe(node, context, depth))
    return items








































def _plain_parameter(value):
    if hasattr(value, "value_raw"):
        raw = value.value_raw
        return list(raw) if isinstance(raw, (list, tuple)) else raw
    if isinstance(value, (list, tuple)):
        return [_plain_parameter(item) for item in value]
    if type(value) in (str, int, float, bool) or value is None:
        return value
    return str(value)


def _parameter_rows(source):
    properties = source.get_properties() if hasattr(source, "get_properties") else {}
    values = source.get_parameters() if hasattr(source, "get_parameters") else {}
    rows = []
    for name in sorted(set(properties) | set(values)):
        prop = properties.get(name)
        widget = None
        if prop is not None and hasattr(prop, "widget_type"):
            widget = prop.widget_type()
        rows.append({
            "name": name,
            "value": _plain_parameter(values.get(name)),
            "widget": widget,
        })
    return rows


def _node_source(node):
    if hasattr(node, "get_source"):
        try:
            source = node.get_source()
        except TypeError:
            source = None
        if source is not None and hasattr(source, "get_parameters"):
            return source
    if hasattr(node, "get_material_source"):
        try:
            source = node.get_material_source()
        except Exception:  # noqa: BLE001 -- fill layers outside material mode
            source = None
        if source is not None and hasattr(source, "get_parameters"):
            return source
    return None


def _parameters(params):
    from substance_painter import layerstack, textureset

    texture_set = required(params, "texture_set")
    uid = params.get("uid")
    textureset.Stack.from_name(texture_set)
    node = node_by_uid(layerstack, uid, texture_set)
    source = _node_source(node)
    if source is None:
        raise ValueError("uid must be a generator, filter or Substance fill with parameters")
    return {"uid": uid, "parameters": _parameter_rows(source)}


_COLOR_CAPTURE = frozenset({
    "basecolor", "specular", "emissive", "transmissive", "scattering", "reflection",
    "diffuse", "normal",
})


def _capture(params, root):
    from substance_painter import textureset

    kind = params.get("kind")
    texture_set = required(params, "texture_set")
    textureset.Stack.from_name(texture_set)
    directory = required(params, "directory")
    if kind == "channel":
        channel = (params.get("channel") or "basecolor").strip().lower().replace("_", "")
        key = "RGB" if channel in _COLOR_CAPTURE else "L"
        exported = _export({
            "directory": directory,
            "maps": [{"name": "capture", "channels": {key: channel}}],
            "texture_sets": [texture_set],
            "file_format": "png",
            "dry_run": False,
        }, root)
        files = exported.get("files") or []
        if not files:
            raise RuntimeError("Painter channel capture wrote no file")
        path = workspace_paths.rel(root(), Path(files[0]))
        return {"path": path, "kind": "channel", "preview": path}
    if kind != "viewport":
        raise ValueError("kind must be channel or viewport")
    folder = workspace_paths.output_path(root(), directory)
    with new_output_directory(folder):
        native_brush.capture_view(folder)
        preview = workspace_paths.rel(root(), folder / "viewport.png")
        window = workspace_paths.rel(root(), folder / "painter.png")
        return {"path": preview, "kind": "viewport", "preview": preview,
                "window_preview": window}


