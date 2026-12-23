def _inspect_project(ssa, root, args) -> dict:
    path = _open(ssa, root, args.get("project"))
    assets = [_asset(item) for item in ssa.get_project_assets()]
    return {
        "project": rel(root, path) if path else None,
        "project_path": _display(root, _get(ssa, "get_project_path", lambda: "")()),
        "assets": assets,
    }

def _inspect_asset(ssa, root, args) -> dict:
    name = args.get("asset")
    if name is not None:
        name = _name(name, "asset")
    path = _open(ssa, root, args.get("project"))
    asset = _find_asset(ssa, name)
    return {
        "project": rel(root, path) if path else None,
        "asset": _asset(asset),
        "layers": [_layer(item) for item in asset.get_layers()],
    }

def _catalog(ssa, root, args) -> dict:
    query = args.get("query", "")
    if not isinstance(query, str) or len(query) > 128:
        raise ValueError("query must be a string of at most 128 characters")
    result = {}
    for key, getter in (
        ("filters", ssa.get_filters),
        ("materials", ssa.get_materials),
        ("texture_generators", ssa.get_texture_generators),
        ("export_presets", ssa.get_export_presets),
    ):
        names = {_resource_name(item) for item in getter(query)}
        result[key] = sorted(names)[:256]
    presets = sorted({_resource_name(item) for item in ssa.get_export_presets("")})
    result["material_models"] = _members(ssa.MaterialModel)
    result["predefined_presets"] = _members(ssa.PredefinedPreset)
    result["import_options"] = _members(ssa.ImageImportOption)
    result["blend_modes"] = _members(ssa.BlendMode)
    result["material_types"] = _members(ssa.MaterialType)
    result["texture_formats"] = _members(ssa.MaterialExportFormat)
    result["b2m_available"] = "image_to_material_B2M" in result["import_options"]
    catalog = targets.catalog()
    for item in catalog.values():
        item["available"] = item["preset"] is None or item["preset"] in presets
    result["export_targets"] = catalog
    return result

def _probe(ssa, root, args) -> dict:
    presets = sorted({_resource_name(item) for item in ssa.get_export_presets("")})
    options = _members(ssa.ImageImportOption)
    catalog = targets.catalog()
    for item in catalog.values():
        item["available"] = item["preset"] is None or item["preset"] in presets
    return {
        "app_version": _jsonable(_get(ssa, "__version__")),
        "export_presets": presets,
        "filters": sorted({_resource_name(item) for item in ssa.get_filters("")})[:2000],
        "materials": sorted({_resource_name(item) for item in ssa.get_materials("")})[:2000],
        "texture_generators": sorted({
            _resource_name(item) for item in ssa.get_texture_generators("")
        })[:2000],
        "import_options": options,
        "material_models": _members(ssa.MaterialModel),
        "predefined_presets": _members(ssa.PredefinedPreset),
        "blend_modes": _members(ssa.BlendMode),
        "material_types": _members(ssa.MaterialType),
        "texture_formats": _members(ssa.MaterialExportFormat),
        "b2m_available": "image_to_material_B2M" in options,
        "targets": catalog,
    }

