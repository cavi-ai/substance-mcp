import json
import xml.etree.ElementTree as ET


def _exposure_label(value) -> str:
    if not isinstance(value, str) or len(value) > 128 or not value.strip():
        raise ValueError("label must be a non-empty string of at most 128 characters")
    return value

def _exposure_group(value) -> str:
    if (not isinstance(value, str) or len(value) > 128 or any(
        not (c in "\t\n\r" or " " <= c <= "\ud7ff" or "\ue000" <= c <= "\ufffd"
             or "\U00010000" <= c <= "\U0010ffff") for c in value
    )):
        raise ValueError("group must be XML-compatible text of at most 128 characters")
    return value

def _groups(asset):
    metadata = _get(asset, "metadata")
    if metadata is None:
        return None, {}, {}
    custom = dict(_get(metadata, "custom_metadata") or {})
    raw = custom.get(_GROUP_KEY)
    if raw is None:
        return metadata, custom, {}
    try:
        groups = json.loads(raw)
        if not isinstance(groups, dict):
            raise ValueError()
        for key, group in groups.items():
            if (not isinstance(key, str) or not
                    re.fullmatch(r"[^\x00-\x1f]{1,128}_[1-9][0-9]*", key)):
                raise ValueError()
            if not _exposure_group(group):
                raise ValueError()
    except (ValueError, TypeError):
        raise ValueError("Invalid saved exposure group metadata") from None
    return metadata, custom, groups

def _annotate_groups(path, groups):
    tree = ET.parse(path)
    matched = 0
    for node in tree.findall("./content/graph/paraminputs/paraminput"):
        identifier = node.find("identifier")
        key = identifier.get("v") if identifier is not None else None
        if key in groups:
            for previous in node.findall("group"):
                node.remove(previous)
            ET.SubElement(node, "group", {"v": groups[key]})
            matched += 1
    if matched:
        tree.write(path, encoding="utf-8", xml_declaration=True)
    return matched

def _unsupported_image(parameter) -> None:
    if _enum(_get(parameter, "type")) == "image":
        identifier = _get(parameter, "identifier")
        raise ValueError(f"{identifier} is an image parameter and is not supported")

def _exposure_rows(value) -> list[tuple[str, str, str]]:
    if not isinstance(value, list) or not value or len(value) > 64:
        raise ValueError("exposures must be a non-empty list of at most 64 entries")
    rows = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("exposure must be an object")
        parameter = item.get("parameter")
        if not isinstance(parameter, str) or not parameter.strip() or len(parameter) > 128:
            raise ValueError("parameter must be a non-empty string of at most 128 characters")
        rows.append((
            parameter, _exposure_label(item.get("label")), _exposure_group(item.get("group", "")),
        ))
    return rows

def _set_parameters(ssa, root, args) -> dict:
    values = args.get("parameters")
    if not isinstance(values, dict) or not values or len(values) > 64:
        raise ValueError("parameters must be a non-empty object with at most 64 entries")
    asset_name = _name(args.get("asset"), "asset")
    layer_name = _resource_label(args.get("layer"), "layer")
    position = args.get("position")
    if position is not None:
        position = _position(position)
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=set_parameters")
    asset = _find_asset(ssa, asset_name)
    layer = _find_layer(asset, layer_name, position)
    applied, changed = {}, False
    for identifier, value in values.items():
        parameter = _parameter(layer, identifier)
        converted = _parameter_value(parameter, value)
        if _jsonable(_get(parameter, "value")) != _jsonable(converted):
            parameter.value = converted
            changed = True
        applied[_get(parameter, "identifier")] = _jsonable(converted)
    ssa.wait_for_computation()
    if changed:
        _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _jsonable(_get(layer, "name")),
        "parameters": applied,
        "changed": changed,
        "saved": changed,
    }

def _expose(ssa, root, args) -> dict:
    rows = _exposure_rows(args.get("exposures"))
    asset_name = _name(args.get("asset"), "asset")
    layer_name = _resource_label(args.get("layer"), "layer")
    position = args.get("position")
    if position is not None:
        position = _position(position)
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=expose")
    asset = _find_asset(ssa, asset_name)
    layer = _find_layer(asset, layer_name, position)
    resolved = []
    for parameter_name, label, group in rows:
        parameter = _parameter(layer, parameter_name)
        _unsupported_image(parameter)
        resolved.append((parameter, label, group))
    metadata, custom, groups = _groups(asset)
    original_groups = dict(groups)
    applied = []
    for parameter, label, group in resolved:
        identifier = _get(parameter, "identifier")
        suffix = parameter.expose(exposed_label=label, exposed_group=group)
        if group:
            if type(suffix) is not int or suffix <= 0:
                raise RuntimeError("Sampler did not return a valid exposed parameter identifier")
            if metadata is None:
                raise RuntimeError("Sampler asset has no metadata object")
            groups[f"{identifier}_{suffix}"] = group
        elif type(suffix) is int and suffix > 0:
            groups.pop(f"{identifier}_{suffix}", None)
        applied.append({
            "parameter": _jsonable(_get(parameter, "identifier")),
            "label": label,
            "group": group,
        })
    if groups != original_groups:
        if groups:
            custom[_GROUP_KEY] = json.dumps(groups, ensure_ascii=True)
        else:
            custom.pop(_GROUP_KEY, None)
        metadata.custom_metadata = custom
    ssa.wait_for_computation()
    if applied:
        _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _layer(layer),
        "exposures": applied,
        "saved": bool(applied),
    }

def _apply_preset(ssa, root, args) -> dict:
    asset_name = _name(args.get("asset"), "asset")
    layer_name = _resource_label(args.get("layer"), "layer")
    preset = _resource_label(args.get("preset"), "preset")
    position = args.get("position")
    if position is not None:
        position = _position(position)
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=apply_preset")
    asset = _find_asset(ssa, asset_name)
    layer = _find_layer(asset, layer_name, position)
    presets = _get(layer, "presets", []) or []
    if preset not in presets:
        raise ValueError(
            f"Preset {preset!r} not found on layer; presets: {', '.join(map(str, presets[:64]))}"
        )
    changed = bool(layer.apply_preset(preset))
    ssa.wait_for_computation()
    if changed:
        _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _layer(layer),
        "preset": preset,
        "changed": changed,
        "saved": changed,
    }

def _set_channels(ssa, root, args) -> dict:
    asset_name = _name(args.get("asset"), "asset")
    layer_name = _resource_label(args.get("layer"), "layer")
    applies = args.get("applies_to")
    blend = args.get("blend_applies_to")
    if applies is None and blend is None:
        raise ValueError("set_channels needs applies_to or blend_applies_to")
    for label, values in (("applies_to", applies), ("blend_applies_to", blend)):
        if values is not None:
            values = _list(values, label, 64)
            for item in values:
                if not isinstance(item, str) or not USAGE_LABEL.fullmatch(item):
                    raise ValueError(f"Invalid usage label: {item}")
            if label == "applies_to":
                applies = values
            else:
                blend = values
    position = args.get("position")
    if position is not None:
        position = _position(position)
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=set_channels")
    asset = _find_asset(ssa, asset_name)
    layer = _find_layer(asset, layer_name, position)
    applies_objects = (
        [_resolve_usage(asset, name) for name in applies] if applies is not None else None
    )
    blend_objects = (
        [_resolve_usage(asset, name) for name in blend] if blend is not None else None
    )
    if applies_objects is not None:
        layer.applies_to(applies_objects)
    if blend_objects is not None:
        layer.blend_applies_to(blend_objects)
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _layer(layer),
        "applies_to": [_usage_id(item) for item in applies_objects] if applies_objects else None,
        "blend_applies_to": (
            [_usage_id(item) for item in blend_objects] if blend_objects else None
        ),
        "saved": True,
    }

def _set_blend_parameters(ssa, root, args) -> dict:
    values = args.get("parameters")
    if not isinstance(values, dict) or not values or len(values) > 64:
        raise ValueError("parameters must be a non-empty object with at most 64 entries")
    asset_name = _name(args.get("asset"), "asset")
    layer_name = _resource_label(args.get("layer"), "layer")
    position = args.get("position")
    if position is not None:
        position = _position(position)
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=set_blend_parameters")
    asset = _find_asset(ssa, asset_name)
    layer = _find_layer(asset, layer_name, position)
    blend_parameters = list(_get(layer, "blend_parameters", []) or [])
    if not blend_parameters:
        raise ValueError("layer has no blend parameters")
    applied, changed = {}, False
    for identifier, value in values.items():
        parameter = _parameter_in(blend_parameters, identifier)
        converted = _parameter_value(parameter, value)
        if _jsonable(_get(parameter, "value")) != _jsonable(converted):
            parameter.value = converted
            changed = True
        applied[_get(parameter, "identifier")] = _jsonable(converted)
    ssa.wait_for_computation()
    if changed:
        _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _jsonable(_get(asset, "name")),
        "layer": _layer(layer),
        "parameters": applied,
        "changed": changed,
        "saved": changed,
    }

def _remove_layer(ssa, root, args) -> dict:
    asset_name = _name(args.get("asset"), "asset")
    layer_name = _resource_label(args.get("layer"), "layer")
    position = args.get("position")
    if position is not None:
        position = _position(position)
    path = _open(ssa, root, args.get("project"))
    if path is None:
        raise ValueError("project is required for action=remove_layer")
    asset = _find_asset(ssa, asset_name)
    layer = _find_layer(asset, layer_name, position)
    index = _get(layer, "position")
    if type(index) is not int:
        layers = list(asset.get_layers())
        index = next(
            (number for number, item in enumerate(layers)
             if _get(item, "name") == layer_name
             and (position is None or _get(item, "position") == position)),
            None,
        )
    if index is None:
        raise RuntimeError(f"Sampler did not locate layer {layer_name!r}")
    asset.remove_layer(index)
    ssa.wait_for_computation()
    _save(ssa)
    return {
        "project": rel(root, path),
        "asset": _jsonable(_get(asset, "name")),
        "removed": layer_name,
        "position": index,
        "saved": True,
    }

