"""Explicitly simulated Painter API behind its real loopback scripting protocol.

Executes the production operation source. This fixture establishes operation and
transport behavior against the stated API assumptions, never native compatibility.
Requests are never evaluated: only the two expressions the client builds are accepted.
"""

import ast
import base64
import dataclasses
import json
import re
import sys
import threading
import time
import urllib.parse
from contextlib import contextmanager
from enum import Enum
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace

from cavi_substance_mcp.painter import client

# Painter 12.2 legacy names are aliases of OpenPBR members (probed read-only).
ChannelType = Enum("ChannelType", [
    ("BaseColor", 1), ("SpecularRoughness", 2), ("Roughness", 2), ("BaseMetalness", 3),
    ("Metallic", 3), ("Normal", 4), ("Height", 5), ("EmissionColor", 6), ("Emissive", 6),
    ("Opacity", 7), ("AO", 8), *[(f"User{i}", 9 + i) for i in range(8)]])
MeshMapUsage = Enum("MeshMapUsage", ["AO", "BentNormals", "Curvature", "Height", "ID", "Normal",
                                     "Opacity", "Position", "Thickness", "WorldSpaceNormal"])
# Member names probed read-only from Painter 12.2.
ProjectionMode = Enum("ProjectionMode", [
    "Fill", "UV", "Triplanar", "Planar", "Spherical", "Cylindrical", "Warp", "UVSetToUVSet"])
FilteringMode = Enum("FilteringMode", ["BilinearHQ", "BilinearSharp", "Nearest"])
UVWrapMode = Enum("UVWrapMode", [
    "RepeatNone", "RepeatHorizontally", "RepeatVertically", "Repeat"])
ShapeCropMode = Enum("ShapeCropMode", ["CroppedToShape", "ExtendsOutsideShape"])
ScaleMode = Enum("ScaleMode", ["Factors", "MaterialPhysicalSize", "CustomPhysicalSize"])
SymmetryAxis = Enum("SymmetryAxis", ["X", "Y", "Z"])
ACCEPTED_PROJECTION_MODES = (ProjectionMode.UV, ProjectionMode.Triplanar, ProjectionMode.Planar)
BlendingMode = Enum("BlendingMode", [
    "Color", "ColorBurn", "ColorDodge", "Darken", "Difference", "Disable", "Divide", "Exclusion",
    "HardLight", "InverseDivide", "InverseSubtract", "Lighten", "LinearBurn", "LinearDodge",
    "LinearLight", "Multiply", "Normal", "NormalMapCombine", "NormalMapDetail",
    "NormalMapInverseDetail", "Overlay", "Passthrough", "PinLight", "Replace", "Saturation",
    "Screen", "SignedAddition", "SoftLight", "Subtract", "Tint", "Value", "VividLight"])
MaskBackground = Enum("MaskBackground", ["Black", "White"])
NodeStack = Enum("NodeStack", ["Substack", "Content", "Mask"])
CompareMaskEffectOperand = Enum("CompareMaskEffectOperand",
                                ["LayersBelow", "ThisLayer", "ThisMask", "Constant"])
CompareMaskEffectOperation = Enum("CompareMaskEffectOperation",
                                  ["LesserThan", "WithinTolerance", "GreaterThan"])
ColorSelectionBackgroundColor = Enum("ColorSelectionBackgroundColor",
                                     ["Transparent", "Black", "White", "Gray"])
ToneMappingFunction = Enum("ToneMappingFunction", ["Linear", "ACES"])
UpdateProjectStatus = Enum("UpdateProjectStatus", ["SUCCESS", "ERROR"])
MeshExportOption = Enum("MeshExportOption", ["BaseMesh", "TriangulatedMesh",
                                             "TessellationNormalsBaseMesh",
                                             "TessellationRecomputeNormals"])
BakingStatus = Enum("BakingStatus", ["Success", "Cancel", "Fail"])
CurvatureMethod = Enum("CurvatureMethod", ["FromMesh", "FromNormalMap"])
ProjectWorkflow = Enum("ProjectWorkflow", ["Default", "TextureSetPerUVTile", "UVTile"])
TangentSpace = Enum("TangentSpace", ["PerVertex", "PerFragment"])
ReloadMeshStatus = Enum("ReloadMeshStatus", ["SUCCESS", "ERROR"])
Usage = Enum("Usage", {name: name.lower() for name in [
    "ALPHA", "BASE_MATERIAL", "BRUSH", "COLOR_LUT", "EMITTER", "ENVIRONMENT", "EXPORT", "FILTER",
    "FONT", "GENERATOR", "PARTICLE", "PROCEDURAL", "RECEIVER", "SHADER", "SMART_MASK",
    "SMART_MATERIAL", "TEXTURE", "TOOL"]})
ResourceType = Enum("Type", ["IMAGE", "SUBSTANCE", "SUBSTANCE_PACKAGE", "SMART_MATERIAL",
                             "SMART_MASK", "PRESET"])
SourceMode = SimpleNamespace(Split=SimpleNamespace(name="Split"),
                             Material=SimpleNamespace(name="Material"))
STACK_CHANNELS = {ChannelType.BaseColor: "sRGB8", ChannelType.Roughness: "L8",
                  ChannelType.Metallic: "L8", ChannelType.Normal: "RGB16F",
                  ChannelType.Height: "L16F"}
ChannelFormat = Enum('ChannelFormat', ['sRGB8', 'L8', 'RGB8', 'L16', 'RGB16',
                                      'L16F', 'RGB16F', 'L32F', 'RGB32F'])
MATERIAL_CHANNELS = {ChannelType.BaseColor, ChannelType.Metallic, ChannelType.Roughness,
                     ChannelType.Normal, ChannelType.Height}
# Painter export JSON contract from the bundled python-doc json_config.
DOCUMENT_MAPS = {"basecolor", "height", "specular", "opacity", "emissive", "displacement",
                 "glossiness", "roughness", "anisotropylevel", "anisotropyangle", "transmissive",
                 "scattering", "reflection", "ior", "metallic", "normal", "ambientocclusion",
                 "diffuse", "specularlevel", "blendingmask", *[f"user{i}" for i in range(8)]}
MESH_MAPS = {"ambient_occlusion", "id", "curvature", "normal_base", "world_space_normals",
             "position", "thickness", "bent_normals", "height", "opacity"}
VIRTUAL_MAPS = {"Normal_OpenGL", "Normal_DirectX", "AO_Mixed", "Diffuse", "Specular",
                "Glossiness", "Unity4Diff", "Unity4Gloss", "reflection", "1/ior", "Glossiness2",
                "f0", "View_2D"}
FORMATS = {"png": {"8", "16"}, "tga": {"8"}, "tiff": {"8", "16", "32f"}, "exr": {"16f", "32f"},
           "jpeg": {"8"}}
PADDINGS = {"passthrough", "color", "transparent", "diffusion", "infinite"}


def _copied(value):
    return None if value is None else list(value)


@dataclasses.dataclass
class UVTransformationParams:
    scale_mode: ScaleMode | None = None
    scale: list | None = None
    rotation: float | None = None
    offset: list | None = None

    def __post_init__(self):
        self.scale = _copied(self.scale)
        self.offset = _copied(self.offset)


@dataclasses.dataclass
class Projection3DParams:
    offset: list | None = None
    rotation: list | None = None
    scale: list | None = None

    def __post_init__(self):
        self.offset = _copied(self.offset)
        self.rotation = _copied(self.rotation)
        self.scale = _copied(self.scale)


@dataclasses.dataclass
class UVProjectionParams:
    filtering_mode: FilteringMode | None = None
    uv_wrapping_mode: UVWrapMode | None = None
    uv_transformation: UVTransformationParams | None = None

    def __post_init__(self):
        if self.uv_transformation is None:
            self.uv_transformation = UVTransformationParams()


@dataclasses.dataclass
class TriplanarProjectionParams:
    filtering_mode: FilteringMode | None = None
    shape_crop_mode: ShapeCropMode | None = None
    hardness: float | None = None
    uv_transformation: UVTransformationParams | None = None
    projection_3d: Projection3DParams | None = None

    def __post_init__(self):
        if self.uv_transformation is None:
            self.uv_transformation = UVTransformationParams()
        if self.projection_3d is None:
            self.projection_3d = Projection3DParams()


@dataclasses.dataclass
class PlanarProjectionParams:
    filtering_mode: FilteringMode | None = None
    uv_wrapping_mode: UVWrapMode | None = None
    shape_crop_mode: ShapeCropMode | None = None
    uv_transformation: UVTransformationParams | None = None
    projection_3d: Projection3DParams | None = None

    def __post_init__(self):
        if self.uv_transformation is None:
            self.uv_transformation = UVTransformationParams()
        if self.projection_3d is None:
            self.projection_3d = Projection3DParams()


@dataclasses.dataclass
class MirrorSymmetryParams:
    axis: SymmetryAxis | None = None
    flip_u: bool | None = None
    flip_v: bool | None = None
    axis_position: list | None = None

    def __post_init__(self):
        self.axis_position = _copied(self.axis_position)


@dataclasses.dataclass
class RadialSymmetryParams:
    axis: SymmetryAxis | None = None
    flip_u: bool | None = None
    flip_v: bool | None = None
    axis_position: list | None = None
    count: int | None = None
    angle_span: float | None = None

    def __post_init__(self):
        self.axis_position = _copied(self.axis_position)


def _projection_mode_of(params):
    """Refusal rules set_projection_parameters applies for the modes this server places."""
    transform = getattr(params, "uv_transformation", None)
    if transform is not None and transform.scale_mode == ScaleMode.MaterialPhysicalSize:
        raise ValueError("scale_mode must be one of Factors, CustomPhysicalSize")
    if transform is not None and transform.scale is not None and len(transform.scale) != 2:
        raise ValueError("scale must be 2 finite numbers")
    if transform is not None and transform.offset is not None and len(transform.offset) != 2:
        raise ValueError("offset must be 2 finite numbers")
    spatial = getattr(params, "projection_3d", None)
    if spatial is not None and spatial.rotation is not None and len(spatial.rotation) != 3:
        raise ValueError("projection_3d_rotation must be 3 finite numbers")
    if spatial is not None and spatial.offset is not None and len(spatial.offset) != 3:
        raise ValueError("projection_3d_offset must be 3 finite numbers")
    if isinstance(params, UVProjectionParams):
        return ProjectionMode.UV
    if isinstance(params, TriplanarProjectionParams):
        if transform is not None and transform.offset is not None:
            raise ValueError("UV offset is unavailable for Triplanar")
        scale = None if spatial is None else spatial.scale
        if scale is not None and len(scale) != 3:
            raise ValueError("projection_3d scale must be 3 finite numbers")
        return ProjectionMode.Triplanar
    if isinstance(params, PlanarProjectionParams):
        scale = None if spatial is None else spatial.scale
        if scale is not None and len(scale) != 2:
            raise ValueError(
                "Z scaling is unavailable when projection mode is Planar "
                "and depth culling is disabled")
        return ProjectionMode.Planar
    raise ValueError("projection mode must be one of UV, Triplanar, Planar")


@dataclasses.dataclass(frozen=True)
class ResourceID:
    context: str
    name: str
    version: str = None

    @classmethod
    def from_url(cls, url):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "resource" or not parsed.path.startswith("/"):
            raise ValueError("Invalid resource URL")
        version = urllib.parse.parse_qs(parsed.query).get("version", [None])[0]
        return cls(parsed.netloc, parsed.path[1:], version)

    def url(self):
        suffix = f"?version={self.version}" if self.version else ""
        return f"resource://{self.context}/{self.name}{suffix}"


class Resource:
    def __init__(self, context, name, usages, kind, category="", children=(), version=None):
        self.rid = ResourceID(context, name, version)
        self._usages, self.kind, self._category = list(usages), kind, category
        self._children = list(children)

    def identifier(self):
        return self.rid

    def usages(self):
        return list(self._usages)

    def gui_name(self):
        return self.rid.name

    def type(self):
        return self.kind

    def category(self):
        return self._category

    def children(self):
        return list(self._children)


@dataclasses.dataclass(frozen=True)
class Property:
    handle: tuple
    kind: str
    choices: tuple = ()

    def value(self):
        return self.handle[0].values[self.handle[1]]

    def name(self):
        return "Detail." + self.handle[1]

    def short_name(self):
        return self.handle[1]

    def label(self):
        return self.handle[1]

    def widget_type(self):
        return self.kind

    def enum_values(self):
        return dict(self.choices)

    def enum_value(self, label):
        return self.enum_values()[label]


class Owner:
    def __init__(self, values):
        self.values = values


class StopSource:
    """Handle returned by bake_selected_textures_async; request_stop cancels the bake."""

    def __init__(self, simulator):
        self.simulator = simulator
        self.requested = False

    def request_stop(self):
        if not self.simulator.stop_allowed or not self.simulator.bake_running:
            return False
        self.requested = True
        self.simulator.finish_bake(BakingStatus.Cancel)
        return True

    def stop_requested(self):
        return self.requested


class Dispatcher:
    def __init__(self):
        self.callbacks = {}

    def connect_strong(self, event_cls, callback):
        self.callbacks.setdefault(event_cls, []).append(callback)

    connect = connect_strong

    def disconnect(self, event_cls, callback):
        self.callbacks.get(event_cls, []).remove(callback)

    def _trigger(self, event):
        for callback in list(self.callbacks.get(type(event), [])):
            callback(event)


@dataclasses.dataclass(frozen=True)
class BakingProcessEnded:
    status: BakingStatus


@dataclasses.dataclass(frozen=True)
class BakingProcessProgress:
    progress: float


@dataclasses.dataclass(frozen=True)
class ProjectEditionEntered:
    pass


@dataclasses.dataclass(frozen=True)
class Position:
    kind: str
    node: object = None
    where: object = None


def _client_call(expression: str) -> tuple[str, str, str, bool]:
    """The operation, JSON parameters and workspace of a client expression, and whether it
    carries the payload. The expression is rebuilt with the client and must match exactly."""
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError:
        tree = None
    for node in ast.walk(tree) if tree is not None else ():
        if not (isinstance(node, ast.Call) and len(node.args) == 3 and not node.keywords):
            continue
        operation, loads, workspace = node.args
        if not (isinstance(loads, ast.Call) and len(loads.args) == 1):
            continue
        values = [item.value if isinstance(item, ast.Constant) else None
                  for item in (operation, loads.args[0], workspace)]
        if not all(isinstance(value, str) for value in values):
            continue
        operation, params, workspace = values
        try:
            parsed = json.loads(params)
            built = [build(operation, parsed, Path(workspace)) for build in
                     (client.bootstrap_expression, client.full_expression)]
        except ValueError:
            break
        if expression in built:
            return operation, params, workspace, expression == built[1]
        break
    raise ValueError("not an expression the client sends")


def _run_client_call(operation: str, params: str, workspace: str, full: bool):
    """What Painter returns for a client expression: the cached payload's result, a cache
    miss, or the result after installing the package's own operation source."""
    found = vars(sys.modules["substance_painter"])
    if not full:
        cache = found.get(client.CACHE_ATTR, {})
        if client.SOURCE_KEY not in cache:
            return {"cavi_cache_miss": client.SOURCE_KEY}
        return json.dumps(cache[client.SOURCE_KEY](operation, json.loads(params), workspace))
    cache = found.setdefault(client.CACHE_ATTR, {})
    namespace = {}
    exec(compile(client.SOURCE, "cavi_painter_operations", "exec"), namespace)
    namespace["native_brush"].run = _simulated_brush
    if len(cache) >= client.CACHE_LIMIT:
        cache.clear()
    cache[client.SOURCE_KEY] = namespace["execute"]
    return json.dumps(namespace["execute"](operation, json.loads(params), workspace))


def _simulated_brush(params, directory, module, layerstack, textureset, project, ui, require):
    """Contract-only event sink. Does not run AppKit or produce painted pixels."""
    from cavi_substance_mcp.painter import native_brush as brush

    if params["action"] == "prepare":
        node = layerstack.get_node_by_uid(params["uid"])
        if (not isinstance(node, layerstack.PaintLayerNode)
                or node.get_texture_set().name() != params["texture_set"]):
            raise ValueError("Brush target must be a paint layer")
        context = {"token": "simulated-context", "lease_id": params.get("lease_id"),
                   "expires": time.monotonic() + 60, "input_serial": 0,
                   "texture_set": params["texture_set"], "uid": params["uid"]}
        setattr(module, brush.STATE_ATTR, {"context": context, "input_serial": 0})
        # The preview is explicitly a simulator artifact, not an application capture.
        preview = directory / "simulated-preview.txt"
        preview.write_text("Simulated brush viewport; no GPU or AppKit\n")
        return {"prepared": True, "context_token": context["token"], "preview": str(preview),
                "viewport": {"simulated": True}, "simulated": True}
    path = brush.points(params.get("points"))
    context = brush.take_context(getattr(module, brush.STATE_ATTR), params)
    events = []
    brush.gesture(path, lambda kind, point: events.append(kind), require)
    return {"dispatched": True, "points": len(path), "uid": context["uid"],
            "texture_set": context["texture_set"], "simulated": True,
            "events": events, "next": "Native Painter proof required for pixel changes"}


class PainterSimulator:
    def __init__(self, workspace):
        self.workspace = workspace
        self.state = "open"
        self.opened = True
        self.project_id = "simulated-project-A"
        self.loading = 0
        self.reload_callback = None
        self.next_uid = 100
        self.nodes = {}
        self.layers = []
        self.resources = []
        self.bake_running = False
        self.bake_calls = 0
        self.mesh_maps = {}
        self.outdated = {}  # old ResourceID -> reloaded ResourceID
        self.mesh_exports = []
        self.saved_path = None
        self.display = {"environment": ResourceID("starter_assets", "Panorama"),
                        "color_lut": None, "tone_mapping": "Linear"}
        self.last_channel = None
        self.modifying = False
        self.delay = 0.0  # seconds every scripting request takes, like a long Painter operation
        self.drop_bake_end = False  # finish bakes without delivering BakingProcessEnded
        self.stop_allowed = True  # whether request_stop on a running bake succeeds
        self.stop_source = None
        self.import_hook = None  # called with the path just before Painter reads an import
        self.imports = []
        self.reset_bake()

    def reset_bake(self):
        self.bake = {"enabled": True, "curvature": CurvatureMethod.FromMesh,
                     "bakers": [MeshMapUsage.Normal, MeshMapUsage.WorldSpaceNormal,
                                MeshMapUsage.AO, MeshMapUsage.Curvature],
                     "owner": Owner({
                         "OutputSize": (11, 11), "DilationWidth": 16, "LowAsHigh": True,
                         "HipolyMesh": "", "CageMode": 0, "CageMesh": "", "MaxHeight": 0.01,
                         "MaxDepth": 0.01, "RelativeScale": True, "FilterMethod": 0,
                         "LowpolySuffix": "_low", "HipolySuffix": "_high", "SubSampling": 0})}

    def setup(self, state):
        self.drop_bake_end = False
        self.stop_allowed = True
        if state == "bake-ended":
            self.finish_bake(BakingStatus.Success)
            self.state = "open"
            return
        if state == "foreign-child-in-group":
            # Someone adds a layer inside the first group through Painter's own UI.
            layerstack = self.module.layerstack
            group = next(node for node in self.nodes.values()
                         if isinstance(node, layerstack.GroupLayerNode))
            layerstack.insert_fill(layerstack.InsertPosition.inside_node(
                group, layerstack.NodeStack.Substack)).set_name("Human layer")
            self.state = "open"
            return
        if state == "bake-end-lost":
            # Painter finishes the bake but the payload never hears about it.
            self.drop_bake_end = True
            self.finish_bake(BakingStatus.Success)
            self.age_bake(60)
            self.state = "open"
            return
        self.state = state
        self.opened = state != "closed"
        self.layers = []
        self.nodes = {}
        self.next_uid = 100
        self.resources = []
        self.modifying = False
        self.last_channel = None
        self.loading = 3 if state == "loading" else 0

    def finish_bake(self, status):
        if not self.bake_running:
            return
        self.bake_running = False
        if status == BakingStatus.Success and self.bake["enabled"]:
            for usage in self.bake["bakers"]:
                self.mesh_maps[usage] = ResourceID("project", f"Body_{usage.name}_baked")
        self.module.event.DISPATCHER._trigger(BakingProcessProgress(1.0))
        if not self.drop_bake_end:
            self.module.event.DISPATCHER._trigger(BakingProcessEnded(status))

    def age_bake(self, seconds):
        """Make the payload believe `seconds` more have passed since its last bake activity."""
        for key, state in vars(self.module).items():
            if key.startswith("_cavi_mcp_bake_") and isinstance(state, dict):
                for name in ("started", "progress_at", "busy_at"):
                    if state.get(name):
                        state[name] -= seconds

    def register(self, node):
        node.uid_value = self.next_uid
        self.next_uid += 1
        self.nodes[node.uid_value] = node
        return node

    def __enter__(self):
        module = ModuleType("substance_painter")
        module.ui = SimpleNamespace()
        module.__version__ = "simulated"
        self.module = module
        self.previous = sys.modules.get("substance_painter")
        sys.modules["substance_painter"] = module
        self_simulator = sim = self
        self.shelf = [
            Resource("starter_assets", "Steel Painted Worn", [Usage.SMART_MATERIAL],
                     ResourceType.SMART_MATERIAL, "metal"),
            Resource("starter_assets", "Edges Dirt", [Usage.SMART_MASK], ResourceType.SMART_MASK),
            Resource("starter_assets", "Metal Edge Wear", [Usage.GENERATOR],
                     ResourceType.SUBSTANCE, "generator", version="9bed7d8b.sbsar"),
            Resource("starter_assets", "Dirt", [Usage.GENERATOR], ResourceType.SUBSTANCE),
            Resource("user_assets", "Dirt", [Usage.GENERATOR], ResourceType.SUBSTANCE),
            Resource("starter_assets", "Concrete Asphalt", [Usage.BASE_MATERIAL],
                     ResourceType.SUBSTANCE, "concrete"),
            Resource("starter_assets", "Grunge Map 001", [Usage.TEXTURE], ResourceType.IMAGE),
            Resource("starter_assets", "Blur", [Usage.FILTER], ResourceType.SUBSTANCE),
            Resource("starter_assets", "Panorama", [Usage.ENVIRONMENT], ResourceType.IMAGE),
            Resource("starter_assets", "Studio", [Usage.ENVIRONMENT], ResourceType.IMAGE),
            Resource("starter_assets", "Film LUT", [Usage.COLOR_LUT], ResourceType.IMAGE),
        ]

        def everything():
            found = []
            for item in [*self.shelf, *self.resources]:
                found.extend([item, *item.children()])
            return found

        def retrieve(identifier):
            return [item for item in everything() if item.rid.context == identifier.context
                    and item.rid.name == identifier.name
                    and identifier.version in (None, item.rid.version)]

        def search(query):
            return [item for item in everything() if query.lower() in item.gui_name().lower()]

        def import_resource(path, usage, name=None, group=None):
            assert usage in (Usage.TEXTURE, Usage.BASE_MATERIAL) and Path(path).is_file()
            if self.import_hook:
                self.import_hook(Path(path))  # e.g. swap the source file at the worst moment
            self.imports.append({"path": str(path), "usage": usage, "name": name,
                                 "bytes": Path(path).read_bytes(),
                                 "folder_mode": Path(path).parent.stat().st_mode & 0o777})
            if self.state == "import-failure":
                raise RuntimeError("simulated import failure")
            name = name or Path(path).stem
            if usage == Usage.TEXTURE:
                item = Resource("project", name, [usage], ResourceType.IMAGE)
            else:
                graphs = [] if self.state == "empty-sbsar" else [
                    Resource("project", name + "/graph", [usage], ResourceType.SUBSTANCE)]
                item = Resource("project", name, [usage], ResourceType.SUBSTANCE_PACKAGE,
                                children=graphs)
            self.resources.append(item)
            return item

        def materials():
            return [node.material for node in self.nodes.values()
                    if getattr(node, "material", None) is not None]

        def replace_project_resources(ids, allow_parameters_mismatch=False):
            errors = []
            for old, new in ids.items():
                found, used = retrieve(new), [m for m in materials() if m.resource_id == old]
                if not used:
                    errors.append(SimpleNamespace(old_resource_id=old, new_resource_id=new,
                                                  details=["Resource not used in the project"]))
                elif not found or found[0].type() != ResourceType.SUBSTANCE:
                    errors.append(SimpleNamespace(old_resource_id=old, new_resource_id=new,
                                                  details=["Incompatible resource"]))
            if errors:
                return SimpleNamespace(status=UpdateProjectStatus.ERROR, errors=errors)
            for old, new in ids.items():
                for material in materials():
                    if material.resource_id == old:
                        material.resource_id = new
                self.outdated.pop(old, None)
            return SimpleNamespace(status=UpdateProjectStatus.SUCCESS, errors=[])

        module.resource = SimpleNamespace(
            import_project_resource=import_resource, Usage=Usage, Type=ResourceType,
            ResourceID=ResourceID, Resource=SimpleNamespace(retrieve=retrieve), search=search,
            list_project_outdated_resources=lambda: dict(self.outdated),
            replace_project_resources=replace_project_resources,
            UpdateProjectStatus=UpdateProjectStatus,
        )

        def display_resource(key, usage):
            def assign(identifier):
                found = retrieve(identifier)
                if not found or usage not in found[0].usages():
                    raise ValueError(f"Resource is not a {usage.name}")
                self.display[key] = identifier
            return assign

        def set_tone_mapping(function):
            if sim.state == "display-failure":
                raise RuntimeError("simulated display failure")
            self.display["tone_mapping"] = function.name

        module.display = SimpleNamespace(
            get_environment_resource=lambda: self.display["environment"],
            set_environment_resource=display_resource("environment", Usage.ENVIRONMENT),
            get_color_lut_resource=lambda: self.display["color_lut"],
            set_color_lut_resource=display_resource("color_lut", Usage.COLOR_LUT),
            get_tone_mapping=lambda: ToneMappingFunction[self.display["tone_mapping"]],
            set_tone_mapping=set_tone_mapping,
            ToneMappingFunction=ToneMappingFunction,
        )

        class Bitmap:
            def __init__(self, identifier):
                self.resource_id = identifier
                self.color_space = None

            def set_color_space(self, value):
                if value not in self.list_available_color_spaces():
                    raise ValueError("Invalid colorspace " + str(value))
                self.color_space = value

            def list_available_color_spaces(self):
                return (["sRGB", "Working"] if self_simulator.last_channel == ChannelType.BaseColor
                        else ["Raw"])

            def get_color_space(self):
                return self.color_space

        class UniformColor:
            def __init__(self, color):
                self.color = color

            def get_color(self):
                return self.color

        class Substance:
            def __init__(self, identifier):
                self.resource_id = identifier
                self.values = {"$randomseed": 0, "wear": 0.5, "tint": (1.0, 1.0, 1.0)}

            def get_properties(self):
                kinds = {"$randomseed": "RandomSeed", "wear": "Slider", "tint": "Color"}
                return {key: Property((self, key), kinds[key]) for key in self.values}

            def get_parameters(self):
                return dict(self.values)

            def set_parameters(self, values):
                if sim.state == "parameter-failure":
                    raise RuntimeError("simulated parameter failure")
                for key, value in values.items():
                    if key not in self.values:
                        raise KeyError(f"Property '{key}' not found")
                    if type(value) is bool:
                        raise TypeError("expected int32 but got bool")
                    self.values[key] = value

        module.source = SimpleNamespace(SourceMode=SourceMode, SourceBitmap=Bitmap,
                                        SourceUniformColor=UniformColor, SourceSubstance=Substance)

        class Channel:
            def __init__(self, fmt):
                self.fmt = fmt

            def format(self):
                return SimpleNamespace(name=self.fmt)

            def is_color(self):
                return self.fmt.startswith(("sRGB", "RGB"))

            def bit_depth(self):
                return int(re.search(r'\d+', self.fmt).group())

            def edit(self, channel_format):
                self.fmt = channel_format.name

        class TextureSet:
            material_id = 1
            resolution = (2048, 2048)

            def name(self):
                return "Body"

            def get_resolution(self):
                return SimpleNamespace(width=self.resolution[0], height=self.resolution[1])

            def set_resolution(self, resolution):
                self.resolution = (resolution.width, resolution.height)

            def all_stacks(self):
                return [stack]

            def has_uv_tiles(self):
                return sim.state == "udim"

            def all_uv_tiles(self):
                if sim.state != "udim":
                    return [SimpleNamespace(u=0, v=0)]
                return [SimpleNamespace(u=0, v=0), SimpleNamespace(u=1, v=0)]

            def get_mesh_map_resource(self, usage):
                return sim.mesh_maps.get(usage)

            def set_mesh_map_resource(self, usage, identifier):
                if sim.state == "mesh-map-failure" and usage == MeshMapUsage.AO:
                    raise RuntimeError("simulated mesh map failure")
                if identifier is None:
                    sim.mesh_maps.pop(usage, None)
                    return
                found = retrieve(identifier)
                if not found or found[0].type() != ResourceType.IMAGE:
                    raise ValueError("Mesh map must be an image resource")
                if any(other != usage and rid == identifier
                       for other, rid in sim.mesh_maps.items()):
                    raise ValueError("Resource already used for another mesh map")
                sim.mesh_maps[usage] = identifier

        texture_set = TextureSet()
        channels = {channel: Channel(fmt) for channel, fmt in STACK_CHANNELS.items()}
        stack = SimpleNamespace(stack_id=7, all_channels=lambda: channels,
                                material=lambda: texture_set)

        def from_name(name):
            if name != "Body":
                raise ValueError("Texture Set not found")
            return stack

        def texture_set_named(name):
            from_name(name)
            return texture_set

        module.textureset = SimpleNamespace(
            all_texture_sets=lambda: [texture_set],
            get_active_stack=lambda: stack,
            Stack=SimpleNamespace(from_name=from_name),
            TextureSet=SimpleNamespace(from_name=texture_set_named),
            ChannelType=ChannelType, MeshMapUsage=MeshMapUsage,
            ChannelFormat=ChannelFormat,
            Resolution=lambda width, height: SimpleNamespace(width=width, height=height),
        )

        class Node:
            layer = False

            def __init__(self, name):
                sim.register(self)
                self.name, self.visible = name, True
                self.container, self.parent, self.in_mask = None, None, False
                self.modes = {}
                self.opacities = {}

            def uid(self):
                return self.uid_value

            def get_name(self):
                return self.name

            def set_name(self, name):
                if sim.state == "rename-failure" and name.startswith("Fail"):
                    raise RuntimeError("simulated rename failure")
                self.name = name

            def is_visible(self):
                return self.visible

            def set_visible(self, visible):
                self.visible = visible

            def get_texture_set(self):
                return texture_set

            def get_parent(self):
                return self.parent

            def has_blending(self):
                return True

            def is_in_mask_stack(self):
                return self.in_mask

            def check_channel(self, channel):
                if self.in_mask != (channel is None):
                    raise ValueError("Channel must be None exactly for mask nodes")
                if channel is not None and channel not in STACK_CHANNELS:
                    raise ValueError("Channel not in stack")

            def get_blending_mode(self, channel=None):
                self.check_channel(channel)
                return self.modes.get(channel, BlendingMode.Normal)

            def set_blending_mode(self, mode, channel=None):
                self.check_channel(channel)
                if sim.state == "blend-failure" and channel == ChannelType.Height:
                    raise RuntimeError("simulated blending failure")
                self.modes[channel] = mode

            def get_opacity(self, channel=None):
                self.check_channel(channel)
                return self.opacities.get(channel, 1.0)

            def set_opacity(self, opacity, channel=None):
                self.check_channel(channel)
                if not 0 <= opacity <= 1:
                    raise ValueError("Opacity out of range")
                self.opacities[channel] = opacity

            def children_nodes(self):
                return []

        class LayerNode(Node):
            layer = True

            def __init__(self, name):
                super().__init__(name)
                self.mask, self.mask_enabled, self.masks, self.content = None, True, [], []

            def has_mask(self):
                return self.mask is not None

            def add_mask(self, background):
                if self.mask is not None:
                    raise ValueError("A mask is already set")
                self.mask = background

            def remove_mask(self):
                if self.mask is None:
                    raise ValueError("No mask")
                for effect in list(self.masks):
                    delete_node(effect)
                self.mask = None

            def get_mask_background(self):
                if self.mask is None:
                    raise ValueError("No mask")
                return self.mask

            def is_mask_enabled(self):
                if self.mask is None:
                    raise ValueError("No mask")
                return self.mask_enabled

            def mask_effects(self):
                return list(self.masks)

            def content_effects(self):
                return list(self.content)

            def children_nodes(self):
                return [*self.masks, *self.content]

        class FillSource:
            source_mode = SourceMode.Split

            def init_fill(self):
                self.sources, self.material = {}, None
                self.active = set()
                self.projection_mode = ProjectionMode.UV
                self.projection_parameters = UVProjectionParams(
                    uv_transformation=UVTransformationParams(scale_mode=ScaleMode.Factors))
                self.symmetry_enabled = False
                self.symmetry_parameters = MirrorSymmetryParams()

            def _require_symmetry(self):
                if self.projection_mode not in (ProjectionMode.Triplanar, ProjectionMode.Planar):
                    raise ValueError("symmetry is only available for 3D projection modes")

            def is_symmetry_enabled(self):
                self._require_symmetry()
                return self.symmetry_enabled

            def set_symmetry_enabled(self, enabled):
                self._require_symmetry()
                if type(enabled) is not bool:
                    raise ValueError("symmetry enabled must be a boolean")
                self.symmetry_enabled = enabled
                if sim.state == "symmetry-failure":
                    sim.state = "open"
                    raise RuntimeError("simulated symmetry failure")

            def get_symmetry_parameters(self):
                self._require_symmetry()
                return self.symmetry_parameters

            def set_symmetry_parameters(self, params):
                self._require_symmetry()
                if not isinstance(params, (MirrorSymmetryParams, RadialSymmetryParams)):
                    raise TypeError("symmetry parameters must be mirror or radial")
                self.symmetry_parameters = params

            def get_projection_mode(self):
                return self.projection_mode

            def set_projection_mode(self, mode):
                kinds = {ProjectionMode.UV: UVProjectionParams,
                         ProjectionMode.Triplanar: TriplanarProjectionParams,
                         ProjectionMode.Planar: PlanarProjectionParams}
                if mode not in kinds:
                    raise ValueError("projection mode must be one of UV, Triplanar, Planar")
                if self.projection_mode != mode:
                    self.projection_parameters = kinds[mode]()
                self.projection_mode = mode

            def get_projection_parameters(self):
                return self.projection_parameters

            def set_projection_parameters(self, params):
                mode = _projection_mode_of(params)
                self.projection_parameters = params
                self.projection_mode = mode
                if sim.state == "projection-failure":
                    sim.state = "open"
                    raise RuntimeError("simulated projection failure")

            @property
            def active_channels(self):
                return set(self.active)

            @active_channels.setter
            def active_channels(self, channels):
                if not set(channels) <= set(STACK_CHANNELS):
                    raise ValueError("Channel not in stack")
                self.active = set(channels)

            def set_source(self, channel, color):
                self_simulator.last_channel = channel
                if self.material is not None:
                    raise ValueError("Fill is in material mode")
                if channel not in self.active:
                    raise RuntimeError("EditionContextException: channel not active")
                if self_simulator.state == "fill-failure" and channel == ChannelType.Roughness:
                    raise RuntimeError("simulated source assignment failure")
                if self_simulator.state == "bitmap-failure" and isinstance(color, ResourceID):
                    raise RuntimeError("simulated bitmap assignment failure")
                source = Bitmap(color) if isinstance(color, ResourceID) else color
                self.sources[channel] = source
                return source

            def get_source(self, channel=None):
                if self.material is not None:
                    raise RuntimeError("Fill is in material mode")
                if channel is None:
                    raise RuntimeError("Split fill requires a channel")
                source = self.sources[channel]
                return source if isinstance(source, Bitmap) else UniformColor(source)

            def set_material_source(self, identifier):
                found = retrieve(identifier)
                if not found or Usage.BASE_MATERIAL not in found[0].usages():
                    raise ValueError("Not a material resource")
                if found[0].type() == ResourceType.SUBSTANCE_PACKAGE:
                    raise ValueError("A package is not a material graph")
                self.material = Substance(identifier)
                self.source_mode = SourceMode.Material
                self.active = MATERIAL_CHANNELS & set(STACK_CHANNELS)
                return self.material

            def get_material_source(self):
                if self.material is None:
                    raise RuntimeError("Fill is not in material mode")
                return self.material

        class FillLayer(FillSource, LayerNode):
            def __init__(self):
                super().__init__("Fill layer")
                self.init_fill()

        class PaintLayer(LayerNode):
            def __init__(self):
                super().__init__("Paint layer")

        class GroupLayer(LayerNode):
            def __init__(self, name="Folder 1"):
                super().__init__(name)
                self.children = []

            def sub_layers(self):
                return list(self.children)

            def children_nodes(self):
                return [*super().children_nodes(), *self.children]

        class FillEffect(FillSource, Node):
            def __init__(self, name="Fill"):
                super().__init__(name)
                self.init_fill()

        class GeneratorEffect(Node):
            def __init__(self, name="Generator"):
                super().__init__(name)
                self.source = None

            def get_source(self):
                return self.source

            def set_source(self, identifier):
                found = retrieve(identifier)
                if not found or Usage.GENERATOR not in found[0].usages():
                    raise ValueError("Not a generator resource")
                self.source = Substance(identifier)
                return self.source

        @dataclasses.dataclass
        class LevelsParamsMono:
            input_min: float = 0.0
            input_max: float = 1.0
            gamma: float = 1.0
            output_min: float = 0.0
            output_max: float = 1.0
            clamp: bool = False

        @dataclasses.dataclass
        class LevelsParamsRGB:
            input_min: tuple = (0.0, 0.0, 0.0)
            input_max: tuple = (1.0, 1.0, 1.0)
            gamma: tuple = (1.0, 1.0, 1.0)
            output_min: tuple = (0.0, 0.0, 0.0)
            output_max: tuple = (1.0, 1.0, 1.0)
            clamp: bool = False

        @dataclasses.dataclass
        class CompareMaskEffectParams:
            channel: object
            left_operand: object
            right_operand: object
            operation: object
            constant: float
            tolerance: float
            hardness: float

        @dataclasses.dataclass
        class ColorSelectionEffectParams:
            id_mask: object
            output_value: float
            hardness: float
            tolerance: float
            background_color: object
            colors: list

        class LevelsEffectNode(Node):
            def __init__(self):
                super().__init__("Levels")
                self.affected_channel = ChannelType.BaseColor
                self.params = None

            def kind(self):
                # Painter returns RGB parameters for a color channel outside a mask.
                color = not self.in_mask and self.affected_channel == ChannelType.BaseColor
                return LevelsParamsRGB if color else LevelsParamsMono

            def get_parameters(self):
                return self.params or self.kind()()

            def set_parameters(self, params):
                if not isinstance(params, self.kind()):
                    raise TypeError("Levels parameters do not match the affected channel")
                self.params = params

        class FilterEffectNode(Node):
            def __init__(self, item):
                super().__init__(item.gui_name() if item else "Filter")
                self.source = Substance(item.identifier()) if item else None

            def get_source(self):
                return self.source

        class CompareMaskEffectNode(Node):
            def __init__(self):
                super().__init__("Compare Mask")
                self.params = CompareMaskEffectParams(
                    next(iter(ChannelType)), CompareMaskEffectOperand.ThisLayer,
                    CompareMaskEffectOperand.LayersBelow, CompareMaskEffectOperation.GreaterThan,
                    0.5, 0.1, 0.5)

            def get_parameters(self):
                return self.params

            def set_parameters(self, params):
                for value in (params.constant, params.tolerance, params.hardness):
                    if not 0 <= value <= 1:
                        raise ValueError("Compare mask values are 0..1")
                self.params = params

        class ColorSelectionEffectNode(Node):
            def __init__(self):
                super().__init__("Color Selection")
                self.params = ColorSelectionEffectParams(
                    None, 1.0, 0.5, 0.1, ColorSelectionBackgroundColor.Transparent, [])

            def get_parameters(self):
                return self.params

            def set_parameters(self, params):
                found = retrieve(params.id_mask) if params.id_mask else []
                if params.id_mask and (not found or found[0].type() != ResourceType.IMAGE):
                    raise ValueError("id_mask must be an image resource")
                self.params = params

        class AnchorPointEffectNode(Node):
            pass

        def effect(factory, mask_only=False):
            def insert(position, *args):
                if mask_only and not (
                        (position.kind == "inside" and position.where == NodeStack.Mask)
                        or (position.kind == "above" and position.node.in_mask)):
                    raise ValueError("Invalid insert position")

                def make(layer):
                    if layer:
                        raise ValueError("Effects are not layers")
                    return factory(*args)
                return place(position, make)
            return insert

        def target(position, layer):
            node = position.node
            if position.kind == "stack":
                if not layer:
                    raise ValueError("Only layers go at the top of a stack")
                return self.layers, None, False
            if position.kind == "above":
                if node.uid() not in self.nodes or node.layer != layer:
                    raise ValueError("Invalid insert position")
                return node.container, node.parent, node.in_mask
            if node.uid() not in self.nodes:
                raise ValueError("Invalid insert position")
            if position.where == NodeStack.Substack and layer and isinstance(node, GroupLayer):
                return node.children, node, False
            if position.where == NodeStack.Content and not layer and node.layer:
                return node.content, node, False
            if position.where == NodeStack.Mask and not layer and node.layer:
                if node.mask is None:
                    raise ValueError("Layer has no mask")
                return node.masks, node, True
            raise ValueError("Invalid insert position")

        def place(position, factory):
            layer = position.kind == "stack" or (
                position.kind == "above" and position.node.layer) or (
                position.kind == "inside" and position.where == NodeStack.Substack)
            container, parent, in_mask = target(position, layer)
            node = factory(layer)
            index = container.index(position.node) if position.kind == "above" else 0
            container.insert(index, node)
            node.container, node.parent, node.in_mask = container, parent, in_mask
            return node

        def insert_fill(position):
            return place(position, lambda layer: FillLayer() if layer else FillEffect())

        def insert_paint(position):
            return place(position, lambda layer: PaintLayer())

        def insert_group(position):
            def make(layer):
                if not layer:
                    raise ValueError("Groups are layers")
                return GroupLayer()
            return place(position, make)

        def resolved(identifier, usage):
            found = retrieve(identifier)
            if not found or usage not in found[0].usages():
                raise ValueError(f"Resource lacks usage {usage.name}")
            return found[0]

        def insert_smart_material(position, identifier):
            item = resolved(identifier, Usage.SMART_MATERIAL)

            def make(layer):
                if not layer:
                    raise ValueError("Smart materials are layers")
                group = GroupLayer(item.gui_name())
                child = FillLayer()
                child.container, child.parent = group.children, group
                group.children.append(child)
                return group
            return place(position, make)

        def insert_smart_mask(position, identifier):
            resolved(identifier, Usage.SMART_MASK)
            if position.kind == "stack" or (position.kind == "inside"
                                            and position.where != NodeStack.Mask):
                raise ValueError("Smart masks go in a mask stack")
            generator = place(position, lambda layer: GeneratorEffect("Mask Builder - Legacy"))
            fill = place(position, lambda layer: FillEffect("Grunge Concrete"))
            return [fill, generator]

        def insert_generator_effect(position, identifier=None):
            item = None if identifier is None else resolved(identifier, Usage.GENERATOR)

            def make(layer):
                if layer:
                    raise ValueError("Generators are effects")
                effect = GeneratorEffect(item.gui_name() if item else "Generator")
                if item is not None:
                    effect.set_source(identifier)
                return effect
            return place(position, make)

        def delete_node(node):
            if node.uid() not in self.nodes:
                raise ValueError("Unknown node")
            if sim.state == "delete-failure":
                raise RuntimeError("simulated delete failure")
            for child in node.children_nodes():
                delete_node(child)
            node.container.remove(node)
            del self.nodes[node.uid()]

        def get_node_by_uid(uid):
            if uid not in self.nodes:
                raise ValueError("Invalid node uid")
            return self.nodes[uid]

        module.colormanagement = SimpleNamespace(
            Color=lambda r, g, b, color_space=None: SimpleNamespace(
                value=(r, g, b), value_raw=(r, g, b), color_space=color_space),
            GenericColorSpace=SimpleNamespace(sRGB="sRGB", Raw="Raw", Working="Working"),
            LegacyColorSpace=SimpleNamespace(sRGB="srgb"),
        )

        @contextmanager
        def modification(name):
            self.modifying = True
            try:
                yield
            finally:
                self.modifying = False

        module.layerstack = SimpleNamespace(
            Node=Node, LayerNode=LayerNode, FillLayerNode=FillLayer, GroupLayerNode=GroupLayer,
            FillEffectNode=FillEffect, GeneratorEffectNode=GeneratorEffect,
            PaintLayerNode=PaintLayer,
            BlendingMode=BlendingMode, MaskBackground=MaskBackground, NodeStack=NodeStack,
            ProjectionMode=ProjectionMode, FilteringMode=FilteringMode, UVWrapMode=UVWrapMode,
            ShapeCropMode=ShapeCropMode, ScaleMode=ScaleMode,
            UVProjectionParams=UVProjectionParams,
            TriplanarProjectionParams=TriplanarProjectionParams,
            PlanarProjectionParams=PlanarProjectionParams,
            UVTransformationParams=UVTransformationParams, Projection3DParams=Projection3DParams,
            SymmetryAxis=SymmetryAxis, MirrorSymmetryParams=MirrorSymmetryParams,
            RadialSymmetryParams=RadialSymmetryParams,
            get_root_layer_nodes=lambda requested: list(self.layers),
            get_node_by_uid=get_node_by_uid,
            InsertPosition=SimpleNamespace(
                from_textureset_stack=lambda requested: Position("stack"),
                above_node=lambda node: Position("above", node),
                inside_node=lambda node, where: Position("inside", node, where)),
            insert_fill=insert_fill, insert_group=insert_group, insert_paint=insert_paint,
            insert_smart_material=insert_smart_material, insert_smart_mask=insert_smart_mask,
            insert_generator_effect=insert_generator_effect,
            insert_levels_effect=effect(LevelsEffectNode),
            insert_filter_effect=effect(lambda identifier=None: FilterEffectNode(
                resolved(identifier, Usage.FILTER) if identifier else None)),
            insert_anchor_point_effect=effect(lambda name: AnchorPointEffectNode(name)),
            insert_color_selection_effect=effect(ColorSelectionEffectNode, mask_only=True),
            insert_compare_mask_effect=effect(CompareMaskEffectNode, mask_only=True),
            LevelsEffectNode=LevelsEffectNode, FilterEffectNode=FilterEffectNode,
            CompareMaskEffectNode=CompareMaskEffectNode,
            ColorSelectionEffectNode=ColorSelectionEffectNode,
            AnchorPointEffectNode=AnchorPointEffectNode,
            CompareMaskEffectOperand=CompareMaskEffectOperand,
            CompareMaskEffectOperation=CompareMaskEffectOperation,
            ColorSelectionBackgroundColor=ColorSelectionBackgroundColor,
            delete_node=delete_node,
            ScopedModification=modification,
        )
        module.layerstack.ProjectionMode = ProjectionMode
        module.layerstack.FilteringMode = FilteringMode
        module.layerstack.UVWrapMode = UVWrapMode
        module.layerstack.ShapeCropMode = ShapeCropMode
        module.layerstack.ScaleMode = ScaleMode
        module.layerstack.UVTransformationParams = UVTransformationParams
        module.layerstack.Projection3DParams = Projection3DParams
        module.layerstack.SymmetryAxis = SymmetryAxis
        module.layerstack.MirrorSymmetryParams = MirrorSymmetryParams
        module.layerstack.RadialSymmetryParams = RadialSymmetryParams
        module.layerstack.UVProjectionParams = UVProjectionParams
        module.layerstack.TriplanarProjectionParams = TriplanarProjectionParams
        module.layerstack.PlanarProjectionParams = PlanarProjectionParams
        module.levels = SimpleNamespace(LevelsParamsMono=LevelsParamsMono,
                                        LevelsParamsRGB=LevelsParamsRGB)

        def open_project(*args, **kwargs):
            self.opened = True
            self.project_id += "-opened"

        def close_project():
            self.opened = False

        def create_project(mesh_file_path, mesh_map_file_paths=None, template_file_path=None,
                           settings=None):
            assert isinstance(settings, Settings)
            self.created_settings = settings
            self.created_template = template_file_path
            open_project()

        def save_copy(path, mode):
            if self.state == "save-copy-empty":
                return  # Painter returns without producing a file
            if self.state == "save-copy-failure":
                Path(path).write_bytes(b"partial")
                raise RuntimeError("simulated save failure")
            Path(path).write_bytes(b"simulated-spp")

        def save_as(path, mode):
            Path(path).write_bytes(b"simulated-spp")
            self.saved_path = str(path)

        def save_as_template(path, texture_set_name):
            if texture_set_name != "Body":
                raise ValueError("Texture Set not found")
            Path(path).write_bytes(b"simulated-spt")

        def file_path():
            if self.saved_path:
                return self.saved_path
            if self.state == "dirty-unsaved":
                return None
            if self.state.startswith("workspace"):
                return str(self.workspace.resolve() / "input.spp")
            return "simulated-original.spp"

        def save():
            assert self.state != "busy" and file_path()
            Path(file_path()).write_bytes(b"simulated-saved-spp")
            if self.state == "workspace-dirty":
                self.state = "workspace-saved"

        def busy():
            if self.loading:
                self.loading -= 1
                if not self.loading and self.reload_callback:
                    callback, self.reload_callback = self.reload_callback, None
                    callback(ReloadMeshStatus.ERROR if self.state == "reload-error"
                             else ReloadMeshStatus.SUCCESS)
                return True
            return self.state == "busy" or self.bake_running

        @dataclasses.dataclass
        class Settings:
            default_save_path: str = None
            normal_map_format: object = None
            tangent_space_mode: object = None
            project_workflow: object = None
            export_path: str = None
            default_texture_resolution: int = None
            import_cameras: bool = None

        @dataclasses.dataclass
        class MeshReloadingSettings:
            import_cameras: bool = True
            preserve_strokes: bool = True

        def reload_mesh(path, settings, callback):
            if not self.opened or busy():
                raise RuntimeError("ProjectError: no project or busy")
            assert isinstance(settings, MeshReloadingSettings) and Path(path).is_file()
            self.reload_settings = settings
            self.reload_callback = callback
            self.loading = 2

        module.project = SimpleNamespace(
            is_open=lambda: self.opened,
            get_uuid=lambda: self.project_id,
            is_busy=busy,
            is_in_edition_state=lambda: self.opened and not self.loading,
            file_path=file_path,
            needs_saving=lambda: self.state in {"dirty", "dirty-unsaved", "workspace-dirty"},
            open=open_project,
            create=create_project,
            close=close_project,
            save=save,
            save_as_copy=save_copy,
            save_as=save_as,
            save_as_template=save_as_template,
            reload_mesh=reload_mesh,
            Settings=Settings,
            MeshReloadingSettings=MeshReloadingSettings,
            ReloadMeshStatus=ReloadMeshStatus,
            ProjectWorkflow=ProjectWorkflow,
            TangentSpace=TangentSpace,
            NormalMapFormat=SimpleNamespace(OpenGL="OpenGL", DirectX="DirectX"),
            ProjectSaveMode=SimpleNamespace(Full="Full"),
        )

        dispatcher = Dispatcher()
        module.event = SimpleNamespace(
            DISPATCHER=dispatcher, BakingProcessEnded=BakingProcessEnded,
            BakingProcessProgress=BakingProcessProgress,
            ProjectEditionEntered=ProjectEditionEntered)

        combos = {"CageMode": (("Distance-based", 0), ("Automatic (experimental)", 1),
                               ("Custom file", 2)),
                  # Labels below are simulator assumptions; the payload resolves by token.
                  "FilterMethod": (("Always", 0), ("By Mesh Name", 1)),
                  "SubSampling": (("None", 0), ("Subsampling 2x2", 1), ("Subsampling 4x4", 2),
                                  ("Subsampling 8x8", 3))}

        @dataclasses.dataclass(frozen=True)
        class BakingParameters:
            material_id: int

            @staticmethod
            def from_texture_set(item):
                return BakingParameters(item.material_id)

            @staticmethod
            def from_texture_set_name(name):
                return BakingParameters(texture_set_named(name).material_id)

            def common(self):
                owner = sim.bake["owner"]
                hidden = {"MaxHeight"} if sim.state == "bake-legacy-params" else set()
                return {key: Property((owner, key), "Combobox" if key in combos else "Slider",
                                      combos.get(key, ()))
                        for key in owner.values if key not in hidden}

            def baker(self, usage):
                return {}

            @staticmethod
            def set(values):
                for prop, value in values.items():
                    key, current = prop.short_name(), prop.value()
                    if key in combos and value not in dict(combos[key]).values():
                        raise ValueError(f"Bad enum value for {key}")
                    if key == "OutputSize" and (not isinstance(value, tuple) or any(
                            type(v) is not int or not 7 <= v <= 13 for v in value)):
                        raise ValueError("OutputSize expects log2 pairs")
                    if key in {"HipolyMesh", "CageMesh"} and value and any(
                            not url.startswith("file:///") for url in value.split("|")):
                        raise ValueError(f"{key} expects file URLs")
                    if type(value) is not type(current):
                        raise ValueError(f"Bad value type for {key}")
                for prop, value in values.items():
                    prop.handle[0].values[prop.short_name()] = value

            def get_curvature_method(self):
                return sim.bake["curvature"]

            def is_textureset_enabled(self):
                return sim.bake["enabled"]

            def set_textureset_enabled(self, enable):
                sim.bake["enabled"] = enable

            def get_enabled_bakers(self):
                return list(sim.bake["bakers"])

            def set_enabled_bakers(self, usages):
                assert all(isinstance(usage, MeshMapUsage) for usage in usages)
                sim.bake["bakers"] = list(usages)

        def bake_selected():
            if sim.state == "bake-start-failure":
                raise RuntimeError("simulated bake launch failure")
            sim.bake_running = True
            sim.bake_calls += 1
            sim.stop_source = StopSource(sim)
            if sim.state == "bake-instant":
                sim.finish_bake(BakingStatus.Success)
            return sim.stop_source

        module.baking = SimpleNamespace(
            BakingParameters=BakingParameters, MeshMapUsage=MeshMapUsage,
            BakingStatus=BakingStatus, CurvatureMethod=CurvatureMethod,
            bake_selected_textures_async=bake_selected,
        )
        success, failure = SimpleNamespace(name="Success"), SimpleNamespace(name="Error")

        def parameters(config, item):
            resolved = dict(item.get("parameters", {}))
            for rule in config.get("exportParameters", []):
                if not rule.get("filter"):
                    resolved.update(rule.get("parameters", {}))
            return resolved

        def custom_plan(config, preset, folder):
            planned = {}
            for entry in config["exportList"]:
                if entry["rootPath"] != "Body":
                    raise ValueError("Invalid rootPath")
                tiles = entry.get("filter", {}).get("uvTiles") or [[0, 0]]
                for item in preset["maps"]:
                    dests = set()
                    for channel in item["channels"]:
                        kind, source = channel["srcMapType"], channel["srcMapName"]
                        valid = {"documentMap": source.lower() in DOCUMENT_MAPS,
                                 "meshMap": source in MESH_MAPS,
                                 "virtualMap": source in VIRTUAL_MAPS,
                                 "defaultMap": source in {"black", "white"}}.get(kind, False)
                        if not valid or channel["srcChannel"] not in {"L", "R", "G", "B", "A"}:
                            raise ValueError(f"Invalid map source {kind}/{source}")
                        dests.add(channel["destChannel"])
                    if dests - {"A"} not in ({"R", "G", "B"}, {"L"}):
                        raise ValueError("Invalid destination channels")
                    params = parameters(config, item)
                    fmt, depth = params.get("fileFormat"), params.get("bitDepth")
                    if depth not in FORMATS.get(fmt, ()):
                        raise ValueError(f"Unsupported {fmt} bit depth {depth}")
                    for u, v in tiles:
                        name = (item["fileName"].replace("$textureSet", "Body")
                                .replace("$mesh", "mesh").replace("$project", "project")
                                .replace("$udim", str(1001 + u + 10 * v) if entry.get("filter")
                                         else "").replace("$colorSpace", ""))
                        name = re.sub(r"[()]", "", name)
                        planned.setdefault("Body", []).append(str(folder / f"{name}.{fmt}"))
            return planned

        def plan(config):
            if type(config.get("exportShaderParams")) is not bool:
                raise ValueError("@/exportShaderParams, Expected a boolean value")
            rules = [item.get("parameters", {}) for item in config.get("exportParameters", [])
                     if not item.get("filter")]
            padding = [rule["paddingAlgorithm"] for rule in rules if "paddingAlgorithm" in rule]
            if not padding:
                raise ValueError("padding algorithm could not be resolved")
            if padding[-1] not in PADDINGS:
                raise ValueError("Unknown padding algorithm")
            if padding[-1] in {"color", "transparent", "diffusion"} and not any(
                    "dilationDistance" in rule for rule in rules):
                raise ValueError("dilation distance could not be resolved")
            for rule in rules:
                size = rule.get("sizeLog2")
                if size is not None and (type(size) is not int or not 7 <= size <= 13):
                    raise ValueError("Invalid sizeLog2")
            folder = Path(config["exportPath"])
            custom = {item["name"]: item for item in config.get("exportPresets", [])}
            if config.get("defaultExportPreset") in custom:
                return custom_plan(config, custom[config["defaultExportPreset"]], folder)
            if config.get("defaultExportPreset") != "resource://eval-preset":
                raise ValueError("Unknown export preset")
            if self.state == "empty-plan":
                return {}
            if self.state == "escape-plan":
                return {"Body": [str(folder.parent / "escaped.png")]}
            if self.state == "omitted-export":
                return {"Body": [str(folder / "Body.png"), str(folder / "Body_AO.png")]}
            return {"Body": [str(folder / "Body.png")]}

        def export(config):
            self.exported_config = config
            outputs = plan(config)
            if self.state == "omitted-export":
                outputs = {"Body": outputs["Body"][:1]}
            for paths in outputs.values():
                for path in paths:
                    Path(path).write_bytes(
                        b"" if self.state == "empty-export" else b"simulated-png"
                    )
            return SimpleNamespace(
                status=failure if self.state == "failed-export" else success,
                message="simulated export",
                textures=outputs,
            )

        def listed(config):
            self.planned_config = config
            return plan(config)

        def export_mesh(path, option):
            if Path(path).suffix not in {".usd", ".obj", ".fbx", ".dae", ".ply", ".gltf"}:
                raise ValueError("Unsupported mesh format")
            Path(path).write_bytes(b"simulated-mesh")
            self.mesh_exports.append((str(path), option.name))
            return SimpleNamespace(status=success, message="simulated mesh export")

        module.export = SimpleNamespace(
            list_predefined_export_presets=lambda: [
                SimpleNamespace(name="Eval", url="resource://eval-preset")
            ],
            list_project_textures=listed,
            export_project_textures=export,
            export_mesh=export_mesh,
            MeshExportOption=MeshExportOption,
            ExportStatus=SimpleNamespace(Success=success),
        )

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                assert self.path == "/run.json"
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                expression = base64.b64decode(request["python"], validate=True).decode()
                self.server.requests.append(len(expression))
                if self.server.owner.delay:
                    time.sleep(self.server.owner.delay)
                try:
                    result = _run_client_call(*_client_call(expression))
                except Exception as exc:  # noqa: BLE001 -- mirror the remote scripting error boundary
                    result = {"error": {"description": f"{type(exc).__name__}: {exc}"}}
                body = json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.requests = self.requests = []
        self.server.owner = self
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        if self.previous is None:
            sys.modules.pop("substance_painter", None)
        else:
            sys.modules["substance_painter"] = self.previous
