import subprocess
import tempfile


def _capture(ssa, root, args) -> dict:
    project = _open(ssa, root, args.get("project"))
    if project is None:
        raise ValueError("project is required for action=capture")
    asset = _find_asset(ssa, args.get("asset"))
    size = args.get("image_size", [512, 512])
    if (not isinstance(size, (list, tuple)) or len(size) != 2
            or any(type(item) is not int or not 64 <= item <= 4096 for item in size)):
        raise ValueError("image_size must be two integers from 64 to 4096")
    if not hasattr(ssa, "render_scene"):
        raise RuntimeError("This Sampler build has no render_scene capture API")
    with new_output_directory(root, args.get("directory")) as folder:
        path = folder / "viewport.png"
        ssa.render_scene(asset, str(path), [int(size[0]), int(size[1])])
        ssa.wait_for_computation()
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError("Sampler render_scene wrote no viewport image")
        preview = rel(root, path)
        return {
            "project": rel(root, project),
            "asset": _jsonable(_get(asset, "name")),
            "path": preview,
            "preview": preview,
            "directory": rel(root, folder),
        }


def _run_export(ssa, asset, options):
    class ExportController(ssa.ExportController):
        failure = None

        def on_failed(self):
            self.failure = "failed"

        def on_canceled(self):
            self.failure = "canceled"

    controller = ExportController()
    asset.export_material(**options, controller=controller)
    controller.wait()
    if controller.failure:
        raise RuntimeError(f"Sampler export {controller.failure}")


def _export(ssa, root, args) -> dict:
    started = time.monotonic()
    fmt = args.get("format", "sbsar")
    wait_seconds = args.get("wait_seconds", 600)
    if type(wait_seconds) not in (int, float) or not 1 <= wait_seconds <= 3600:
        raise ValueError("wait_seconds must be between 1 and 3600")
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"format must be one of: {', '.join(EXPORT_FORMATS)}")
    target_name = args.get("target")
    target = targets.target(target_name) if target_name is not None else None
    if target is not None and fmt in ("sbsar", "sbs"):
        raise ValueError("target exports textures; use png, tga, tif or exr")
    material_type = args.get("material_type", "standard")
    if material_type not in MATERIAL_TYPES:
        raise ValueError(f"material_type must be one of: {', '.join(MATERIAL_TYPES)}")
    resolution = args.get("resolution")
    if resolution is not None and (type(resolution) is not int or not 64 <= resolution <= 8192):
        raise ValueError("resolution must be an integer from 64 to 8192")
    channels = args.get("channels")
    if channels is not None:
        if not isinstance(channels, list) or not channels or len(channels) > 64:
            raise ValueError("channels must be a non-empty list of at most 64 names")
        for item in channels:
            if not isinstance(item, str) or not USAGE.fullmatch(item):
                raise ValueError(f"Invalid channel name: {item}")
    preset_name = args.get("preset")
    if preset_name is not None:
        preset_name = _resource_label(preset_name, "preset")
    elif target is not None:
        preset_name = target.preset
    asset_name = args.get("asset")
    asset_name = _name(asset_name, "asset") if asset_name else None
    project = _open(ssa, root, args.get("project"))
    if project is None:
        raise ValueError("project is required for action=export")
    asset = _find_asset(ssa, asset_name)
    preset = (
        _resource("Export preset", preset_name, ssa.get_export_presets)
        if preset_name else None
    )
    directory_name = args.get("directory")
    if not isinstance(directory_name, str) or not directory_name:
        raise ValueError("directory is required for action=export")
    dry_run = bool(args.get("dry_run", True))
    plan = {
        "project": rel(root, project),
        "asset": _jsonable(_get(asset, "name")),
        "directory": directory_name,
        "format": fmt,
        "target": target_name,
        "material_type": material_type,
        "preset": preset_name,
        "channels": channels,
        "resolution": resolution,
        "wait_seconds": wait_seconds,
        "dry_run": dry_run,
    }
    if dry_run:
        return {**plan, "files": []}
    with new_output_directory(root, directory_name) as destination:
        ssa.wait_for_computation()
        options = {
            "path": str(destination),
            "format": getattr(ssa.MaterialExportFormat, fmt),
            "material_type": getattr(ssa.MaterialType, material_type),
            "channels": channels or [],
            "subfolder": bool(args.get("subfolder", False)),
        }
        if preset is not None:
            options["preset"] = preset
        if resolution:
            options["w_resolution"] = resolution
            options["h_resolution"] = resolution
        metadata, custom, groups = _groups(asset)
        public_custom = {key: value for key, value in custom.items() if key != _GROUP_KEY}
        try:
            if _GROUP_KEY in custom:
                metadata.custom_metadata = public_custom
            if groups and fmt == "sbsar":
                with tempfile.TemporaryDirectory(prefix=".cavi-groups-", dir=destination) as stage:
                    options["path"] = stage
                    options["format"] = ssa.MaterialExportFormat.sbs
                    _run_export(ssa, asset, options)
                    staged = _wait_files(Path(stage), wait_seconds, ())
                    sources = [path for path in staged if path.suffix.lower() == ".sbs"]
                    if len(sources) != 1:
                        raise RuntimeError(
                            "Sampler did not produce exactly one SBS for grouped export")
                    source = sources[0]
                    if _annotate_groups(source, groups):
                        cooker = _APP.get("cooker")
                        if not cooker:
                            raise RuntimeError("Grouped SBSAR export requires Designer sbscooker; "
                                               "set CAVI_DESIGNER_APP or CAVI_DESIGNER_BIN_DIR")
                        cook_dir = destination / source.parent.relative_to(stage)
                        cook_dir.mkdir(parents=True, exist_ok=True)
                        result = subprocess.run([cooker, "--inputs", str(source), "--output-path",
                                                 str(cook_dir)], capture_output=True, text=True,
                                                timeout=wait_seconds, check=False)
                        if result.returncode:
                            detail = (result.stderr or result.stdout)[-4096:]
                            raise RuntimeError(f"sbscooker failed: {detail}")
                        cooked = cook_dir / f"{source.stem}.sbsar"
                        if not cooked.is_file() or not cooked.stat().st_size:
                            raise RuntimeError("sbscooker did not produce the expected SBSAR")
                    else:
                        options["path"] = str(destination)
                        options["format"] = ssa.MaterialExportFormat.sbsar
                        _run_export(ssa, asset, options)
            else:
                _run_export(ssa, asset, options)
                if groups and fmt == "sbs":
                    files = _wait_files(destination, wait_seconds, ())
                    for source in files:
                        if source.suffix.lower() == ".sbs":
                            _annotate_groups(source, groups)
        finally:
            if _GROUP_KEY in custom:
                metadata.custom_metadata = custom
        expected = ()
        if target is not None and channels is None and preset_name == target.preset:
            # Only the target's own preset promises its map set.
            expected = target.maps
        files = _wait_files(destination, wait_seconds, expected)
        manifest_path = receipts.write_manifest(
            destination, "sampler", "export", root, inputs=[project], outputs=files,
            parameters=plan, seconds=time.monotonic() - started,
            version=_APP["version"],
        )
    return {
        **plan,
        "directory": rel(root, destination),
        "files": [rel(root, item) for item in files],
        "manifest": rel(root, manifest_path),
    }

def _job_export(ssa, root: Path, job_dir: Path, project: str, step: dict) -> dict:
    base = (job_dir / step.get("directory", "exports")).resolve()
    if base != job_dir and not base.is_relative_to(job_dir):
        raise ValueError("export directory must stay inside the job directory")
    base.mkdir(parents=True, exist_ok=True)
    if step.get("asset"):
        names = [step["asset"]]
    elif step.get("assets"):
        names = list(dict.fromkeys(step["assets"]))
    elif step.get("all_assets"):
        names = list(dict.fromkeys(
            _get(item, "name") for item in ssa.get_project_assets() if item.get_layers()
        ))
    else:
        raise ValueError("export needs asset, assets or all_assets")
    if not names:
        raise ValueError("export selected no assets")
    target_name = step.get("target", "generic")
    targets.target(target_name)
    preset = step.get("preset")
    if preset is None:
        preset = targets.preset_for(target_name)
    directories, owners = {}, {}
    for name in names:
        slug = _slug(name)
        # Compare case-insensitively: macOS and Windows volumes would merge the folders.
        owner = owners.setdefault(slug.casefold(), name)
        if owner != name:
            raise ValueError(
                f"Assets {owner!r} and {name!r} share export directory {slug!r}"
            )
        directories[name] = slug
    rows = []
    for name in names:
        asset_dir = base / directories[name]
        asset_dir.mkdir(parents=True, exist_ok=True)
        for kind in step.get("outputs") or ["sbsar", "textures"]:
            directory = rel(root, asset_dir / kind)
            if kind == "sbsar":
                result = _export(ssa, root, {
                    "project": project, "asset": name, "directory": directory,
                    "format": "sbsar", "wait_seconds": step.get("wait_seconds", 600),
                    "dry_run": False,
                })
            else:
                values = {
                    "project": project, "asset": name, "directory": directory,
                    "format": step.get("texture_format", "png"), "target": target_name,
                    "wait_seconds": step.get("wait_seconds", 600), "dry_run": False,
                }
                if preset is not None:
                    values["preset"] = preset
                if step.get("channels"):
                    values["channels"] = step["channels"]
                if step.get("resolution"):
                    values["resolution"] = step["resolution"]
                result = _export(ssa, root, values)
            rows.append({"kind": kind, **result})
    return {
        "target": target_name, "preset": preset, "assets": names, "outputs": rows,
    }

