import json
import shutil


class _Preflight:
    """Checks a batch job's steps against a source project without changing it."""

    def __init__(self, ssa, job: dict):
        self.ssa = ssa
        listed = [(_get(item, "name"), item) for item in ssa.get_project_assets()]
        self.assets = dict(listed)
        names = [name for name, _ in listed]
        self.ambiguous = {name for name in names if names.count(name) > 1}
        self.virtual_assets = set()
        self.virtual_layers = {name: set() for name in self.assets}
        self.unknown_layers = set()
        self.removed = {name: set() for name in self.assets}
        self.layers_of = {}
        self.problems, self.warnings = [], []
        self.declared, self.undeclared_import = set(), False
        for step in job["steps"]:
            if isinstance(step, dict) and step.get("action") == "import_resource":
                if step.get("resources"):
                    self.declared.update(step["resources"])
                else:
                    self.undeclared_import = True

    def asset_list(self) -> str:
        return ", ".join(sorted(self.assets)[:64])

    def check(self, index: int, step) -> None:
        if not isinstance(step, dict):
            self.problems.append(f"step {index}: must be an object")
            return
        action = step.get("action")
        prefix = f"step {index} ({action})"
        if action == "create_asset":
            self.create_asset(step, prefix)
            return
        if action == "import_resource":
            return
        if action in ("insert_filter", "insert_material"):
            self.resource_exists(step, action, prefix)
        if action == "export":
            self.export(step, prefix)
            return
        asset_name = step.get("asset")
        if not asset_name:
            self.problems.append(f"{prefix}: asset is required")
        elif asset_name in self.virtual_assets:
            self.step_on_created_asset(step, action, asset_name, prefix)
        elif asset_name not in self.assets:
            self.problems.append(
                f"{prefix}: asset {asset_name!r} not found; assets: {self.asset_list()}")
        elif asset_name in self.ambiguous:
            self.problems.append(
                f"{prefix}: asset {asset_name!r} is ambiguous; rename one of the duplicates")
        elif action in ("import_images", "import_textures"):
            self.unknown_layers.add(asset_name)
        elif action in ("insert_filter", "insert_material"):
            layer = step.get("filter") if action == "insert_filter" else step.get("material")
            self.virtual_layers.setdefault(asset_name, set()).add(layer)
        elif action in ("set_metadata", "activate_channels", "deactivate_channels"):
            return
        elif action in _LAYER_ACTIONS:
            self.layer_step(step, action, asset_name, prefix)
        else:
            self.problems.append(f"{prefix}: unknown action")

    def create_asset(self, step: dict, prefix: str) -> None:
        name = step.get("name")
        if name in self.assets or name in self.virtual_assets:
            self.problems.append(f"{prefix}: asset {name!r} already exists")
            return
        self.virtual_assets.add(name)
        self.virtual_layers.setdefault(name, set())
        self.unknown_layers.discard(name)
        self.removed.setdefault(name, set())

    def resource_exists(self, step: dict, action: str, prefix: str) -> None:
        name = step.get("filter") if action == "insert_filter" else step.get("material")
        if name in self.declared:
            return
        if self.undeclared_import:
            self.warnings.append(
                f"{prefix}: resource check skipped for {name!r}; "
                "imported resources are undeclared"
            )
            return
        getter = self.ssa.get_filters if action == "insert_filter" else self.ssa.get_materials
        kind = "filter" if action == "insert_filter" else "material"
        if not any(_resource_name(item) == name for item in getter(name)):
            self.problems.append(f"{prefix}: {kind} {name!r} not found")

    def export(self, step: dict, prefix: str) -> None:
        names = ([step.get("asset")] if step.get("asset") else []) + (step.get("assets") or [])
        for name in names:
            if name not in self.assets and name not in self.virtual_assets:
                self.problems.append(
                    f"{prefix}: asset {name!r} not found; assets: {self.asset_list()}")
        if step.get("all_assets") and not self.assets and not self.virtual_assets:
            self.problems.append(f"{prefix}: all_assets export has no assets")

    def step_on_created_asset(self, step, action, asset_name, prefix) -> None:
        self.warnings.append(
            f"{prefix}: asset {asset_name!r} is created earlier; structure not preflighted"
        )
        if action == "insert_filter":
            self.virtual_layers.setdefault(asset_name, set()).add(step.get("filter"))
        elif action == "insert_material":
            self.virtual_layers.setdefault(asset_name, set()).add(step.get("material"))
        elif action in ("import_images", "import_textures"):
            self.unknown_layers.add(asset_name)

    def layers(self, asset_name: str) -> list:
        # The source project is not changed during preflight, so list each asset once.
        if asset_name not in self.layers_of:
            self.layers_of[asset_name] = list(self.assets[asset_name].get_layers())
        return self.layers_of[asset_name]

    def layer_step(self, step: dict, action: str, asset_name: str, prefix: str) -> None:
        layer_name, position = step.get("layer"), step.get("position")
        layers = self.layers(asset_name)
        matches = [
            item for item in layers
            if _get(item, "name") == layer_name
            and (position is None or _get(item, "position") == position)
        ]
        if len(matches) > 1:
            self.problems.append(f"{prefix}: layer {layer_name!r} is ambiguous; provide position")
        elif matches:
            _LAYER_CHECKS[action](self, step, asset_name, matches[0], prefix)
        elif layer_name in self.removed.get(asset_name, set()):
            self.problems.append(f"{prefix}: layer {layer_name!r} was removed earlier")
        elif (layer_name in self.virtual_layers.get(asset_name, set())
              or asset_name in self.unknown_layers):
            self.warnings.append(
                f"{prefix}: layer {layer_name!r} is created earlier; structure not preflighted"
            )
        else:
            self.problems.append(
                f"{prefix}: layer {layer_name!r} not found; layers: "
                + ", ".join(f"{_get(item, 'name')}@{_get(item, 'position')}"
                            for item in layers[:64])
            )

    def collect(self, prefix: str, check) -> None:
        try:
            check()
        except Exception as exc:  # noqa: BLE001 -- every problem is collected, not raised
            self.problems.append(f"{prefix}: {exc}")

    def set_parameters(self, step, asset_name, layer, prefix) -> None:
        for identifier, value in (step.get("parameters") or {}).items():
            self.collect(prefix, lambda i=identifier, v=value: _parameter_value(
                _parameter(layer, i), v))

    def expose(self, step, asset_name, layer, prefix) -> None:
        try:
            rows = _exposure_rows(step.get("exposures"))
        except ValueError as exc:
            self.problems.append(f"{prefix}: {exc}")
            return
        for parameter_name, *_rest in rows:
            self.collect(prefix, lambda name=parameter_name: _unsupported_image(
                _parameter(layer, name)))

    def apply_preset(self, step, asset_name, layer, prefix) -> None:
        presets = _get(layer, "presets", []) or []
        if step.get("preset") not in presets:
            self.problems.append(
                f"{prefix}: preset {step.get('preset')!r} not found; presets: "
                + ", ".join(map(str, presets[:64]))
            )

    def set_channels(self, step, asset_name, layer, prefix) -> None:
        asset = self.assets[asset_name]
        for name in (step.get("applies_to") or []) + (step.get("blend_applies_to") or []):
            self.collect(prefix, lambda n=name: _resolve_usage(asset, n))

    def set_blend_parameters(self, step, asset_name, layer, prefix) -> None:
        blend = list(_get(layer, "blend_parameters", []) or [])
        if not blend:
            self.problems.append(f"{prefix}: layer has no blend parameters")
            return
        for identifier, value in (step.get("parameters") or {}).items():
            self.collect(prefix, lambda i=identifier, v=value: _parameter_value(
                _parameter_in(blend, i), v))

    def remove_layer(self, step, asset_name, layer, prefix) -> None:
        self.removed.setdefault(asset_name, set()).add(step.get("layer"))
        self.virtual_layers.get(asset_name, set()).discard(step.get("layer"))

def preflight_job(job: dict, workspace_path: str, project_path: str) -> dict:
    import substance_sampler as ssa

    if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
        raise TypeError("Job must be an object with steps")
    root = existing(workspace_path)
    project = input_file(root, project_path, PROJECT)
    if not ssa.open_project(str(project)):
        raise RuntimeError("Sampler could not open the preflight project")
    ssa.wait_for_computation()
    probe = _probe(ssa, root, {})
    check = _Preflight(ssa, job)
    for name in (job.get("project") or {}).get("assets") or []:
        if name not in check.assets:
            check.problems.append(
                f"asset {name!r} from project.assets is not in the source project"
            )
    for index, step in enumerate(job["steps"]):
        check.check(index, step)
    return {
        "project": rel(root, project),
        "probe": probe,
        "problems": check.problems,
        "warnings": check.warnings,
        "assets": sorted(check.assets),
    }

def _summary(result):
    if not isinstance(result, dict):
        return result
    compact = {key: value for key, value in result.items() if key not in ("assets", "layers")}
    layer = result.get("layer")
    if isinstance(layer, dict):
        compact["layer"] = {
            key: layer.get(key) for key in
            ("name", "type", "position", "output_usages", "parameters")
        }
    asset = result.get("asset")
    if isinstance(asset, dict):
        compact["asset"] = {
            key: asset.get(key) for key in
            ("name", "type", "material_model", "resolution", "layer_count")
        }
    outputs = result.get("outputs")
    if isinstance(outputs, list):
        compact["outputs"] = [
            {
                "kind": item.get("kind"),
                "asset": item.get("asset"),
                "directory": item.get("directory"),
                "files": item.get("files", []),
            }
            for item in outputs if isinstance(item, dict)
        ]
    return compact

def _dispatch_step(ssa, root, job_dir, project, step):
    action = step.get("action")
    arguments = {key: value for key, value in step.items() if key != "action"}
    arguments["project"] = project
    if action == "import_images":
        return action, _import_images(ssa, root, arguments)
    if action == "import_textures":
        return action, _import_textures(ssa, root, arguments)
    if action == "create_asset":
        return action, _create_asset(ssa, root, arguments)
    if action == "insert_filter":
        return action, _insert_filter(ssa, root, arguments)
    if action == "insert_material":
        return action, _insert_material(ssa, root, arguments)
    if action == "set_parameters":
        return action, _set_parameters(ssa, root, arguments)
    if action == "expose":
        return action, _expose(ssa, root, arguments)
    if action == "apply_preset":
        return action, _apply_preset(ssa, root, arguments)
    if action == "set_metadata":
        return action, _set_metadata(ssa, root, arguments)
    if action == "activate_channels":
        return action, _channels(ssa, root, arguments, True)
    if action == "deactivate_channels":
        return action, _channels(ssa, root, arguments, False)
    if action == "set_channels":
        return action, _set_channels(ssa, root, arguments)
    if action == "set_blend_parameters":
        return action, _set_blend_parameters(ssa, root, arguments)
    if action == "remove_layer":
        return action, _remove_layer(ssa, root, arguments)
    if action == "import_resource":
        return action, _import_resource(ssa, root, arguments)
    if action == "export":
        return action, _job_export(ssa, root, job_dir, project, step)
    raise ValueError(f"Unknown step action: {action}")

def execute_job(job: dict, workspace_path: str, version: str | None = None) -> dict:
    import substance_sampler as ssa

    if not isinstance(job, dict) or not isinstance(job.get("steps"), list):
        raise TypeError("Job must be an object with steps")
    _APP["version"] = version
    root = existing(workspace_path)
    job_dir = (root / str(job.get("directory", ""))).resolve()
    if job_dir == root or not job_dir.is_relative_to(root) or not job_dir.is_dir():
        raise ValueError("job directory must be an existing directory inside the workspace")
    project_spec = job.get("project") or {}
    source = project_spec.get("source")
    source_rel = None
    probe = None
    _BATCH["active"] = True
    try:
        if source is not None:
            source_path = input_file(root, source, PROJECT)
            copy_name = _name(
                project_spec.get("name") or source_path.stem, "project name"
            )
            project_path = job_dir / f"{copy_name}.ssa"
            shutil.copy2(source_path, project_path)
            if not ssa.open_project(str(project_path)):
                raise RuntimeError("Sampler could not open the copied project")
            ssa.wait_for_computation()
            source_rel = rel(root, source_path)
            unsaved = False
        else:
            project_name = _name(project_spec.get("name"), "project name")
            project_path = job_dir / f"{project_name}.ssa"
            # Sampler writes nothing until the project is saved.
            ssa.create_project(project_name, str(project_path))
            unsaved = True
        project = rel(root, project_path)
        _CURRENT["path"] = project_path.resolve()
        created = project_spec.get("asset")
        if created is not None:
            _create_asset(ssa, root, {
                "project": project, "name": created.get("name"),
                "model": created.get("model", "asm"), "preset": created.get("preset"),
            })
            unsaved = True
        ssa.wait_for_computation()
        if job.get("_probe"):
            probe = _probe(ssa, root, {})
        results = []
        total = len(job["steps"])
        progress = job_dir / "progress.jsonl"

        def report(event):
            with progress.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event, default=str) + "\n")

        for index, step in enumerate(job["steps"]):
            if not isinstance(step, dict):
                raise TypeError(f"Step {index} must be an object")
            action = step.get("action")
            started = time.monotonic()
            report({"step": index, "total": total, "action": action,
                    "status": "start"})
            try:
                if action == "export" and unsaved:
                    # Export receipts record the project, so it is saved as exported.
                    ssa.wait_for_computation()
                    _save_job_project(ssa, project_path)
                    unsaved = False
                action, result = _dispatch_step(
                    ssa, root, job_dir, project, step
                )
            except BaseException as exc:
                report({
                    "step": index, "total": total, "action": action, "status": "error",
                    "seconds": round(time.monotonic() - started, 3),
                    "error": f"{type(exc).__name__}: {exc}",
                })
                raise
            seconds = round(time.monotonic() - started, 3)
            report({"step": index, "total": total, "action": action, "status": "ok",
                    "seconds": seconds})
            if action in MUTATING:
                unsaved = True
            results.append({
                "index": index, "action": action, "seconds": seconds,
                "result": _summary(result),
            })
        ssa.wait_for_computation()
        if unsaved:
            _save_job_project(ssa, project_path)
    finally:
        _BATCH["active"] = False
        _CURRENT["path"] = None
    reply = {
        "directory": rel(root, job_dir),
        "project": project,
        "source": source_rel,
        "assets": [_asset(item) for item in ssa.get_project_assets()],
        "steps": results,
    }
    if probe is not None:
        reply["probe"] = probe
    return reply

