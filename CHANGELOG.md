# Changelog

Versions come from git tags; a pull request adds its lines under Unreleased and never edits a version.

## Unreleased

### Fixed

- Use Pillow with the upstream ImageMath security fix.

## 0.16.0 - 2026-12-23

### Added

- Painter `inspect` action `parameters` reads generator, filter and Substance fill values.
- Painter `capture` writes a channel PNG or a viewport and window PNG.
- Painter `bake_status` and `project_wait_ready` are dedicated read-only tools.
- Designer `material_info`, `graph_inspect` and `graph_catalog` are dedicated read-only tools.
- Designer live plugin serves graph requests while Designer is running.
- Sampler `sampler_capture` writes a 3D view PNG with `render_scene`.
- Sampler `photo-to-material` writes a photo-to-material batch job.

### Fixed

- `SamplerStatus.running` accepts `null` when the process state is unknown.
- Painter `inspect` returns `{connected: false, reason}` when Painter is unreachable.
- Painter `bake_status` returns `{connected: false, reason}` when Painter is unreachable.
- Painter `wait_ready` returns immediately when Painter is unreachable.
- Painter material fill parameters are readable, and queued inspection and capture report a busy connection.
- Designer live graph requests leave the server responsive, skip expired queued work, and unload packages they opened on failure.
- Designer `material_info` and `graph_inspect` accept `builtin:templates/<name>` so a read with no workspace file can succeed.
- Painter viewport capture rejects a Texture Set that is not active.
- Designer live graph authoring keeps incomplete packages out of the output directory after a timeout.
- Sampler inspect timeout defaults to 120 seconds and names a quit-and-retry recovery.
- Sampler uses the renamed Unreal Engine 5 export preset and reports native export failures promptly.
- Windows is not a claimed platform.

### Changed

- Painter bake tools table lists `cancel` and `lease_id`.
- Painter and Sampler in-app operations are split across sibling modules behind the same dispatch.
- Eval catalog budgets match the dedicated read-only and capture tools.
- Painter `capture`, `bake_status` and `project_wait_ready` advertise dedicated result schemas.
- Designer `material_info` and `graph_inspect` advertise built-in template path examples.

## 0.15.0 - 2026-11-21

### Added

- Painter `layer_edit` action `projection` places a fill layer or fill effect in UV, triplanar, or planar projection.
- Painter `layer_edit` projection accepts mirror and radial symmetry on triplanar and planar fills.
- Sampler `sampler_layer` action `expose` and batch step `expose` publish a layer parameter with a label and group; grouped SBSAR export requires Designer’s `sbscooker`.
- Designer graph `expose` writes optional `group` and `description` annotations, and inspect reports input annotation values.
- Painter `export_textures` accepts `target` `unreal`, `unity`, or `blender` and expands it to channel maps.

### Fixed

- `texture_io.describe` is back: it reports a PNG, TIFF or EXR file's format, bit depth, sample type, size and channel count.

## 0.14.0 - 2026-11-18

### Added

- Channel pack maps take `srgb: true` to sRGB-encode R, G and B; receipts record it.
- Painter `layer_edit` effects `levels`, `filter`, `anchor_point`, `color_selection` and `compare_mask` in a layer's content or mask.
- Painter `layer_edit sbsar_update` replaces a project graph with the same graph from a re-cooked `.sbsar`; `project update_resources` applies Painter's reloaded resources.
- Painter `texture_set_settings mesh_maps` binds workspace images, such as Designer bakes, as mesh maps.
- Painter `project` actions `save_as`, `save_template`, `export_mesh` and `display` (environment, color LUT, tone mapping).
- Designer `material render` sets image inputs, boolean toggles and non-square sizes.
- Designer `bake antialiasing` supersamples every projecting baker.
- Designer `graph inspect` and `catalog` without `directory` write nothing; the catalog is cached per Designer version.
- Painter `brush stroke` takes `uv: true` points in the UV tile; `prepare` reports the tile's viewport position as `viewport.uv`.

### Changed

- Painter `texture_fill` accepts PNG, EXR and TIFF up to 8192 px; float images bind in the working color space.
- An unknown Painter blend mode lists every valid name.
- Painter `layer_edit` and `brush` and every Sampler editing tool refuse arguments the chosen action does not use.
- `CAVI_SUBSTANCE_WORKSPACE` must be an absolute path; a relative value is refused.
- Painter and Sampler in-app code uses MCP Core's workspace, file and journal modules; requires MCP Core 0.1.5.
- Output directory cleanup and tree removal come from MCP Core's workspace module.
- Receipt manifests are written with MCP Core's durable JSON writer and readable by the owner only.
- Receipts and job files containing NaN or Infinity are refused.
- Designer graph errors raised inside Designer keep their exception type.
- Designer bake `timeout_seconds` bounds all maps together (default 1800, at most 36000).
- Designer bake `max_frontal` and `max_rear` accept 0 to 100, as in Painter.
- 16-bit PNG output uses per-row PNG filters and is decoded without a per-row Python loop.
- The pack memory limit counts working memory, not only decoded sources.

### Fixed

- Painter native brush strokes refuse a window handle that is not an `NSView` instead of crashing Painter.
- Painter refuses a missing input file with the workspace input message instead of an OS error naming the absolute path.
- Painter removes failed outputs that contain read-only files.
- The Designer authoring lock is released explicitly on Windows.
- A Sampler progress line split across two writes is delivered once complete instead of dropped; progress reads only new bytes.
- The `sampler_inspect` input schema refuses the arguments an action does not use, as the tool does; `project` and `asset` are omitted, never null.
- Sampler export completeness matches maps at the end of file names, so `normal` is no longer satisfied by an asset named `NormalRock` and `metallic` by an ORM map.
- Painter strokes keep sub-pixel positions instead of truncating to whole pixels.
- Designer render keeps every output that shares a usage, records all outputs in the receipt and refuses to pack an ambiguous usage.
- Painter `brush` checks the mouse buttons macOS reports as held, so a button Qt still records after its release no longer blocks brush input.

## 0.13.0 - 2026-11-09

### Changed

- Requires Python 3.15 or newer; scripts embedded in Substance applications retain Python 3.11 compatibility.
- Use MCP Core for application discovery, tool responses, schemas, and subprocess execution.

### Fixed

- Match Designer input bounds to native property types and set graph resolutions with absolute inheritance.
- Declare Designer resource status fields and reject undeclared tool arguments.
- Start Painter in the background when requested.

## 0.12.0 - 2026-11-03

### Added

- Shared precision-preserving texture readers, original storage descriptors and PNG16 writing for material handoffs.
- Canonical pure response-schema helpers for independent MCP adapters.

## 0.11.0 - 2026-11-03

### Added

- Editable native Designer graphs with node discovery, connections, exposed inputs and semantic outputs.
- Painter brush presets, uniform channel values, enable toggles, erase and paint-mask targeting.
- Working texture-set resolution and source-format controls with 16-bit project defaults.
- TIFF16/float and EXR source readers and 16-bit TIFF channel packing.

### Fixed

- Default Designer mesh-map bakes to EXR and material renders/packing to 16-bit output.
- Preserve native brush input tracking without application-wide Python Qt event filters.
- Reject signed, HDR and nonfinite samples before integer channel packing.
- Require OpenEXR 3.5.3 or newer for compatible header-only image inspection.


### Added

- Native macOS Painter brush strokes with pressure, viewport previews and stale-target checks.
- Real paint-layer creation through `layer_edit`.

### Fixed

- Preserve 16-bit RGB and RGBA PNG samples during channel packing, including interlaced sources.
- Accept Sampler color parameters with placeholder zero bounds while enforcing numeric limits.
- Validate Sampler enum parameters against their declared choices and toggles against zero or one.

## 0.9.0 - 2026-11-02

### Added

- Declared response fields for all Painter, Designer and Sampler tools.
- Action-specific response validation that preserves existing wire shapes and extra details.
- Report output conversion failures as uncertain outcomes without suggesting a retry.

## 0.8.1 - 2026-11-02

### Fixed

- Report unknown tool names as rejected requests with a tool-discovery recovery hint.

## 0.8.0 - 2026-11-02

### Added

- Declared status responses for Painter, Designer and Sampler, plus ownership, texture export and bake results.
- Structured failure codes, outcome and recovery hints alongside readable MCP errors.

### Changed

- Omit redundant discovery schema titles without changing validation constraints.

## 0.7.1 - 2026-10-31

### Fixed

- A process that only names an application's binary as an argument, such as Adobe's IPC
  broker (`-launchedbyvulcan <executable>`), no longer counts as that application running;
  a binary must be the process's first argument.

## 0.7.0 - 2026-10-31

### Added

- MIT `LICENSE`.
- Governance files: `SECURITY.md` (private vulnerability reporting and scope), `CONTRIBUTING.md`,
  `.pr-gates` (the commands CI runs), issue forms, a pull request template and a Dependabot
  configuration for `uv`, `npm` and GitHub Actions.
- Trademark and non-affiliation notice in the README.
- Versioned documentation for cavi-ai.xyz in `docs/substance-mcp/source`; the release workflow
  builds, verifies and attaches it to each GitHub release, and the README links to it instead of
  repeating it.
- CI on Linux, macOS and Windows across Python 3.11-3.13 with pinned actions, a lowest-dependency
  leg, CodeQL, a package smoke test (`npm run verify:package`), a tag-driven release workflow
  with PyPI trusted publishing, and a nightly upgrade and vulnerability canary. Install with
  `uv tool install cavi-substance-mcp`.
- Windows support for Designer and Sampler: default install paths under `Program Files`
  (`%ProgramFiles%` is honoured), `tasklist` to see whether an application is running,
  `taskkill /T /F` to end a timed-out tool and everything it started, and read-only files are
  cleared when a failed output is removed. The fake Designer and Sampler programs install as
  `.cmd` launchers on Windows, so the tests can run there. The Windows CI leg stays
  experimental until it has run green on a real runner.
- Designer and Sampler executables are also found on `PATH`, after an environment override
  and the platform's default install location.
- `CAVI_SAMPLER_SCRIPT_PATH` overrides the startup-scripts folder `sampler_status` reports.
- An import-closure test proves the code that runs inside Painter and Sampler imports only the
  standard library and, for Sampler, no host-side module.

### Changed

- Requires the MCP Python SDK 2.3 or later. The servers use its `MCPServer` and re-raise
  anticipated failures (invalid arguments, refused paths, an unavailable or busy
  application) as tool errors, so their messages still reach the client; other exceptions
  are reported without their details.
- Pillow requires 13.0 or later; the locked 12.3.0 had known vulnerabilities fixed in 13.0.0.
- Package metadata: readme, MIT license expression and license file, authors, keywords,
  classifiers, project URLs and a description naming all three applications. The build
  requires `hatchling>=1.27`.
- The source distribution contains only `src/`, `tests/`, `evals/`, `examples/`, the README,
  `LICENSE`, `CHANGELOG.md` and `pyproject.toml`.
- Ruff checks the `E`, `F`, `I`, `B`, `UP` and `SIM` rule sets, including the 100-character line
  limit (`E501`).
- `.gitignore` covers local plans, worktrees, editor state, logs, build output and Substance
  `.ssa` and `.spt` files.
- Receipt verification is its own command, `cavi-substance-receipts verify` and `chain`
  (module `cavi_substance_mcp.receipts_cli`), shared by all three servers. It replaces
  `cavi-substance-mcp receipts ...`, which is removed; the arguments, output and exit codes
  are unchanged. `npm run verify:package` runs it from the installed wheel.
- The Painter server lives in the `cavi_substance_mcp.painter` subpackage, like Designer and
  Sampler: `server`, `client`, `runtime` and `cli` moved there under the same names, and
  `painter_operations` is now `painter.operations`. `cavi-substance-mcp` runs
  `cavi_substance_mcp.painter.server:main`, and the module to run with `python -m` is
  `cavi_substance_mcp.painter.server`. The old import paths are gone; there are no aliases.

### Changed (breaking)

- The default workspace is `~/Documents/SubstanceMCP`; set `CAVI_SUBSTANCE_WORKSPACE` to keep
  using a previous folder. Only the default is created on
  demand. A workspace named by `CAVI_SUBSTANCE_WORKSPACE` must already exist, and a missing one
  is refused with a message instead of being created. Read-only calls never create it; a Sampler
  call does, because it holds its lock file there.
- `SAMPLER_SCRIPT_PATH` is read as `CAVI_SAMPLER_SCRIPT_PATH` for the scripts folder that
  `sampler_status` reports, with no alias. The variable each launch sets for the Sampler it
  starts is still Adobe's own `SAMPLER_SCRIPT_PATH`.
- The deprecated Designer `sampler` tool is removed, and `designer_status` no longer has a
  `sampler` entry. Use `cavi-substance-sampler-mcp`.
- `designer_status` no longer lists `sbsupdater`, which no operation uses.
- Painter no longer adopts edit-lease state left by lease versions that were never released
  (`_cavi_mcp_lease_v2` and the unversioned attribute).
- Painter: `bake` gains `action="cancel"`. Deleting a node whose subtree holds layers this
  lease did not create requires `confirm_name`. `layer_edit` times out after 120 seconds.
- Sampler: `sampler_build` defaults to `dry_run=true`. `sampler_asset action="delete"`
  requires `confirm=true`, and `sampler_asset` and `sampler_layer` are annotated
  destructive. `sampler_inspect action="project"` requires `project`. `sampler_export`
  rejects `target` with a non-image `format` instead of switching it to PNG. Creating an
  asset whose name already exists is refused.
- Receipts: inputs supplied by an application, such as a Designer built-in template, are
  recorded as schema 2 `app-resource` rows (name, SHA-256 and tool version) instead of
  absolute paths. Receipts without such inputs stay schema 1, and both schemas are read.
  Recording a missing file or a path outside the workspace is an error.
- Sampler job manifests are standard receipts: workspace-relative paths only, per-export
  receipts listed as outputs, and atomic writes. The top-level `app_name`, `workspace` and
  `app.executable` fields are gone.

### Fixed

- Sampler refuses a resource that changed while it was imported instead of reporting it
  verified.
- Batch preflight reports a step that names a duplicated asset as ambiguous.
- Channel packing quantizes each plane straight into the output image and frees sources
  after their last use, and refuses packs that would decode more than 2 GiB.
- Painter accepts schema 2 receipts as `source_manifest` and refuses to record a missing
  output; it now uses the shared receipts module instead of its own drifted copy.
- A Designer or Sampler program whose grandchild kept its output pipe open held the call until
  the timeout and then reported a timeout for a run that had already finished. A call now ends
  when the process exits.
- Designer output that exceeds the limit is no longer silently shortened: a cut `sbsrender`
  report is an error and error messages say when output was dropped.
- A timed-out Designer tool is asked to stop (SIGTERM) before it is killed, like Sampler.
- `runtime start` refuses to launch when it cannot tell whether Painter is already running.
- `serverInfo.version` reports the package version instead of the MCP SDK version.
- Painter tool calls run off the event loop and are serialized, so a long call no longer
  blocks other requests, and a request cancelled while queued is never sent.
- A lost bake end event no longer blocks every later Painter call.
- `.sbsar` imports use the bytes that were hashed.
- `wait_ready` requires that Painter is not baking and no mesh reload is pending.
- Failed exports and `save_copy` calls remove the directory they created.
- Non-ASCII lease ids, enum non-members as `blend_mode`, non-boolean `dry_run` values and
  duplicate names on rename are rejected.
- Painter transport errors and HTTP 5xx responses are reported as unavailable, and each
  request has a wall-clock deadline.
- Sampler batch exports work for asset names that are not already directory-safe.
- The `--version` probe of a Designer or Sampler program waits at most 5 s instead of 20 s, and a
  Sampler launch counts it against the call's timeout instead of adding to it.
- Receipts, batch job files and Painter's `source_manifest` larger than 8 MiB are refused with
  a message instead of being read whole.
- When a failed Designer or Sampler operation cannot remove the output directory it created,
  the error names what is left.
- A cancelled batch job releases the workspace lock and removes its directory.
- Every Sampler launch takes the workspace lock.
- Single Sampler operations edit a copy of the project and replace it only on success.
- A non-zero Sampler exit fails the call.
- Target exports wait for every expected map to be complete, with no file changing size for one
  second, before hashing; a pause in Sampler's flush no longer records a partial file.
- Job validation applies the runtime's naming rules before Sampler launches.
- A job whose input changes while it runs fails.
- A batch job saves its project before an export when it has unsaved changes, so each export
  receipt records the project it was exported from and a new project's first export no longer
  fails on a missing `.ssa`.
- The Painter simulator in `evals/` accepts only the two expressions the client sends and no
  longer evaluates request text.

## 0.6.0 - 2026-10-30

### Added

- Painter server (`cavi-substance-mcp`) with seven stdio tools: `painter_status`,
  `session_control`, `project`, `inspect`, `layer_edit`, `export_textures` and `bake`. It uses
  Painter's documented remote-scripting API over IPv4 loopback. Tool arguments reach Painter as
  data through an allowlisted set of operations; the server never accepts caller-provided
  Python or JavaScript.
- Painter project operations: `open`, `create` (UDIM, templates, per-fragment tangents), `save`,
  `save_copy`, guarded `close`, `wait_ready` and `reload_mesh`.
- Painter inspection of texture sets, the recursive layer stack with masks, effects and channel
  sources, export presets, shelf resources and bake settings.
- Painter layer authoring: uniform fills, embedded base-color texture fills, groups, masks, smart
  materials, smart masks, generators, `.sbsar` fills, property edits and guarded deletion.
- Painter mesh-map baking with asynchronous status, and texture export with a dry-run default,
  channel packing, resolution, format and bit-depth control, texture-set and UDIM tile
  subsets, and a `manifest.json` receipt.
- Shared application ownership for Painter: `session_control` claims, renews, releases and
  breaks leases, and every mutation requires the `lease_id`. Lease state is versioned and
  migrates from older clients.
- `cavi-substance-mcp runtime start` and `runtime status` launch the installed Painter with
  remote scripting enabled on macOS, without closing open projects.
- Designer server (`cavi-substance-designer-mcp`) with `designer_status`, `material` (`info`,
  `cook`, `render`, `pack`) and `bake`, built on `sbscooker`, `sbsrender` and
  `substance3d_baker`. Each output file is verified and a timeout kills the process group.
- Sampler server (`cavi-substance-sampler-mcp`) with eight tools: `sampler_status`,
  `sampler_inspect`, `sampler_project`, `sampler_asset`, `sampler_layer`, `sampler_export`,
  `sampler_build` and `sampler_pack`. Each call launches Sampler with `--run-script-silent`.
- Engine-agnostic Sampler batch jobs: a JSON job schema, a target registry (`unreal`, `unity`,
  `blender`, `generic`), and the `run`, `validate`, `schema`, `pack` and `doctor` commands of
  the batch CLI. A job writes one atomic directory with a manifest, step timings and
  `progress.jsonl`; `run` takes several jobs with `--continue-on-error`, and concurrent jobs
  serialize on a workspace lock.
- Sampler preflight: `validate --check-sampler`, `--check-project` and `--check-build` (also
  `sampler_build` with `dry_run`) and `doctor --launch` check targets, presets, import options,
  filters, materials, channels and blend parameters before a job runs.
- Sampler source-project jobs that copy an existing `.ssa` before opening it, and authoring
  steps for metadata, channel activation, layer applies-to channels and blend parameters.
- Channel packing for Painter, Designer and Sampler from one shared spec, including the
  standalone `sampler_pack` tool and CLI command.
- Cross-application receipts: file-producing operations in all three servers write a
  `manifest.json` with SHA-256 hashes. `cavi-substance-mcp receipts verify` and
  `receipts chain` check a manifest, every file it records and its provenance links, and
  Painter `sbsar_fill` and Sampler `import_resource` verify a source receipt or hash before
  importing. `examples/pipeline/designer-to-painter/` shows a complete handoff.
- MCP evaluation of all three servers with pinned `@cavi-ai/mcp-eval` 0.8.0: protocol and core
  manifests, an explicitly simulated Painter API, and fake Designer and Sampler executables.
  CI runs the unit tests, Ruff and the six `npm run eval:*` scripts.

### Changed

- The Designer `sampler` tool is deprecated in favor of `cavi-substance-sampler-mcp` and is kept
  for compatibility.
- Painter's transport caches its operation payload in the application by SHA-256, applies
  per-operation timeouts, and separates a timed-out call (outcome unknown) from an unreachable
  application.
- `painter_status` no longer creates the workspace directory.

### Fixed

- Painter texture export supplies the parameters Painter requires.
- The Painter payload is self-contained, so it runs inside the application without importing
  the package.
- Failed `texture_fill` calls clean up their temporary files and report any file that could
  not be removed.
