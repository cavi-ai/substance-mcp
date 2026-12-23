def _status(operation, params, workspace, root):
    import substance_painter
    from substance_painter import project

    opened = project.is_open()
    busy = project.is_busy()
    reload = vars(substance_painter).get(RELOAD_ATTR) or {}
    bake = vars(substance_painter).get(BAKE_ATTR) or {}
    return {
        "connected": True,
        "api_version": str(substance_painter.__version__),
        "open": opened,
        "file": project.file_path() if opened else None,
        "needs_saving": project.needs_saving() if opened else False,
        "busy": busy,
        "edition_state": bool(project.is_in_edition_state()) if opened else False,
        "baking": bool(bake.get("running")) and reconcile_bake(bake, busy),
        "mesh_reload": {key: reload.get(key) for key in ("pending", "status", "path")}
        if reload else None,
        "workspace": str(Path(workspace)),
        "workspace_exists": Path(workspace).is_dir(),
    }

def _open_or_create(operation, params, workspace, root):
    import substance_painter
    from substance_painter import project

    if project.is_open():
        raise RuntimeError("A project is already open; close it in Painter before replacing it")
    # A mesh reload result describes the previous project.
    vars(substance_painter).pop(RELOAD_ATTR, None)
    if operation == "open_project":
        path = workspace_paths.input_file(root(), required(params, "path"), {".spp"})
        project.open(str(path))
        return {"requested": operation, "path": str(path), "loading_may_be_pending": True}
    path = workspace_paths.input_file(root(), required(params, "path"), MESH_EXTENSIONS)
    normal = params.get("normal_map_format", "OpenGL")
    if normal not in NORMAL_MAP_FORMATS:
        raise ValueError("normal_map_format must be OpenGL or DirectX")
    resolution = texture_resolution(params.get("default_texture_resolution"))
    udim = flag(params, "udim", False)
    per_fragment = flag(params, "tangent_space_per_fragment", False)
    template = params.get("template")
    template = (None if template is None
                else workspace_paths.input_file(root(), template, {".spt"}))
    settings = project.Settings(
        normal_map_format=getattr(project.NormalMapFormat, normal),
        default_texture_resolution=resolution,
        project_workflow=project.ProjectWorkflow.UVTile if udim else None,
        tangent_space_mode=project.TangentSpace.PerFragment if per_fragment else None,
    )
    project.create(mesh_file_path=str(path), settings=settings,
                   template_file_path=None if template is None else str(template))
    return {"requested": operation, "path": str(path), "loading_may_be_pending": True,
            "normal_map_format": normal, "default_texture_resolution": resolution,
            "udim": udim, "tangent_space_per_fragment": per_fragment,
            "template": None if template is None else str(template)}

def _close(operation, params, workspace, root):
    import substance_painter
    from substance_painter import project

    if not project.is_open():
        return {"closed": True, "already_closed": True}
    if project.is_busy():
        raise RuntimeError("Painter must be idle before closing a project")
    if project.file_path() != required(params, "expected_file", (str, type(None))):
        raise RuntimeError("The open project changed; inspect status before closing it")
    discard = params.get("discard_unsaved", False)
    if type(discard) is not bool:
        raise ValueError("discard_unsaved must be a boolean")
    if project.needs_saving() and not discard:
        raise RuntimeError("Project has unsaved changes; save it or explicitly discard them")
    project.close()
    vars(substance_painter).pop(RELOAD_ATTR, None)
    return {"closed": not project.is_open()}

def _reload_mesh(operation, params, workspace, root):
    import substance_painter
    from substance_painter import project

    path = workspace_paths.input_file(root(), required(params, "path"), MESH_EXTENSIONS)
    preserve = flag(params, "preserve_strokes", True)
    state = shared(substance_painter, RELOAD_ATTR)

    def loaded(status, state=state):
        state.update(pending=False, status=getattr(status, "name", str(status)))

    state.update(pending=True, status=None, path=str(path))
    try:
        project.reload_mesh(str(path), project.MeshReloadingSettings(preserve_strokes=preserve),
                            loaded)
    except Exception:
        state.update(pending=False, status="NOT_STARTED")
        raise
    return {"requested": operation, "path": str(path), "preserve_strokes": preserve,
            "loading_may_be_pending": True,
            "next": "project wait_ready, then painter_status mesh_reload"}

def _texture_sets(operation, params, workspace, root):
    from substance_painter import textureset

    sets = []
    for item in textureset.all_texture_sets():
        resolution = item.get_resolution()
        sets.append({
            "name": item.name(),
            "resolution": {"width": resolution.width, "height": resolution.height},
            "uv_tiles": [[tile.u, tile.v] for tile in item.all_uv_tiles()]
            if item.has_uv_tiles() else None,
            "channels": {
                channel.name: value.format().name for channel, value
                in textureset.Stack.from_name(item.name()).all_channels().items()
            },
        })
    return {"texture_sets": sets}

def _texture_set_settings(operation, params, workspace, root):
    from substance_painter import textureset

    stack = textureset.Stack.from_name(required(params, 'texture_set'))
    channels = stack.all_channels()
    formats = params.get('channel_formats') or {}
    if not isinstance(formats, dict) or len(formats) > 64:
        raise ValueError('channel_formats must be a channel-name to format map')
    resolved = []
    for name, value in formats.items():
        channel_type = getattr(textureset.ChannelType, name, None)
        channel_format = getattr(textureset.ChannelFormat, value, None)
        if channel_type not in channels or channel_format is None:
            raise ValueError(f'Unknown channel or format: {name}={value}')
        if channels[channel_type].is_color() != (value.startswith('RGB') or value == 'sRGB8'):
            raise ValueError(f'Format does not match channel components: {name}={value}')
        resolved.append((channels[channel_type], channel_format))
    resolution = texture_resolution(params.get('resolution'))
    maps = params.get('mesh_maps') or {}
    if not isinstance(maps, dict):
        raise ValueError('mesh_maps must be a mesh-map to workspace-image map')
    for label in maps:
        if label not in BAKE_MAPS:
            raise ValueError(f"Unknown mesh map {label}; use {', '.join(BAKE_MAPS)}")
    before = _texture_sets(operation, params, workspace, root)
    try:
        for channel, channel_format in resolved:
            channel.edit(channel_format)
        if resolution is not None:
            stack.material().set_resolution(textureset.Resolution(resolution, resolution))
    except Exception as exc:
        raise RuntimeError(f'Texture settings may be partially applied: {exc}; '
                           'inspect before retry') from exc
    if maps:
        assign_mesh_maps(stack.material(), maps, root)
    name = stack.material().name()
    return {**_texture_sets(operation, params, workspace, root), 'before': before['texture_sets'],
            'mesh_maps': mesh_maps(textureset, {name})[name]}

def _initialize_channels(operation, params, workspace, root):
    from substance_painter import textureset

    for stack in (s for material in textureset.all_texture_sets() for s in material.all_stacks()):
        for channel in stack.all_channels().values():
            if channel.bit_depth() < 16:
                fmt = ('RGB' if channel.is_color() else 'L') + '16'
                channel.edit(getattr(textureset.ChannelFormat, fmt))
    return _texture_sets(operation, params, workspace, root)

def _save(operation, params, workspace, root):
    from substance_painter import project

    path = project.file_path()
    if not path:
        raise RuntimeError("Project was never saved; use save_copy or save it in Painter")
    if not Path(path).resolve().is_relative_to(root()):
        raise RuntimeError("Project file is outside the workspace; save it in Painter")
    project.save()
    return {"saved": True, "file": project.file_path(), "needs_saving": project.needs_saving()}

def _receipted(operation, params, root, filename, write, extra=None):
    """Have Painter write one file into a new workspace directory beside a receipt."""
    folder = workspace_paths.output_path(root(), required(params, "directory"))
    started = time.monotonic()
    with new_output_directory(folder):
        path = folder / filename
        write(path)
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"Painter did not produce {filename}")
        manifest = receipts.build(
            "painter", operation, root(), outputs=[path],
            parameters={"directory": params["directory"], **(extra or {})},
            seconds=time.monotonic() - started, version=_painter_version(),
        )
        manifest_path = receipts.write(folder, manifest)
    return {"path": str(path), "bytes": path.stat().st_size, "manifest": str(manifest_path)}

def _save_copy(operation, params, workspace, root):
    from substance_painter import project

    return _receipted(operation, params, root, "project.spp", lambda path: project.save_as_copy(
        str(path), project.ProjectSaveMode.Full))

def _save_as(operation, params, workspace, root):
    from substance_painter import project

    return _receipted(operation, params, root, "project.spp", lambda path: project.save_as(
        str(path), project.ProjectSaveMode.Full))

def _save_template(operation, params, workspace, root):
    from substance_painter import project, textureset

    name = textureset.get_active_stack().material().name()
    filename = re.sub(r"[^A-Za-z0-9_.-]", "_", name).lstrip(".") or "template"
    result = _receipted(operation, params, root, filename + ".spt",
                        lambda path: project.save_as_template(str(path), name),
                        {"texture_set": name})
    return {**result, "texture_set": name}

def _update_resources(operation, params, workspace, root):
    from substance_painter import resource

    outdated = resource.list_project_outdated_resources()
    replace_resources(resource, outdated)
    return {"updated": [{"old": old.url(), "new": new.url()} for old, new in outdated.items()]}

def _display(operation, params, workspace, root):
    from substance_painter import display, resource

    changes = params.get("display") or {}
    if not isinstance(changes, dict) or set(changes) - {"environment", "color_lut",
                                                         "tone_mapping"}:
        raise ValueError("display takes environment, color_lut and tone_mapping")
    plan = [(key, find_resource(resource, changes[key], key).identifier())
            for key in ("environment", "color_lut") if key in changes]
    if "tone_mapping" in changes:
        members = display.ToneMappingFunction.__members__
        if not isinstance(changes["tone_mapping"], str) or changes["tone_mapping"] not in members:
            raise ValueError(f"tone_mapping must be one of {', '.join(members)}")
        plan.append(("tone_mapping", members[changes["tone_mapping"]]))
    before = display_state(display)
    done = []
    try:
        for key, value in plan:
            getattr(display, DISPLAY_SETTERS[key])(value)
            done.append(key)
    except Exception as exc:
        restored = "previous display restored"
        for key in reversed(done):
            try:
                if before[key] is not None:
                    getattr(display, DISPLAY_SETTERS[key])(before[key])
            except Exception as restore_error:  # noqa: BLE001 -- report native partial effects
                restored = f"restoring {key} failed ({restore_error}); inspect display settings"
        raise RuntimeError(f"display failed ({type(exc).__name__}: {exc}); {restored}") from exc
    after = display_state(display)
    return {"environment": after["environment"] and after["environment"].url(),
            "color_lut": after["color_lut"] and after["color_lut"].url(),
            "tone_mapping": after["tone_mapping"] and after["tone_mapping"].name}

