def bake_state(module):
    state = shared(module, BAKE_ATTR)
    if not state.get("connected"):
        from substance_painter import event

        def ended(evt, state=state):
            state.update(running=False, status=getattr(evt.status, "name", str(evt.status)),
                         ended=time.monotonic(), stop=None)

        def progress(evt, state=state):
            state.update(progress=float(evt.progress), progress_at=time.monotonic())

        event.DISPATCHER.connect_strong(event.BakingProcessEnded, ended)
        event.DISPATCHER.connect_strong(event.BakingProcessProgress, progress)
        state.update(connected=True, running=False, status=None)
    return state

def reconcile_bake(state, busy):
    """True while a bake is running; clears one whose end event was lost.

    Painter reporting idle, with no progress since, for BAKE_GRACE_SECONDS means the bake
    is over even though BakingProcessEnded never reached us.
    """
    if not state.get("running"):
        return False
    now = time.monotonic()
    if busy:
        state["busy_at"] = now
        return True
    latest = max(state.get(key) or 0.0 for key in ("started", "busy_at", "progress_at"))
    if now - latest < BAKE_GRACE_SECONDS:
        return True
    state.update(running=False, status="Unknown", reconciled=True, ended=now, stop=None)
    return False

def baking_now(module, project):
    state = vars(module).get(BAKE_ATTR) or {}
    return bool(state.get("running")) and reconcile_bake(state, project.is_busy())

def _cancel_bake(operation, params, workspace, root):
    import substance_painter
    from substance_painter import project

    return _bake_cancel(substance_painter, project)

def _bake(params, root):
    import substance_painter
    from substance_painter import baking, project, textureset

    state = bake_state(substance_painter)
    busy = project.is_busy()
    if busy or reconcile_bake(state, busy):
        raise RuntimeError("Painter is already baking or busy; check bake action=status")
    sets = texture_sets_named(textureset, names_list(params, "texture_sets"))
    maps = names_list(params, "maps", len(BAKE_MAPS))
    if maps is not None and not set(maps) <= set(BAKE_MAPS):
        raise ValueError(f"maps must be from {', '.join(BAKE_MAPS)}")
    usages = None if maps is None else [getattr(baking.MeshMapUsage, BAKE_MAPS[m]) for m in maps]
    meshes = names_list(params, "high_poly_meshes", 16)
    meshes = None if meshes is None else [
        file_url(workspace_paths.input_file(root(), mesh, HIGH_POLY_EXTENSIONS))
        for mesh in meshes]
    use_cage = params.get("use_cage")
    if use_cage is not None and type(use_cage) is not bool:
        raise ValueError("use_cage must be a boolean")
    cage = params.get("cage_mesh")
    if (cage is not None) != bool(use_cage):
        raise ValueError("cage_mesh is required with use_cage=true and only then")
    cage = None if cage is None else file_url(
        workspace_paths.input_file(root(), cage, HIGH_POLY_EXTENSIONS))
    distances = {}
    for key, name in (("max_frontal", "MaxHeight"), ("max_rear", "MaxDepth")):
        value = params.get(key)
        if value is not None:
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100:
                raise ValueError(f"{key} must be a number from 0 to 100")
            distances[name] = float(value)
    match = params.get("match")
    if match is not None and match not in {"always", "by_mesh_name"}:
        raise ValueError("match must be always or by_mesh_name")
    suffixes = {}
    for key, name in (("low_poly_suffix", "LowpolySuffix"), ("high_poly_suffix", "HipolySuffix")):
        value = params.get(key)
        if value is not None:
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.\-]{1,32}", value):
                raise ValueError(f"{key} must be 1 to 32 letters, digits, _ . or -")
            suffixes[name] = value
    antialiasing = params.get("antialiasing")
    if antialiasing is not None and antialiasing not in ANTIALIASING:
        raise ValueError(f"antialiasing must be one of {', '.join(ANTIALIASING)}")
    size = params.get("resolution")
    size = None if size is None else power_of_two(size, "resolution", 128, 8192)
    plan, previous = {}, {}
    for item in sets:
        bake_params = baking.BakingParameters.from_texture_set(item)
        common = bake_params.common()
        values = {}
        if size is not None:
            values[common_value(common, "OutputSize")] = (size, size)
        if meshes is not None:
            values[common_value(common, "LowAsHigh")] = False
            values[common_value(common, "HipolyMesh")] = "|".join(meshes)
        if use_cage is not None:
            mode = common_value(common, "CageMode")
            label = "custom file" if use_cage else "distance-based"
            values[mode] = enum_choice(mode, "CageMode", lambda text, label=label: text == label)
            if cage is not None:
                values[common_value(common, "CageMesh")] = cage
        for name, value in {**distances, **suffixes}.items():
            values[common_value(common, name)] = value
        if match is not None:
            prop = common_value(common, "FilterMethod")
            token = "always" if match == "always" else "name"
            values[prop] = enum_choice(prop, "FilterMethod", lambda text, t=token: t in text)
        if antialiasing is not None:
            prop = common_value(common, "SubSampling")
            values[prop] = enum_choice(prop, "SubSampling",
                                       lambda text, t=antialiasing: t in text)
        if not (usages or bake_params.get_enabled_bakers()):
            raise ValueError(f"No maps enabled for {item.name()}; pass maps")
        plan.update(values)
        previous.update({prop: prop.value() for prop in values})
    selected = {item.name() for item in sets}
    everything = textureset.all_texture_sets()
    before = {item.name(): (baking.BakingParameters.from_texture_set(item).is_textureset_enabled(),
                            baking.BakingParameters.from_texture_set(item).get_enabled_bakers())
              for item in everything}
    try:
        if plan:
            baking.BakingParameters.set(plan)
        for item in everything:
            bake_params = baking.BakingParameters.from_texture_set(item)
            bake_params.set_textureset_enabled(item.name() in selected)
            if usages is not None and item.name() in selected:
                bake_params.set_enabled_bakers(usages)
        enabled = {item.name(): [usage.name for usage in baking.BakingParameters
                                 .from_texture_set(item).get_enabled_bakers()] for item in sets}
        state.update(running=True, status=None, progress=0.0, started=time.monotonic(),
                     ended=None, texture_sets=sorted(selected), maps=enabled,
                     reconciled=False, stop=None, progress_at=None, busy_at=None)
        stop = baking.bake_selected_textures_async()
        if state.get("running"):  # the end event may already have fired during the call
            state["stop"] = stop
    except Exception as exc:
        state["running"] = False
        try:
            if previous:
                baking.BakingParameters.set(previous)
            for item in everything:
                flag_value, bakers = before[item.name()]
                bake_params = baking.BakingParameters.from_texture_set(item)
                bake_params.set_textureset_enabled(flag_value)
                bake_params.set_enabled_bakers(bakers)
            restored = "baking settings restored"
        except Exception as restore_error:  # noqa: BLE001 -- report native partial effects
            restored = f"restore failed ({restore_error}); inspect baking settings"
        raise RuntimeError(f"Bake failed to start ({type(exc).__name__}: {exc}); {restored}"
                           ) from exc
    return {"started": True, "texture_sets": sorted(selected), "maps": enabled,
            "disabled_texture_sets": sorted(set(before) - selected),
            "next": "bake action=status until busy is false"}

def _bake_cancel(module, project):
    state = vars(module).get(BAKE_ATTR) or {}
    if not (state.get("running") and reconcile_bake(state, project.is_busy())):
        raise RuntimeError("No bake is running; nothing to cancel")
    stop = state.get("stop")
    if stop is None:
        raise RuntimeError("The running bake has no cancel handle; cancel it in Painter")
    if not stop.request_stop():
        raise RuntimeError("Painter could not stop the bake; check bake action=status")
    return {"cancel_requested": True, "running": bool(state.get("running")),
            "next": "bake action=status until busy is false"}

def _bake_status(module):
    from substance_painter import project, textureset

    state = vars(module).get(BAKE_ATTR) or {}
    opened = project.is_open()
    busy = project.is_busy()
    running = bool(state.get("running")) and reconcile_bake(state, busy)
    result = {"busy": running or busy, "running": running,
              "reconciled": bool(state.get("reconciled")),
              "status": state.get("status"), "progress": state.get("progress"),
              "seconds_since_start": round(time.monotonic() - state["started"], 1)
              if state.get("started") else None,
              "texture_sets": state.get("texture_sets", []), "maps": state.get("maps", {})}
    if opened and not result["busy"]:
        result["mesh_maps"] = mesh_maps(textureset)
    return result

def mesh_maps(textureset, names=None):
    found = {}
    for item in textureset.all_texture_sets():
        if names is not None and item.name() not in names:
            continue
        maps = {}
        for label, usage in BAKE_MAPS.items():
            resource_id = item.get_mesh_map_resource(getattr(textureset.MeshMapUsage, usage))
            maps[label] = resource_id.url() if resource_id is not None else None
        found[item.name()] = maps
    return found

def _bake_settings(params):
    from substance_painter import baking, textureset

    name = params.get("texture_set")
    sets = texture_sets_named(textureset, None if name is None else [name])
    labels = {getattr(baking.MeshMapUsage, value): key for key, value in BAKE_MAPS.items()}
    found = mesh_maps(textureset, {item.name() for item in sets})
    result = []
    for item in sets:
        bake_params = baking.BakingParameters.from_texture_set(item)
        result.append({
            "name": item.name(),
            "enabled": bake_params.is_textureset_enabled(),
            "maps": [labels.get(usage, usage.name) for usage in bake_params.get_enabled_bakers()],
            "curvature_method": bake_params.get_curvature_method().name,
            "common": {key: plain(prop.value())
                       for key, prop in sorted(bake_params.common().items())},
            "mesh_maps": found[item.name()],
        })
    return {"texture_sets": result}

