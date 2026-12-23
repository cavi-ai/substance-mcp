"""Versioned Sampler batch job model and validation."""

import re
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .. import receipts
from .names import (
    BLEND_MODES,
    IMPORT_OPTIONS,
    JOB_FILES,
    RESOURCE,
    USAGE,
    output_directory,
    plain_name,
)
from .targets import OUTPUT_KINDS, TARGETS, TEXTURE_FORMATS, target

CONTROL = re.compile(r"[\x00-\x1f\x7f]")

PlainName = Annotated[str, Field(min_length=1, max_length=96)]
ResourceName = Annotated[str, Field(min_length=1, max_length=128)]
UsageName = Annotated[str, StringConstraints(pattern=USAGE.pattern)]
UsageLabel = Annotated[str, Field(min_length=1, max_length=64)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_$][A-Za-z0-9_.$]{0,63}$")]
TargetName = Literal[tuple(TARGETS)]
OutputKind = Literal["sbsar", "textures"]
TextureFormat = Literal["png", "tga", "tif", "exr"]
ParameterValue = bool | int | float | str | list[bool | int | float | str]


class JobValidationError(ValueError):
    """Raised when a job file is not a valid batch job."""


def relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or CONTROL.search(value):
        raise ValueError("path must be a non-empty printable string")
    value = value.replace("\\", "/")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ValueError("path must stay inside the workspace")
    if ":" in path.parts[0]:
        raise ValueError("path must be relative")
    return value


def output_path(value: str) -> str:
    """A new directory the job creates: a safe relative path of portable file names."""
    return output_directory(relative_path(value))


def optional(check):
    """Lift a validator so that None passes through."""
    return lambda value: None if value is None else check(value)


def usage_label(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 64 or CONTROL.search(value):
        raise ValueError("usage label must be a short printable string")
    return value


def resource_name(value: str) -> str:
    value = value.strip()
    if not RESOURCE.fullmatch(value) or value.startswith("-"):
        raise ValueError("resource name must be printable")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssetSpec(StrictModel):
    name: PlainName
    model: Literal["asm", "openpbr"] = "asm"
    preset: ResourceName | None = None

    _name = field_validator("name")(plain_name)
    _preset = field_validator("preset")(optional(resource_name))


class ProjectSpec(StrictModel):
    name: PlainName | None = None
    source: str | None = None
    assets: Annotated[list[PlainName], Field(min_length=1, max_length=64)] | None = None
    asset: AssetSpec | None = None

    _name = field_validator("name")(optional(plain_name))
    _source = field_validator("source")(optional(relative_path))
    _assets = field_validator("assets")(lambda values: None if values is None else [
        plain_name(item) for item in values
    ])

    @model_validator(mode="after")
    def project_rules(self):
        if self.source is not None:
            if self.asset is not None:
                raise ValueError("source projects cannot declare project.asset")
        elif self.name is None:
            raise ValueError("name is required for a new project")
        if self.assets is not None and self.source is None:
            raise ValueError("assets is only valid with source")
        if self.assets is not None and len(set(self.assets)) != len(self.assets):
            raise ValueError("assets must be unique")
        return self


class AssetStep(StrictModel):
    """A step that acts on an asset that must already exist in the project."""


class ImportImages(AssetStep):
    action: Literal["import_images"]
    asset: PlainName
    images: Annotated[list[str], Field(min_length=1, max_length=256)]
    position: Annotated[int, Field(ge=0, le=100000)] = 0
    import_option: Literal[IMPORT_OPTIONS] = "use_as_bitmap"
    insert_above: bool = False

    _asset = field_validator("asset")(plain_name)
    _images = field_validator("images")(lambda values: [relative_path(item) for item in values])


class ImportTextures(AssetStep):
    action: Literal["import_textures"]
    asset: PlainName
    images: Annotated[dict[UsageName, str], Field(min_length=1, max_length=64)]
    position: Annotated[int, Field(ge=0, le=100000)] = 0
    insert_above: bool = True

    _asset = field_validator("asset")(plain_name)
    _images = field_validator("images")(lambda values: {
        usage: relative_path(item) for usage, item in values.items()
    })


class CreateAsset(StrictModel):
    action: Literal["create_asset"]
    name: PlainName
    model: Literal["asm", "openpbr"] = "asm"
    preset: ResourceName | None = None
    empty: bool = False

    _name = field_validator("name")(plain_name)
    _preset = field_validator("preset")(optional(resource_name))


class SetMetadata(AssetStep):
    action: Literal["set_metadata"]
    asset: PlainName
    author: Annotated[str | None, Field(max_length=128)] = None
    category: Annotated[str | None, Field(max_length=128)] = None
    description: Annotated[str | None, Field(max_length=1024)] = None
    tags: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=64)] | None = None
    physical_size: tuple[float, float, float] | None = None
    custom_metadata: Annotated[
        dict[str, bool | int | float | str | None], Field(max_length=64)
    ] | None = None

    _asset = field_validator("asset")(plain_name)

    @model_validator(mode="after")
    def has_values(self):
        if all(value is None for value in (
            self.author, self.category, self.description, self.tags,
            self.physical_size, self.custom_metadata,
        )):
            raise ValueError("set_metadata needs at least one field")
        return self


class ActivateChannels(AssetStep):
    action: Literal["activate_channels"]
    asset: PlainName
    channels: Annotated[list[UsageName], Field(min_length=1, max_length=64)]

    _asset = field_validator("asset")(plain_name)


class DeactivateChannels(AssetStep):
    action: Literal["deactivate_channels"]
    asset: PlainName
    channels: Annotated[list[UsageName], Field(min_length=1, max_length=64)]

    _asset = field_validator("asset")(plain_name)


class SetChannels(AssetStep):
    action: Literal["set_channels"]
    asset: PlainName
    layer: ResourceName
    position: Annotated[int | None, Field(ge=0, le=100000)] = None
    applies_to: Annotated[list[UsageLabel], Field(min_length=1, max_length=64)] | None = None
    blend_applies_to: Annotated[list[UsageLabel], Field(min_length=1, max_length=64)] | None = None

    _asset = field_validator("asset")(plain_name)
    _layer = field_validator("layer")(resource_name)
    _applies = field_validator("applies_to")(lambda values: None if values is None else [
        usage_label(item) for item in values
    ])
    _blend = field_validator("blend_applies_to")(lambda values: None if values is None else [
        usage_label(item) for item in values
    ])

    @model_validator(mode="after")
    def has_channels(self):
        if self.applies_to is None and self.blend_applies_to is None:
            raise ValueError("set_channels needs applies_to or blend_applies_to")
        return self


class SetBlendParameters(AssetStep):
    action: Literal["set_blend_parameters"]
    asset: PlainName
    layer: ResourceName
    position: Annotated[int | None, Field(ge=0, le=100000)] = None
    parameters: Annotated[dict[Identifier, ParameterValue], Field(min_length=1, max_length=64)]

    _asset = field_validator("asset")(plain_name)
    _layer = field_validator("layer")(resource_name)


class InsertFilter(AssetStep):
    action: Literal["insert_filter"]
    asset: PlainName
    filter: ResourceName
    position: Annotated[int, Field(ge=0, le=100000)] = 0
    insert_above: bool = True

    _asset = field_validator("asset")(plain_name)
    _filter = field_validator("filter")(resource_name)


class InsertMaterial(AssetStep):
    action: Literal["insert_material"]
    asset: PlainName
    material: ResourceName
    position: Annotated[int, Field(ge=0, le=100000)] = 0
    blend_mode: Literal[BLEND_MODES] = "blend_normal"
    insert_above: bool = True

    _asset = field_validator("asset")(plain_name)
    _material = field_validator("material")(resource_name)


class SetParameters(AssetStep):
    action: Literal["set_parameters"]
    asset: PlainName
    layer: ResourceName
    position: Annotated[int | None, Field(ge=0, le=100000)] = None
    parameters: Annotated[dict[Identifier, ParameterValue], Field(min_length=1, max_length=64)]

    _asset = field_validator("asset")(plain_name)
    _layer = field_validator("layer")(resource_name)


class Exposure(StrictModel):
    parameter: Annotated[str, Field(min_length=1, max_length=128)]
    label: Annotated[str, Field(min_length=1, max_length=128)]
    group: Annotated[str, Field(max_length=128)] = ""

    @field_validator("parameter", "label")
    @classmethod
    def not_blank(cls, value: str, info: ValidationInfo):
        if not value.strip():
            raise ValueError(f"{info.field_name} must not be empty or whitespace")
        return value


class Expose(AssetStep):
    action: Literal["expose"]
    asset: PlainName
    layer: ResourceName
    position: Annotated[int | None, Field(ge=0, le=100000)] = None
    exposures: Annotated[list[Exposure], Field(min_length=1, max_length=64)]

    _asset = field_validator("asset")(plain_name)
    _layer = field_validator("layer")(resource_name)


class ApplyPreset(AssetStep):
    action: Literal["apply_preset"]
    asset: PlainName
    layer: ResourceName
    position: Annotated[int | None, Field(ge=0, le=100000)] = None
    preset: ResourceName

    _asset = field_validator("asset")(plain_name)
    _layer = field_validator("layer")(resource_name)
    _preset = field_validator("preset")(resource_name)


class RemoveLayer(AssetStep):
    action: Literal["remove_layer"]
    asset: PlainName
    layer: ResourceName
    position: Annotated[int | None, Field(ge=0, le=100000)] = None
    confirm: Literal[True]

    _asset = field_validator("asset")(plain_name)
    _layer = field_validator("layer")(resource_name)


class ImportResource(StrictModel):
    action: Literal["import_resource"]
    path: str
    resources: Annotated[list[ResourceName], Field(min_length=1, max_length=64)] | None = None

    _path = field_validator("path")(relative_path)
    _resources = field_validator("resources")(lambda values: None if values is None else [
        resource_name(item) for item in values
    ])


class Export(StrictModel):
    action: Literal["export"]
    asset: PlainName | None = None
    assets: Annotated[list[PlainName], Field(min_length=1, max_length=64)] | None = None
    all_assets: bool = False
    target: TargetName = "generic"
    preset: ResourceName | None = None
    outputs: Annotated[list[OutputKind], Field(min_length=1, max_length=2)] = Field(
        default_factory=lambda: list(OUTPUT_KINDS)
    )
    resolution: Annotated[int | None, Field(ge=64, le=8192)] = None
    texture_format: TextureFormat = "png"
    channels: Annotated[list[UsageName], Field(min_length=1, max_length=64)] | None = None
    directory: str = "exports"
    wait_seconds: Annotated[int, Field(ge=1, le=3600)] = 600

    _asset = field_validator("asset")(optional(plain_name))
    _assets = field_validator("assets")(lambda values: None if values is None else [
        plain_name(item) for item in values
    ])
    _preset = field_validator("preset")(optional(resource_name))
    _directory = field_validator("directory")(output_path)

    @field_validator("outputs")
    @classmethod
    def unique_outputs(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("outputs must be unique")
        return values

    @model_validator(mode="after")
    def one_asset_selector(self):
        selected = int(self.asset is not None) + int(self.assets is not None) + int(self.all_assets)
        if selected != 1:
            raise ValueError("export needs exactly one of asset, assets or all_assets")
        if self.channels is not None and len(set(self.channels)) != len(self.channels):
            raise ValueError("channels must be unique")
        return self


Step = Annotated[
    ImportImages | ImportTextures | CreateAsset | SetMetadata | ActivateChannels
    | DeactivateChannels | InsertFilter | InsertMaterial | SetParameters | Expose
    | ApplyPreset
    | SetChannels | SetBlendParameters | RemoveLayer | ImportResource | Export,
    Field(discriminator="action"),
]


class Job(StrictModel):
    schema_version: Literal[1] = Field(alias="schema")
    directory: str
    project: ProjectSpec
    steps: Annotated[list[Step], Field(min_length=1, max_length=64)]

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    _directory = field_validator("directory")(output_path)

    @model_validator(mode="after")
    def references(self):
        strict_assets = True
        known = set()
        if self.project.source is not None:
            if self.project.assets is None:
                strict_assets = False
            else:
                known = set(self.project.assets)
        elif self.project.asset is not None:
            if self.project.asset.name == self.project.name:
                raise ValueError("project asset name must differ from the project name")
            known.add(self.project.asset.name)
        project_name = self.project.name
        if project_name is None:
            # Source jobs copy the project under its own file stem.
            project_name = plain_name(PurePosixPath(self.project.source).stem)
        reserved = {item.casefold() for item in (*JOB_FILES, f"{project_name}.ssa")}
        directories = set()
        exports = 0
        for index, step in enumerate(self.steps):
            if isinstance(step, CreateAsset):
                if strict_assets and step.name in known:
                    raise ValueError(f"asset {step.name!r} is created twice")
                known.add(step.name)
                continue
            if isinstance(step, Export):
                exports += 1
                if step.directory.split("/", 1)[0].casefold() in reserved:
                    raise ValueError(
                        f"export directory {step.directory!r} collides with a job file"
                    )
                # Folded: macOS and Windows volumes treat Exports and exports as one folder.
                if step.directory.casefold() in directories:
                    raise ValueError(f"export directory {step.directory!r} is reused")
                directories.add(step.directory.casefold())
                names = ([step.asset] if step.asset else []) + (step.assets or [])
                if strict_assets:
                    for name in names:
                        if name not in known:
                            raise ValueError(
                                f"export references asset {name!r} before it is created"
                            )
                    if step.all_assets and not known:
                        raise ValueError("all_assets export needs at least one asset")
                continue
            if (
                isinstance(step, AssetStep)
                and strict_assets
                and step.asset not in known
            ):
                raise ValueError(
                    f"step {index} references asset {step.asset!r} before it is created"
                )
        if exports == 0:
            raise ValueError("job needs at least one export step")
        return self


def photo_to_material_job(
    image: str,
    directory: str,
    *,
    asset: str = "PhotoPBR",
    project: str = "Photo PBR",
    import_option: str = "image_to_material_B2M",
    target: str = "unreal",
    resolution: int = 2048,
) -> dict:
    """A batch job that turns one photo into a material with Sampler Image to Material."""
    if import_option not in IMPORT_OPTIONS:
        raise ValueError(f"import_option must be one of: {', '.join(IMPORT_OPTIONS)}")
    return {
        "schema": 1,
        "directory": output_path(directory),
        "project": {"name": plain_name(project)},
        "steps": [
            {"action": "create_asset", "name": plain_name(asset), "empty": True},
            {"action": "import_images", "asset": plain_name(asset),
             "images": [relative_path(image)], "position": 0,
             "import_option": import_option},
            {"action": "insert_filter", "asset": plain_name(asset),
             "filter": "Tiling", "position": 1},
            {"action": "set_parameters", "asset": plain_name(asset),
             "layer": "Tiling", "parameters": {"Threshold": 0.1}},
            {"action": "export", "asset": plain_name(asset), "target": target,
             "resolution": resolution},
        ],
    }


def load_job(path) -> Job:
    try:
        data = receipts.read_json(path)
    except (OSError, ValueError) as exc:
        raise JobValidationError(f"cannot read job: {exc}") from exc
    try:
        return Job.model_validate(data)
    except ValueError as exc:
        raise JobValidationError(str(exc)) from exc


def job_schema() -> dict:
    return Job.model_json_schema(by_alias=True)


def input_paths(job: Job) -> list[str]:
    found = [job.project.source] if job.project.source is not None else []
    for step in job.steps:
        if isinstance(step, ImportImages):
            found.extend(step.images)
        elif isinstance(step, ImportTextures):
            found.extend(step.images.values())
        elif isinstance(step, ImportResource):
            found.append(step.path)
    return sorted(set(found))


def validate_paths(job: Job, workspace) -> dict:
    root = workspace.expanduser().resolve(strict=True)
    directory = (root / job.directory).resolve()
    if directory == root or not directory.is_relative_to(root):
        raise JobValidationError("job directory must remain inside the workspace")
    if directory.exists():
        raise JobValidationError("job directory already exists; choose a new directory")
    if not directory.parent.is_dir():
        raise JobValidationError("job directory parent must exist")
    if job.project.source is not None:
        source = (root / job.project.source).resolve()
        if (
            not source.is_relative_to(root)
            or not source.is_file()
            or source.suffix.lower() != ".ssa"
        ):
            raise JobValidationError(
                "project source must be an existing .ssa inside the workspace"
            )
    for name in input_paths(job):
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise JobValidationError(f"input {name!r} must be an existing workspace file")
    for step in job.steps:
        if isinstance(step, Export):
            target(step.target)
            if step.texture_format not in TEXTURE_FORMATS:
                raise JobValidationError(f"unsupported texture format {step.texture_format}")
    return {
        "directory": directory.relative_to(root).as_posix(),
        "project": job.project.name,
        "assets": [job.project.asset.name] if job.project.asset else [],
        "inputs": input_paths(job),
        "steps": [step.action for step in job.steps],
    }
