import dataclasses


def _layers(operation, params, root):
    import substance_painter
    from substance_painter import colormanagement, layerstack, source, textureset

    stack = textureset.Stack.from_name(required(params, "texture_set"))
    if operation == "layer_stack":
        context = {"layerstack": layerstack, "source": source, "count": 0, "truncated": False,
                   "channels": [(channel_label(c), c) for c in stack.all_channels()]}
        layers = walk(layerstack.get_root_layer_nodes(stack), context, 1)
        return {"layers": layers, "node_count": context["count"],
                "truncated": context["truncated"]}
    position, siblings = insert_position(layerstack, stack, params)
    name = new_name(params, siblings)
    color = params.get("base_color", [1, 1, 1])
    if not isinstance(color, (list, tuple)) or len(color) != 3:
        raise ValueError("Base color must contain three values between 0 and 1")
    color = [unit_value(value) for value in color]
    roughness = unit_value(params.get("roughness", 0.5))
    metallic = unit_value(params.get("metallic", 0.0))
    channels = textureset.ChannelType
    active = {channels.BaseColor, channels.Roughness, channels.Metallic}
    if not active.issubset(stack.all_channels()):
        raise ValueError("Texture Set must have BaseColor, Roughness and Metallic channels")
    values = params.get("values") or {}
    if not isinstance(values, dict) or set(values) & {"base_color", "roughness", "metallic"}:
        raise ValueError("values sets extra channels; use base_color, roughness and metallic")
    extra = {channel_type(textureset, stack, label): value for label, value in values.items()}
    extra = {channel: uniform_color(colormanagement, stack, channel, value)
             for channel, value in extra.items()}
    bitmap, imported, leftovers, linear = None, None, [], False
    if operation == "create_texture_fill":
        from substance_painter import resource

        texture = required(params, "base_color_texture")
        folder = Path(tempfile.mkdtemp(prefix=".cavi-bitmap-", dir=root()))
        try:
            bitmap, snapshot, linear = color_texture(root(), texture, folder)
            imported = resource.import_project_resource(
                str(snapshot), resource.Usage.TEXTURE, name="cavi_color_" + uuid.uuid4().hex
            ).identifier()
        except Exception as exc:
            left = workspace_paths.remove_tree(folder)
            if bitmap is None and not left:
                raise
            note = f"; could not remove: {', '.join(left)}" if left else ""
            raise RuntimeError(
                f"Texture import failed ({type(exc).__name__}: {exc}){note}") from exc
        # Painter embeds the bitmap on import.
        leftovers = workspace_paths.remove_tree(folder)
    node = None
    try:
        with layerstack.ScopedModification(f"Create fill layer {name}"):
            node = layerstack.insert_fill(position)
            node.set_name(name)
            node.active_channels = active | set(extra)
            for channel, value in [(channels.Roughness, roughness), (channels.Metallic, metallic)]:
                node.set_source(channel, colormanagement.Color(
                    value, value, value, colormanagement.GenericColorSpace.Raw))
            for channel, value in extra.items():
                node.set_source(channel, value)
            # Bind color last: Painter 12.2 otherwise exposes the most recent
            # scalar channel's data color spaces for the bitmap source.
            if imported:
                bound = node.set_source(channels.BaseColor, imported)
                # Float EXR/TIFF data is linear; 8/16-bit integer images are sRGB-encoded.
                bound.set_color_space(colormanagement.GenericColorSpace.Working if linear
                                      else colormanagement.GenericColorSpace.sRGB)
            else:
                node.set_source(channels.BaseColor, colormanagement.Color(
                    *color, colormanagement.GenericColorSpace.sRGB))
    except Exception as exc:
        cleanup = "no layer created"
        if node is not None:
            try:
                with layerstack.ScopedModification("Remove failed fill"):
                    layerstack.delete_node(node)
                cleanup = "new layer removed"
            except Exception as cleanup_error:  # noqa: BLE001 -- preserve native partial-effect details
                cleanup = f"layer cleanup failed ({cleanup_error}); inspect the layer stack"
        if imported:
            left = workspace_paths.remove_tree(Path(leftovers[-1])) if leftovers else []
            kept = [f"imported resource {imported.url()} (no Painter API removes it)", *left]
            raise RuntimeError(
                f"Texture fill failed ({type(exc).__name__}: {exc}); {cleanup}; "
                f"temporary files {'kept' if left else 'removed'}. "
                f"Could not remove: {', '.join(kept)}. Inspect before retrying."
            ) from exc
        if node is not None and cleanup.startswith("layer cleanup failed"):
            raise RuntimeError(f"Fill failed ({exc}); {cleanup}") from exc
        raise
    remember(substance_painter, params, [node.uid()])
    extras = {channel_label(channel): list(node.get_source(channel).get_color().value)
              for channel in extra}
    if bitmap:
        result = {"name": node.get_name(), "uid": node.uid(), "texture_set": params["texture_set"],
                  "base_color_texture": bitmap, "resource_url": imported.url(),
                  "color_space": "Working" if linear else "sRGB", "roughness": roughness,
                  "metallic": metallic}
        if extras:
            result["values"] = extras
        if leftovers:
            result["cleanup_failed"] = leftovers
        return result
    result = {
        "name": node.get_name(), "uid": node.uid(), "texture_set": params["texture_set"],
        "base_color": list(node.get_source(channels.BaseColor).get_color().value),
        "roughness": node.get_source(channels.Roughness).get_color().value[0],
        "metallic": node.get_source(channels.Metallic).get_color().value[0],
    }
    if extras:
        result["values"] = extras
    return result

def _brush(params, root):
    import substance_painter
    from substance_painter import layerstack, project, textureset, ui

    def require_lease():
        identity = hashlib.sha256(repr((os.getpid(), str(project.get_uuid()),
                                        project.file_path())).encode()).hexdigest()
        shared_lease(substance_painter).require(params.get("lease_id"), identity)

    args = (substance_painter, layerstack, textureset, project, ui, require_lease)
    if params.get("action") == "prepare":
        required(params, "texture_set")
        required(params, "uid", int)
        folder = workspace_paths.output_path(root(), required(params, "directory"))
        with new_output_directory(folder):
            return native_brush.run(params, folder, *args)
    return native_brush.run(params, None, *args)

def _import_sbsar(params, root, resource):
    """Hash and import one private copy of a workspace .sbsar; return its graphs and receipt."""
    path = workspace_paths.input_file(root(), required(params, "sbsar"), {".sbsar"})
    # Hash and import one private copy so the file cannot change in between.
    folder = Path(tempfile.mkdtemp(prefix=".cavi-sbsar-", dir=root()))
    try:
        entry, copy = _sbsar_entry(path, root(), folder)
        source, manifest_path = _receipt_source(
            path, root(), params.get("source_manifest"), params.get("expected_sha256"), entry)
        package = resource.import_project_resource(
            str(copy), resource.Usage.BASE_MATERIAL, name="cavi_sbsar_" + uuid.uuid4().hex)
    except Exception as exc:
        left = workspace_paths.remove_tree(folder)
        if left:
            raise RuntimeError(f"{type(exc).__name__}: {exc}; could not remove "
                               f"temporary files: {', '.join(left)}") from exc
        raise
    leftovers = workspace_paths.remove_tree(folder)
    graphs = ([child for child in package.children() if child.type() == resource.Type.SUBSTANCE]
              if package.type() == resource.Type.SUBSTANCE_PACKAGE else [package])
    if not graphs:
        raise RuntimeError(
            f"No material graph in {path.name}; imported resource "
            f"{package.identifier().url()} kept (no Painter API removes it)"
            + (f"; could not remove {', '.join(leftovers)}" if leftovers else ""))
    verified = (params.get("source_manifest") is not None
                or params.get("expected_sha256") is not None)
    return graphs, source, manifest_path, verified, leftovers

def _sbsar_update(params, root, resource):
    """Replace a graph that sbsar_fill imported with the same graph from a re-cooked .sbsar."""
    spec = required(params, "resource")
    if not spec.startswith("resource://"):
        raise ValueError("resource must be the resource:// URL that sbsar_fill returned")
    old = resource.ResourceID.from_url(spec)
    found = resource.Resource.retrieve(old)
    if not found:
        raise ValueError(f"Resource not found: {spec}")
    graphs, source, manifest_path, verified, leftovers = _import_sbsar(params, root, resource)
    new = graphs[0] if len(graphs) == 1 else next(
        (graph for graph in graphs if graph.gui_name() == found[0].gui_name()), None)
    kept = "; imported resource {} kept (no Painter API removes it)"
    if new is None:
        raise RuntimeError(f"No graph named {found[0].gui_name()} in the new package"
                           + kept.format(graphs[0].identifier().url()))
    try:
        replace_resources(resource, {old: new.identifier()})
    except RuntimeError as exc:
        raise RuntimeError(f"{exc}{kept.format(new.identifier().url())}") from exc
    result = {"replaced": spec, "resource_url": new.identifier().url(), "graphs": len(graphs),
              "source": source, "verified": verified}
    if manifest_path is not None:
        result["source_manifest"] = manifest_path.relative_to(root()).as_posix()
    if leftovers:
        result["cleanup_failed"] = leftovers
    return result

def _layer_edit(params, root):
    import substance_painter
    from substance_painter import layerstack, resource, textureset

    action = required(params, "action")
    texture_set = required(params, "texture_set")
    stack = textureset.Stack.from_name(texture_set)
    if action == "sbsar_update":
        return _sbsar_update(params, root, resource)
    if action in {"paint", "group", "smart_material", "sbsar_fill"}:
        position, siblings = insert_position(layerstack, stack, params)
        name = new_name(params, siblings)
        values = check_parameters(params.get("parameters"))
        if action != "sbsar_fill" and values:
            raise ValueError(f"parameters do not apply to {action}")
        graphs = []
        source = None
        if action in {"paint", "group"}:
            item = None
        elif action == "smart_material":
            item = find_resource(resource, params.get("resource"), "smart_material")
        else:
            graphs, source, manifest_path, verified, leftovers = _import_sbsar(
                params, root, resource)
            item = graphs[0]
        node, applied = None, []
        try:
            with layerstack.ScopedModification(f"Create {action} {name}"):
                if action == "group":
                    node = layerstack.insert_group(position)
                elif action == "paint":
                    node = layerstack.insert_paint(position)
                elif action == "smart_material":
                    node = layerstack.insert_smart_material(position, item.identifier())
                else:
                    node = layerstack.insert_fill(position)
                node.set_name(name)
                if action == "sbsar_fill":
                    material = node.set_material_source(item.identifier())
                    applied = apply_parameters(material, values)
        except Exception as exc:
            cleanup = discard(layerstack, [node] if node is not None else [], "Remove failed layer")
            kept = (f"; imported resource {item.identifier().url()} kept (no Painter API "
                    "removes it)") if action == "sbsar_fill" else ""
            raise RuntimeError(f"{action} failed ({type(exc).__name__}: {exc}); {cleanup}{kept}"
                               ) from exc
        # Everything inside a new smart material or group was created by this call too.
        remember(substance_painter, params,
                 [item.uid() for item in subtree(layerstack, node)])
        result = {"uid": node.uid(), "name": node.get_name(), "type": type(node).__name__,
                  "texture_set": texture_set}
        if item is not None:
            result["resource_url"] = item.identifier().url()
        if action == "smart_material":
            result["layers"] = [child.uid() for child in node.sub_layers()]
        if action == "sbsar_fill":
            result.update(parameters=applied, graphs=len(graphs),
                          active_channels=sorted(channel_label(c) for c in node.active_channels),
                          source=source, verified=verified)
            if leftovers:
                result["cleanup_failed"] = leftovers
            if manifest_path is not None:
                result["source_manifest"] = manifest_path.relative_to(root()).as_posix()
        return result
    node = node_by_uid(layerstack, required(params, "uid", None), texture_set)
    if action == "delete":
        doomed = subtree(layerstack, node)
        owned = len(doomed) <= MAX_NODES and all(
            created_by_lease(substance_painter, params, item.uid()) for item in doomed)
        if not owned and params.get("confirm_name") != node.get_name():
            raise RuntimeError("Node or something inside it was not created by this lease; "
                               "pass confirm_name equal to its current name")
        name = node.get_name()
        uids = [item.uid() for item in doomed]
        with layerstack.ScopedModification(f"Delete {name}"):
            layerstack.delete_node(node)
        forget(substance_painter, uids)
        return {"deleted": params["uid"], "name": name}
    if action == "set_properties":
        return _set_properties(params, node, stack, layerstack, textureset)
    if action == "projection":
        return _set_projection(params, node, layerstack)
    if not isinstance(node, layerstack.LayerNode):
        raise TypeError("uid must be a layer, not an effect")
    background = params.get("mask")
    if background is not None and background not in {"black", "white"}:
        raise ValueError("mask must be black or white")
    if action == "fill_mask":
        if background is None:
            raise ValueError("mask is required for action=fill_mask")
        if node.has_mask():
            raise ValueError("Layer already has a mask")
        with layerstack.ScopedModification(f"Add mask to {node.get_name()}"):
            node.add_mask(getattr(layerstack.MaskBackground, background.title()))
        return {"uid": node.uid(), "mask": background}
    if action not in {"smart_mask", "generator", *EFFECTS}:
        raise ValueError(f"Unknown layer action: {action}")
    values = check_parameters(params.get("parameters"))
    if action in EFFECT_KEYS and set(values) - EFFECT_KEYS[action]:
        raise ValueError(f"Unknown {action} parameters: "
                         f"{', '.join(sorted(set(values) - EFFECT_KEYS[action]))}; "
                         f"use {', '.join(sorted(EFFECT_KEYS[action]))}")
    if action in {"smart_mask", "anchor_point"} and values:
        raise ValueError(f"parameters do not apply to {action}")
    in_mask = action in MASK_ONLY or background is not None
    channel = params.get("channel")
    if channel is not None and action != "compare_mask" and (action != "levels" or in_mask):
        raise ValueError("channel applies to compare_mask and content levels only")
    item = None
    if action in {"smart_mask", "generator", "filter", "color_selection"}:
        item = find_resource(resource, params.get("resource"),
                             "texture" if action == "color_selection" else action)
    name = params.get("name")
    if action == "anchor_point" and (
            not isinstance(name, str) or not name.strip() or len(name) > 63):
        raise ValueError("anchor_point needs a name of 1 to 63 characters")
    added_mask, effects = False, []
    try:
        with layerstack.ScopedModification(f"Add {action} to {node.get_name()}"):
            if in_mask and not node.has_mask():
                node.add_mask(getattr(layerstack.MaskBackground, (background or "black").title()))
                added_mask = True
            where = layerstack.NodeStack.Mask if in_mask else layerstack.NodeStack.Content
            position = layerstack.InsertPosition.inside_node(node, where)
            applied = _insert_effect(action, position, effects, item, values, name, channel,
                                     stack)
    except Exception as exc:
        cleanup = discard(layerstack, effects, "Remove failed effects")
        if added_mask:
            try:
                with layerstack.ScopedModification("Remove added mask"):
                    node.remove_mask()
                cleanup += "; added mask removed"
            except Exception as mask_error:  # noqa: BLE001 -- report native partial effects
                cleanup += f"; mask removal failed ({mask_error})"
        raise RuntimeError(f"{action} failed ({type(exc).__name__}: {exc}); {cleanup}") from exc
    remember(substance_painter, params, [effect.uid() for effect in effects])
    result = {"uid": node.uid(), "mask_added": added_mask,
              "stack": "mask" if in_mask else "content", "parameters": applied,
              "effects": [{"uid": e.uid(), "name": e.get_name(), "type": type(e).__name__}
                          for e in effects]}
    if item is not None:
        result["resource_url"] = item.identifier().url()
    return result

def _insert_effect(action, position, effects, item, values, name, channel, stack):
    """Insert one effect (a smart mask inserts several) and apply its parameters."""
    import dataclasses

    from substance_painter import colormanagement, layerstack, levels, textureset

    if action == "smart_mask":
        effects.extend(layerstack.insert_smart_mask(position, item.identifier()))
        return []
    if action == "anchor_point":
        effects.append(layerstack.insert_anchor_point_effect(position, name))
        return []
    if action in {"generator", "filter"}:
        effects.append(getattr(layerstack, f"insert_{action}_effect")(position, item.identifier()))
        return apply_parameters(effects[0].get_source(), values)
    effect = getattr(layerstack, f"insert_{action}_effect")(position)
    effects.append(effect)
    if action == "levels" and channel is not None:
        effect.affected_channel = channel_type(textureset, stack, channel)
    current = effect.get_parameters()
    if action == "levels":
        rgb = isinstance(current, levels.LevelsParamsRGB)
        changes = {key: levels_value(key, value, rgb) for key, value in values.items()}
    else:
        changes = effect_changes(layerstack, colormanagement, values)
        if action == "color_selection":
            changes["id_mask"] = item.identifier()
        elif channel is not None:
            changes["channel"] = channel_type(textureset, stack, channel)
    effect.set_parameters(dataclasses.replace(current, **changes))
    return sorted(values)

def levels_value(key, value, rgb):
    if key == "clamp":
        if value not in (0, 1) or type(value) is not int:
            raise ValueError("levels clamp must be a boolean")
        return bool(value)
    numbers = value if isinstance(value, tuple) else (value,) * (3 if rgb else 1)
    valid = (lambda x: x > 0) if key == "gamma" else (lambda x: 0 <= x <= 1)
    if len(numbers) != (3 if rgb else 1) or any(
            type(x) not in (int, float) or not valid(x) for x in numbers):
        raise ValueError(f"levels {key} takes {'one or three' if rgb else 'one'} "
                         f"{'positive numbers' if key == 'gamma' else 'numbers in 0..1'}")
    numbers = tuple(float(x) for x in numbers)
    return numbers if rgb else numbers[0]

def effect_changes(layerstack, colormanagement, values):
    changes = {}
    for key, value in values.items():
        if key == "colors":
            parts = value.split(",") if isinstance(value, str) else []
            if not 1 <= len(parts) <= 64 or not all(
                    re.fullmatch(r"#[0-9A-Fa-f]{6}", part.strip()) for part in parts):
                raise ValueError("colors must be 1 to 64 '#RRGGBB' values joined by commas")
            changes[key] = [colormanagement.Color(
                *(int(part.strip()[i:i + 2], 16) / 255 for i in (1, 3, 5)),
                colormanagement.GenericColorSpace.sRGB) for part in parts]
        elif key in EFFECT_ENUMS:
            field, enum = EFFECT_ENUMS[key]
            members = getattr(layerstack, enum).__members__
            if not isinstance(value, str) or value not in members:
                raise ValueError(f"{key} must be one of {', '.join(members)}")
            changes[field] = members[value]
        else:
            try:
                changes[key] = unit_value(value)
            except ValueError:
                raise ValueError(f"{key} must be a number between 0 and 1") from None
    return changes

def _refuse(given, allowed, label):
    foreign = sorted(set(given) - set(allowed))
    if foreign:
        raise ValueError(f"Not valid for {label}: {', '.join(foreign)}")

def _choice(enum, value, label, accepted):
    if not isinstance(value, str) or value not in accepted or value not in enum.__members__:
        raise ValueError(f"{label} must be one of {', '.join(accepted)}")
    return enum.__members__[value]

def _number(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return float(value)

def _bool(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label} must be a boolean")
    return value

def _floats(value, count, label):
    if (not isinstance(value, (list, tuple)) or len(value) != count or any(
            type(item) not in (int, float) or not math.isfinite(item) for item in value)):
        raise ValueError(f"{label} must be {count} finite numbers")
    return [float(item) for item in value]

def _unit(value, label):
    number = _number(value, label)
    if not 0 <= number <= 1:
        raise ValueError(f"{label} must be a number between 0 and 1")
    return number

def _scale_mode(layerstack, value):
    if value == "MaterialPhysicalSize":
        raise ValueError(
            "MaterialPhysicalSize depends on resource physical-size metadata "
            "this server does not read")
    return _choice(layerstack.ScaleMode, value, "scale_mode", SCALE_MODES)

def _object(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value

def _uv_values(layerstack, spec, mode):
    if mode == "Triplanar" and "offset" in spec:
        raise ValueError("UV offset is unavailable for Triplanar")
    allowed = UV_TRANSFORM_FIELDS - ({"offset"} if mode == "Triplanar" else set())
    _refuse(spec, allowed, f"projection mode={mode}")
    values = {}
    if "scale_mode" in spec:
        values["scale_mode"] = _scale_mode(layerstack, spec["scale_mode"])
    if "scale" in spec:
        values["scale"] = _floats(spec["scale"], 2, "uv_transformation scale")
    if "rotation" in spec:
        values["rotation"] = _number(spec["rotation"], "uv_transformation rotation")
    if "offset" in spec:
        values["offset"] = _floats(spec["offset"], 2, "uv_transformation offset")
    return values

def _planar_scale(layerstack, value):
    del layerstack
    if isinstance(value, (list, tuple)) and len(value) == 3:
        raise ValueError(
            "Z scaling is unavailable when projection mode is Planar "
            "and depth culling is disabled")
    return _floats(value, 2, "projection_3d scale")

def _projection_3d_values(layerstack, spec, mode):
    _refuse(spec, {"offset", "rotation", "scale"}, f"projection mode={mode}")
    values = {}
    if "offset" in spec:
        values["offset"] = _floats(spec["offset"], 3, "projection_3d offset")
    if "rotation" in spec:
        values["rotation"] = _floats(spec["rotation"], 3, "projection_3d rotation")
    if "scale" in spec:
        if mode == "Triplanar":
            values["scale"] = _floats(spec["scale"], 3, "projection_3d scale")
        else:
            values["scale"] = _planar_scale(layerstack, spec["scale"])
    return values

def _projection_values(layerstack, spec):
    mode = spec.get("mode")
    if not isinstance(mode, str) or mode not in PROJECTION_MODES:
        raise ValueError(f"projection mode must be one of {', '.join(PROJECTION_MODES)}")
    _refuse(set(spec) - {"mode"}, PROJECTION_FIELDS[mode], f"projection mode={mode}")
    values = {}
    if "filtering_mode" in spec:
        values["filtering_mode"] = _choice(
            layerstack.FilteringMode, spec["filtering_mode"], "filtering_mode", FILTERING_MODES)
    if "uv_wrapping_mode" in spec:
        values["uv_wrapping_mode"] = _choice(
            layerstack.UVWrapMode, spec["uv_wrapping_mode"], "uv_wrapping_mode", UV_WRAP_MODES)
    if "shape_crop_mode" in spec:
        values["shape_crop_mode"] = _choice(
            layerstack.ShapeCropMode, spec["shape_crop_mode"], "shape_crop_mode",
            SHAPE_CROP_MODES)
    if "hardness" in spec:
        values["hardness"] = _unit(spec["hardness"], "hardness")
    if "uv_transformation" in spec:
        values["uv_transformation"] = _uv_values(
            layerstack, _object(spec["uv_transformation"], "uv_transformation"), mode)
    if "projection_3d" in spec:
        values["projection_3d"] = _projection_3d_values(
            layerstack, _object(spec["projection_3d"], "projection_3d"), mode)
    return mode, values

def _overlay(current, normalized):
    if current is None:
        raise ValueError("Painter returned no projection parameters")
    changes = {}
    for key, value in normalized.items():
        if key in {"uv_transformation", "projection_3d"}:
            if not value:
                continue
            nested = getattr(current, key)
            if nested is None:
                raise ValueError(f"Painter returned no {key}")
            changes[key] = dataclasses.replace(nested, **value)
        else:
            changes[key] = value
    if not changes:
        return None
    return dataclasses.replace(current, **changes)

def _read_projection(node, spec):
    params = node.get_projection_parameters()
    result = {"mode": node.get_projection_mode().name}
    if "filtering_mode" in spec:
        result["filtering_mode"] = params.filtering_mode.name
    if "uv_wrapping_mode" in spec:
        result["uv_wrapping_mode"] = params.uv_wrapping_mode.name
    if "shape_crop_mode" in spec:
        result["shape_crop_mode"] = params.shape_crop_mode.name
    if "hardness" in spec:
        result["hardness"] = params.hardness
    transform = spec.get("uv_transformation")
    if transform:
        src = params.uv_transformation
        out = {}
        for key in transform:
            value = getattr(src, key)
            if key == "scale_mode":
                out[key] = value.name
            elif key == "rotation":
                out[key] = value
            else:
                out[key] = list(value)
        result["uv_transformation"] = out
    spatial = spec.get("projection_3d")
    if spatial:
        src = params.projection_3d
        result["projection_3d"] = {key: list(getattr(src, key)) for key in spatial}
    return result

def _clone(value):
    if not dataclasses.is_dataclass(value) or isinstance(value, type):
        return value
    copied = {}
    for field in dataclasses.fields(value):
        item = getattr(value, field.name)
        if dataclasses.is_dataclass(item) and not isinstance(item, type):
            item = _clone(item)
        elif isinstance(item, list):
            item = list(item)
        copied[field.name] = item
    return type(value)(**copied)

def _symmetry_values(layerstack, spec):
    mode = spec.get("mode")
    if not isinstance(mode, str) or mode not in SYMMETRY_MODES:
        raise ValueError(f"symmetry mode must be one of {', '.join(SYMMETRY_MODES)}")
    if "enabled" not in spec:
        raise ValueError("symmetry enabled is required")
    enabled = _bool(spec["enabled"], "symmetry enabled")
    allowed = RADIAL_SYMMETRY_FIELDS if mode == "Radial" else MIRROR_SYMMETRY_FIELDS
    _refuse(set(spec) - {"mode", "enabled"}, allowed, f"symmetry mode={mode}")
    values = {}
    if "axis" in spec:
        values["axis"] = _choice(
            layerstack.SymmetryAxis, spec["axis"], "symmetry axis", SYMMETRY_AXES)
    for key in ("flip_u", "flip_v"):
        if key in spec:
            values[key] = _bool(spec[key], f"symmetry {key}")
    if "axis_position" in spec:
        position = _floats(spec["axis_position"], 3, "symmetry axis_position")
        if any(item < -10 or item > 10 for item in position):
            raise ValueError("symmetry axis_position must be between -10 and 10")
        values["axis_position"] = position
    if "count" in spec:
        count = spec["count"]
        if type(count) is not int or not 2 <= count <= 16:
            raise ValueError("symmetry count must be an integer between 2 and 16")
        values["count"] = count
    if "angle_span" in spec:
        span = _number(spec["angle_span"], "symmetry angle_span")
        if not -360 <= span <= 360:
            raise ValueError("symmetry angle_span must be between -360 and 360")
        values["angle_span"] = span
    return mode, enabled, values

def _symmetry_request(layerstack, params, mode_name):
    raw = params.get("symmetry")
    if raw is None:
        return None
    if mode_name == "UV":
        raise ValueError("symmetry is only available for 3D projection modes")
    return _symmetry_values(layerstack, _object(raw, "symmetry"))

def _symmetry_class(layerstack, mode_name):
    if mode_name == "Mirror":
        return layerstack.MirrorSymmetryParams
    if mode_name == "Radial":
        return layerstack.RadialSymmetryParams
    raise ValueError(f"symmetry mode must be one of {', '.join(SYMMETRY_MODES)}")

def _apply_symmetry(node, layerstack, symmetry):
    mode_name, enabled, values = symmetry
    built = _symmetry_class(layerstack, mode_name)()
    for key, value in values.items():
        setattr(built, key, value)
    node.set_symmetry_parameters(built)
    node.set_symmetry_enabled(enabled)

def _remember_symmetry(node, previous_mode):
    # get_symmetry_parameters raises when the projection is not 3D.
    if previous_mode.name not in SYMMETRY_3D:
        return None
    return node.is_symmetry_enabled(), _clone(node.get_symmetry_parameters())

def _restore_symmetry(node, previous):
    if previous is None:
        return
    enabled, parameters = previous
    node.set_symmetry_parameters(parameters)
    node.set_symmetry_enabled(enabled)

def _read_symmetry(node, layerstack, fields):
    params = node.get_symmetry_parameters()
    if isinstance(params, layerstack.MirrorSymmetryParams):
        mode = "Mirror"
    elif isinstance(params, layerstack.RadialSymmetryParams):
        mode = "Radial"
    else:
        raise ValueError("Painter returned no symmetry parameters")
    result = {"mode": mode, "enabled": node.is_symmetry_enabled()}
    for key in fields:
        value = getattr(params, key)
        if key == "axis":
            value = value.name
        elif key == "axis_position":
            value = list(value)
        result[key] = value
    return result

def _set_projection(params, node, layerstack):
    if not isinstance(node, (layerstack.FillLayerNode, layerstack.FillEffectNode)):
        raise TypeError("uid must be a fill layer or fill effect")
    spec = _object(params.get("projection"), "projection")
    mode_name, normalized = _projection_values(layerstack, spec)
    symmetry = _symmetry_request(layerstack, params, mode_name)
    mode = _choice(layerstack.ProjectionMode, mode_name, "projection mode", PROJECTION_MODES)
    previous_mode = node.get_projection_mode()
    previous_params = node.get_projection_parameters()
    previous_params = None if previous_params is None else _clone(previous_params)
    previous_symmetry = None if symmetry is None else _remember_symmetry(node, previous_mode)
    try:
        with layerstack.ScopedModification(f"Projection {node.get_name()}"):
            if node.get_projection_mode() != mode:
                node.set_projection_mode(mode)
            updated = _overlay(node.get_projection_parameters(), normalized)
            if updated is not None:
                node.set_projection_parameters(updated)
            if symmetry is not None:
                _apply_symmetry(node, layerstack, symmetry)
        read = _read_projection(node, spec)
        if symmetry is not None:
            read["symmetry"] = _read_symmetry(node, layerstack, symmetry[2])
    except Exception as exc:
        try:
            with layerstack.ScopedModification("Restore projection"):
                node.set_projection_mode(previous_mode)
                if previous_params is not None:
                    node.set_projection_parameters(previous_params)
                _restore_symmetry(node, previous_symmetry)
            restored = "previous values restored"
        except Exception as restore_error:  # noqa: BLE001 -- report native partial effects
            restored = f"restore failed ({restore_error}); inspect the layer stack"
        raise RuntimeError(f"projection failed ({exc}); {restored}") from exc
    return {"uid": node.uid(), "projection": read}

def _set_properties(params, node, stack, layerstack, textureset):
    changes = {key: params[key] for key in ("name", "visible", "blend_mode", "opacity")
               if params.get(key) is not None}
    if not changes:
        raise ValueError("Pass name, visible, blend_mode or opacity")
    if "name" in changes and (not isinstance(changes["name"], str) or not changes["name"].strip()
                              or len(changes["name"]) > 63):
        raise ValueError("Layer name must be nonempty and at most 63 characters")
    if "name" in changes and isinstance(node, layerstack.LayerNode):
        # Same sibling-uniqueness rule that creation enforces.
        owner = node.get_parent()
        siblings = (owner.sub_layers() if owner is not None
                    else layerstack.get_root_layer_nodes(stack))
        new_name(changes, [item for item in siblings if item.uid() != node.uid()])
    if "visible" in changes and type(changes["visible"]) is not bool:
        raise ValueError("visible must be a boolean")
    if "opacity" in changes:
        changes["opacity"] = unit_value(changes["opacity"])
    if "blend_mode" in changes:
        mode = changes["blend_mode"]
        members = layerstack.BlendingMode.__members__
        if not isinstance(mode, str) or mode not in members:
            raise ValueError(f"Unknown blend_mode; use {', '.join(members)}")
        changes["blend_mode"] = members[mode]
    channels = [None]
    if {"blend_mode", "opacity"} & set(changes):
        if not node.has_blending():
            raise ValueError("This node has no blending")
        label = params.get("channel")
        if node.is_in_mask_stack():
            if label is not None:
                raise ValueError("Mask nodes blend without a channel")
        elif label is not None:
            channels = [channel_type(textureset, stack, label)]
        else:
            channels = list(stack.all_channels())
    elif params.get("channel") is not None:
        raise ValueError("channel applies to blend_mode and opacity only")
    before = {"name": node.get_name(), "visible": node.is_visible(),
              "blend_mode": {c: node.get_blending_mode(c) for c in channels}
              if "blend_mode" in changes else {},
              "opacity": {c: node.get_opacity(c) for c in channels} if "opacity" in changes
              else {}}
    done = []
    try:
        with layerstack.ScopedModification(f"Edit {before['name']}"):
            if "name" in changes:
                node.set_name(changes["name"])
                done.append(("name", None))
            if "visible" in changes:
                node.set_visible(changes["visible"])
                done.append(("visible", None))
            for channel in channels:
                if "blend_mode" in changes:
                    node.set_blending_mode(changes["blend_mode"], channel)
                    done.append(("blend_mode", channel))
                if "opacity" in changes:
                    node.set_opacity(changes["opacity"], channel)
                    done.append(("opacity", channel))
    except Exception as exc:
        try:
            with layerstack.ScopedModification("Restore properties"):
                for key, channel in reversed(done):
                    if key == "name":
                        node.set_name(before["name"])
                    elif key == "visible":
                        node.set_visible(before["visible"])
                    elif key == "blend_mode":
                        node.set_blending_mode(before["blend_mode"][channel], channel)
                    else:
                        node.set_opacity(before["opacity"][channel], channel)
            restored = "previous values restored"
        except Exception as restore_error:  # noqa: BLE001 -- report native partial effects
            restored = f"restore failed ({restore_error}); inspect the layer stack"
        raise RuntimeError(f"set_properties failed ({exc}); {restored}") from exc
    return {"uid": node.uid(), "name": node.get_name(), "visible": node.is_visible(),
            "channels": [None if c is None else channel_label(c) for c in channels]
            if {"blend_mode", "opacity"} & set(changes) else [],
            "changed": sorted(changes)}

def common_value(common, key):
    if key not in common:
        raise RuntimeError(f"Painter does not expose baking parameter {key}")
    return common[key]

def enum_choice(prop, key, match):
    labels = prop.enum_values()
    hits = [value for label, value in labels.items() if match(label.lower())]
    if len(hits) != 1:
        raise RuntimeError(f"Cannot map {key} to one of {', '.join(sorted(labels))}")
    return hits[0]

