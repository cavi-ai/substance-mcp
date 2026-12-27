def _export_presets(operation, params, workspace, root):
    from substance_painter import export

    return {"presets": [{"name": item.name, "url": item.url}
                        for item in export.list_predefined_export_presets()]}

def _export_mesh(operation, params, workspace, root):
    from substance_painter import export

    kind = params.get("format", "fbx")
    if kind not in MESH_FORMATS:
        raise ValueError(f"format must be one of {', '.join(MESH_FORMATS)}")

    def write(path):
        result = export.export_mesh(str(path), export.MeshExportOption.BaseMesh)
        if result.status != export.ExportStatus.Success:
            raise RuntimeError(f"Mesh export failed: {result.message}")

    return _receipted(operation, params, root, f"mesh.{kind}", write, {"format": kind})

def map_source(value):
    if type(value) in (int, float) or (isinstance(value, str) and re.fullmatch(
            r"\s*[0-9.]+\s*", value)):
        number = float(value)
        if number not in (0.0, 1.0):
            raise ValueError("Painter export supports only the constants 0 and 1")
        return "defaultMap", "white" if number else "black", False
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Channel sources must be a map name, 1-<map> or 0/1")
    text = value.strip().lower()
    if text.startswith("1-"):
        if text[2:].strip() == "roughness":
            return "virtualMap", "Glossiness", False
        raise ValueError(f"Painter export cannot invert {value[2:].strip()}; only 1-roughness "
                         "(Glossiness) is supported")
    if text in DOCUMENT_MAPS:
        return ("documentMap", *DOCUMENT_MAPS[text])
    if text in MESH_MAPS:
        return "meshMap", text, MESH_MAPS[text]
    if text in VIRTUAL_MAPS:
        return ("virtualMap", *VIRTUAL_MAPS[text])
    raise ValueError(f"Unknown map source {value}")

def bit_depth(value):
    if value is None:
        return None
    text = str(value) if type(value) is int else value
    if text not in {"8", "16", "16f", "32f"}:
        raise ValueError("bit_depth must be 8, 16, 16f or 32f")
    return text

def file_format(value, depth):
    if value is None:
        return None
    if value not in EXPORT_FORMATS:
        raise ValueError(f"file_format must be one of {', '.join(EXPORT_FORMATS)}")
    if depth is not None and depth not in EXPORT_FORMATS[value]:
        raise ValueError(f"{value} supports bit depths {', '.join(EXPORT_FORMATS[value])}")
    return value

def export_maps(specs, default_format, default_depth):
    if not isinstance(specs, list) or not 1 <= len(specs) <= 16:
        raise ValueError("maps must list 1 to 16 output maps")
    maps, names = [], set()
    for spec in specs:
        if not isinstance(spec, dict) or not set(spec) <= {"name", "format", "bit_depth",
                                                           "channels"}:
            raise ValueError("Each map needs name and channels, optionally format and bit_depth")
        name = spec.get("name")
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_\-.()$]{1,128}", name)
                or name.startswith(".") or ".." in name
                or not set(re.findall(r"\$[A-Za-z]*", name)) <= NAME_TOKENS):
            raise ValueError(f"Invalid map name {name!r}; use letters, digits, _-.() and "
                             f"{', '.join(sorted(NAME_TOKENS))}")
        if name in names:
            raise ValueError(f"Duplicate map name {name}")
        names.add(name)
        depth = bit_depth(spec.get("bit_depth")) or default_depth
        fmt = spec.get("format") or default_format or "png"
        if depth is None:
            depth = "16f" if fmt == "exr" else "16"
            if fmt in EXPORT_FORMATS and depth not in EXPORT_FORMATS[fmt]:
                raise ValueError(f"{fmt} requires an explicit bit_depth; use PNG/TIFF/EXR "
                                 "to retain high precision")
        file_format(fmt, depth)
        channels = spec.get("channels")
        if not isinstance(channels, dict) or not channels:
            raise ValueError(f"Map {name} needs channels")
        entries, targets = [], []
        for key, value in channels.items():
            if key not in {"R", "G", "B", "A", "RGB", "L"}:
                raise ValueError("Channel keys must be R, G, B, A, RGB or L")
            kind, source, color = map_source(value)
            for target in (["R", "G", "B"] if key == "RGB" else [key]):
                if target in targets:
                    raise ValueError(f"Map {name} writes {target} twice")
                targets.append(target)
                if kind == "defaultMap":
                    channel = "R"
                elif color and target in {"R", "G", "B"}:
                    channel = target
                else:
                    channel = "L"
                entries.append({"destChannel": target, "srcChannel": channel,
                                "srcMapType": kind, "srcMapName": source})
        if set(targets) - {"A"} not in ({"R", "G", "B"}, {"L"}):
            raise ValueError(f"Map {name} must write R, G and B, or L, plus optional A")
        maps.append({"fileName": name, "channels": entries,
                     "parameters": {"fileFormat": fmt, "bitDepth": depth, "dithering": False}})
    return maps

def _export(params, root):
    from substance_painter import export, project, textureset

    started = time.monotonic()
    folder = workspace_paths.output_path(root(), required(params, "directory"))
    provenance = _receipt_provenance(
        params.get("source_manifest"), params.get("source_file"), root()
    )
    preset, specs = params.get("preset"), params.get("maps")
    if (preset is None) == (specs is None):
        raise ValueError("Pass exactly one of preset or maps")
    depth = bit_depth(params.get("bit_depth"))
    fmt = file_format(params.get("file_format"), depth)
    padding = params.get("padding", "infinite")
    if padding not in PADDING:
        raise ValueError(f"padding must be one of {', '.join(PADDING)}")
    dilation = params.get("dilation_distance")
    if dilation is not None and (type(dilation) is not int or not 0 <= dilation <= 256):
        raise ValueError("dilation_distance must be an integer from 0 to 256")
    if dilation is not None and padding not in DILATED_PADDING:
        raise ValueError(f"dilation_distance needs padding {', '.join(DILATED_PADDING)}")
    rule = {"paddingAlgorithm": padding}
    if padding in DILATED_PADDING:
        rule["dilationDistance"] = 16 if dilation is None else dilation
    if params.get("resolution") is not None:
        rule["sizeLog2"] = power_of_two(params["resolution"], "resolution", 128, 8192)
    sets = texture_sets_named(textureset, names_list(params, "texture_sets"))
    tiles = params.get("udim_tiles")
    if tiles is not None:
        if (not isinstance(tiles, list) or not 1 <= len(tiles) <= 100 or any(
                not isinstance(tile, list) or len(tile) != 2
                or any(type(c) is not int or not 0 <= c <= 99 for c in tile) for tile in tiles)):
            raise ValueError("udim_tiles must list 1 to 100 [u, v] integer pairs")
        for item in sets:
            available = ({(tile.u, tile.v) for tile in item.all_uv_tiles()}
                         if item.has_uv_tiles() else set())
            if not {tuple(tile) for tile in tiles} <= available:
                raise ValueError(f"Texture Set {item.name()} lacks some requested UV tiles")
    config = {
        "exportShaderParams": False,
        "exportPath": str(folder),
        "exportList": [{"rootPath": item.name(), **({"filter": {"uvTiles": tiles}} if tiles
                                                    else {})} for item in sets],
        "exportParameters": [{"parameters": rule}],
    }
    if specs is None:
        presets = {item.url for item in export.list_predefined_export_presets()}
        if preset not in presets:
            raise ValueError("Choose a predefined preset URL returned by export_presets")
        config["defaultExportPreset"] = preset
        if fmt:
            rule["fileFormat"] = fmt
        if depth:
            rule["bitDepth"] = depth
    else:
        config["defaultExportPreset"] = CUSTOM_PRESET
        config["exportPresets"] = [{"name": CUSTOM_PRESET,
                                    "maps": export_maps(specs, fmt, depth)}]
    planned = export.list_project_textures(config)
    files = [Path(path).resolve() for paths in planned.values() for path in paths]
    if not files or any(
        not path.is_relative_to(folder) or path == folder or path.exists() for path in files
    ):
        raise ValueError("Preset produced empty, existing, or out-of-directory output paths")
    if flag(params, "dry_run", True):
        return {"dry_run": True, "files": [str(path) for path in files],
                "provenance": provenance}
    with new_output_directory(folder):
        result = export.export_project_textures(config)
        actual = [Path(path).resolve() for paths in result.textures.values() for path in paths]
        if result.status != export.ExportStatus.Success:
            raise RuntimeError(f"Export status: {result.status.name}; {result.message}.")
        if not actual or any(
            not path.is_relative_to(folder) or not path.is_file() or path.stat().st_size == 0
            for path in actual
        ):
            raise RuntimeError("Export output does not match the requested directory")
        inputs = []
        try:
            file_path = project.file_path()
        except Exception:  # noqa: BLE001 -- unsaved or unavailable project path
            file_path = None
        if file_path and Path(file_path).resolve().is_relative_to(root()):
            inputs.append(Path(file_path))
        manifest = receipts.build(
            "painter", "export", root(), inputs=inputs, outputs=actual,
            parameters={"preset": preset, "maps": specs,
                        "texture_sets": [item.name() for item in sets],
                        "resolution": params.get("resolution"), "file_format": fmt,
                        "bit_depth": depth, "padding": padding,
                        "dilation_distance": dilation, "udim_tiles": tiles},
            seconds=time.monotonic() - started, version=_painter_version(),
            provenance=provenance,
        )
        manifest_path = receipts.write(folder, manifest)
    return {
        "dry_run": False,
        "status": result.status.name,
        "files": [str(path) for path in actual],
        "omitted_files": sorted(str(path) for path in set(files) - set(actual)),
        "provenance": provenance,
        "manifest": str(manifest_path),
    }

