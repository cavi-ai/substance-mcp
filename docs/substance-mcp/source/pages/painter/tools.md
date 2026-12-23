# Painter tools

`cavi-substance-mcp` publishes Painter tools. Mutations need `lease_id` from a
`session_control` claim; see [Shared application ownership](session-ownership.md).

| Tool | Actions | Parameters |
|---|---|---|
| `painter_status` | — | none; returns `connected`, `open`, `file`, `needs_saving`, `busy`, `edition_state`, `baking`, `mesh_reload`, `workspace`, `workspace_exists` |
| `session_control` | `inspect`, `claim`, `renew`, `release`, `break` | `owner`, `expected_project`, `lease_id`, `ttl_seconds` (30–3600, default 600) |
| `project` | `open`, `create`, `close`, `save`, `save_copy`, `save_as`, `save_template`, `export_mesh`, `update_resources`, `display`, `wait_ready`, `reload_mesh` | `path` (open), `mesh_path` (create, reload_mesh), `normal_map_format`, `default_texture_resolution`, `source_precision` (`16` or explicit `template`), `udim`, `template` (workspace `.spt`), `tangent_space_per_fragment` (create), `preserve_strokes` (reload_mesh, default true), `expected_file`, `discard_unsaved` (close), `directory` (save_copy, save_as, save_template, export_mesh), `mesh_format` (export_mesh), `display`, `timeout_seconds` (wait_ready), `lease_id` |
| `inspect` | `texture_sets`, `layer_stack`, `export_presets`, `shelf`, `bake_settings`, `parameters` | `texture_set` (layer_stack; bake_settings filter; parameters), `query`, `usage`, `limit` (shelf), `uid` (parameters) |
| `capture` | `channel`, `viewport` | `texture_set`, new `directory`, `kind`, `channel` (channel capture), `lease_id` |
| `bake_status` | — | none; poll a running bake |
| `project_wait_ready` | — | `timeout_seconds` (default 60) |
| `layer_edit` | `fill`, `texture_fill`, `paint`, `group`, `fill_mask`, `smart_material`, `smart_mask`, `generator`, `sbsar_fill`, `sbsar_update`, `set_properties`, `delete`, `levels`, `filter`, `anchor_point`, `color_selection`, `compare_mask`, `projection` | `texture_set`, `name`, `uid`, `parent_uid`, `above_uid`, `base_color`, `base_color_texture`, `roughness`, `metallic`, `values`, `mask`, `resource`, `sbsar`, `source_manifest`, `expected_sha256`, `parameters`, `blend_mode`, `opacity`, `channel`, `visible`, `confirm_name`, `projection`, `symmetry`, `lease_id` |
| `brush` | `prepare`, `stroke`, `settings` | `texture_set`, `uid`, `directory`, `context_token`, `points`, `uv` (stroke), `settings`, `preset`, `channel_values`, `enabled_channels`, `mode`, `target`, `lease_id` |
| `texture_set_settings` | — | `texture_set`, `channel_formats`, `resolution`, `mesh_maps`, `lease_id` |
| `export_textures` | — | `directory`, `preset` or `maps`, `source_manifest` + `source_file` (optional provenance), `resolution`, `file_format`, `bit_depth`, `texture_sets`, `udim_tiles`, `padding`, `dilation_distance`, `dry_run` (default true), `lease_id` |
| `bake` | `start`, `status`, `cancel` | `texture_sets`, `maps`, `high_poly_meshes`, `resolution`, `antialiasing`, `max_frontal`, `max_rear`, `use_cage`, `cage_mesh`, `match`, `low_poly_suffix`, `high_poly_suffix`, `lease_id` (`cancel` and `start`) |

## Projects

- `open`/`create` run only with no project open. `create` waits for editable state and upgrades 8-bit source channels to 16-bit while preserving existing higher precision. Explicit `source_precision="template"` retains template formats and asynchronous loading. `udim` selects `ProjectWorkflow.UVTile`.
- `reload_mesh` is asynchronous: `wait_ready`, then read `painter_status.mesh_reload.status` (`SUCCESS`/`ERROR`).
- `close` targets the inspected `expected_file` (null for unsaved) and refuses unsaved edits unless `discard_unsaved=true`.
- `save` overwrites the project's existing workspace file; never-saved or out-of-workspace projects are refused.
- `save_copy` writes `project.spp` into a new directory without moving the open project. `save_as` does the same and moves the open project there.
- `save_template` writes the active Texture Set as `<name>.spt` into a new directory. `export_mesh` writes `mesh.<mesh_format>` (`fbx`, `obj`, `gltf`, `usd`, `dae`, `ply`; base mesh, no tessellation). Each writes a receipt manifest.
- `update_resources` applies resources Painter has reloaded but the project still references (`list_project_outdated_resources`) in one native replacement; on error nothing changes.
- `display` reads, or with `display` sets, `environment` and `color_lut` (shelf name or `resource://` URL) and `tone_mapping` (`Linear`, `ACES`; null on color-managed projects). A failure restores the previous settings.
- `wait_ready` polls status until `open && !busy && edition_state` or the timeout; read-only. It returns immediately when Painter is unreachable.

## Inspection

- `texture_sets` includes resolution, UV tiles and channel formats. `layer_stack` walks groups (depth ≤ 8, ≤ 512 nodes, `truncated` flags the cut) with masks, effects, visibility, per-channel blend mode and opacity, every channel source, and the projection mode of each fill.
- `shelf` searches resources (≤ 100) optionally filtered by `smart_material`, `smart_mask`, `material`, `generator`, `texture`, `environment`, `brush`; unfiltered results also label `filter` and `color_lut` resources. `bake_settings` lists per-set baking parameters and baked mesh maps.
- `parameters` reads the current values of a generator, filter or Substance fill at `uid`. `inspect` returns `{connected: false, reason}` when Painter is unreachable.
- `capture` writes a channel PNG (`kind=channel`) or the viewport and window PNGs (`kind=viewport`) into a new directory. Channel capture uses Painter export. For viewport capture on macOS, select the requested Texture Set in Painter first.
- `inspect` and `capture` return `{connected: true, busy: true, reason}` if their request times out in the queue before it is sent.

## Layers

- `fill` adds a uniquely named fill (sRGB color, raw roughness/metallic); `values` sets `normal`, `height`, `emissive`, `opacity`, `ao`, `user0`–`user7` when the Texture Set has them and refuses otherwise. `texture_fill` embeds a workspace PNG, EXR or TIFF (≤1 GiB, ≤8192 px) as base color: float EXR/TIFF in the working (linear) color space, integer images as sRGB; the imported resource stays on failure (Painter has no removal API).
- New layers go on top, inside `parent_uid` (a group) or above `above_uid`. `group`, `smart_material` and `sbsar_fill` need a unique `name`.
- `fill_mask` adds a `black`/`white` mask. `smart_mask` and `generator` insert a shelf resource (name or `resource://` URL; ambiguous names are refused) into a layer's mask, adding a black mask when missing.
- `sbsar_fill` imports a workspace `.sbsar` as a project resource and makes it the fill's material source; `parameters` sets substance inputs (color inputs refused). `source_manifest` verifies the `.sbsar` against a receipt before importing; `expected_sha256` verifies the file directly. Both refuse before any resource is imported. Generators accept `parameters` too.
- `sbsar_update` imports a re-cooked `.sbsar` (same verification) and replaces the graph at `resource` (the URL `sbsar_fill` returned) everywhere in the project; parameter values are kept. A mismatch changes nothing and reports the kept import.
- Effects go into layer `uid`'s content, or its mask when `mask` is given (a mask of that color is added when missing). `color_selection` and `compare_mask` always go in the mask. `levels` takes `input_min`, `input_max`, `gamma`, `output_min`, `output_max` (one number, or three for a color channel in content) and `clamp`; `channel` picks the affected channel. `filter` inserts a shelf filter `resource` and sets its substance `parameters`. `anchor_point` needs `name`. `color_selection` takes the ID map texture as `resource` and `colors` (`"#RRGGBB,..."`), `tolerance`, `hardness`, `output_value`, `background` (`Transparent`, `Black`, `White`, `Gray`). `compare_mask` takes `left_operand`/`right_operand` (`LayersBelow`, `ThisLayer`, `ThisMask`, `Constant`), `operation` (`LesserThan`, `WithinTolerance`, `GreaterThan`), `constant`, `tolerance`, `hardness` and `channel`.
- `set_properties` changes `name`, `visible`, `blend_mode` (Painter `BlendingMode` name; an unknown name lists them all) and `opacity` for one `channel` or all; failures restore previous values.
- `projection` places a fill layer or fill effect in UV, triplanar, or planar projection. See Fill projection.
- `delete` removes nodes this lease created; other nodes need `confirm_name` equal to the current name.
- Failed layer actions remove the nodes they created and report anything left.

## Fill projection

`layer_edit` action `projection` places a fill layer or fill effect (`uid`). `mode` is `UV`, `Triplanar`, or `Planar`. `Fill`, `Spherical`, `Cylindrical`, `Warp`, and `UVSetToUVSet` are refused.

`filtering_mode` is `BilinearHQ`, `BilinearSharp`, or `Nearest`. `uv_wrapping_mode` (`RepeatNone`, `RepeatHorizontally`, `RepeatVertically`, `Repeat`) applies to UV and Planar. `shape_crop_mode` (`CroppedToShape`, `ExtendsOutsideShape`) applies to Triplanar and Planar. `hardness` applies to Triplanar only. Crop is refused on UV. Wrap is refused on Triplanar.

`uv_transformation` takes `scale_mode` (`Factors` or `CustomPhysicalSize`, with `scale` in centimeters), `scale` and `offset` (two numbers), and `rotation`. UV offset is unavailable for Triplanar and is refused before the API is called. `MaterialPhysicalSize` is refused: it depends on resource physical-size metadata this server does not read.

`projection_3d` (`offset`, `rotation`, and `scale`) applies to Triplanar and Planar. Triplanar `offset`, `rotation`, and `scale` are 3-vectors. Planar `scale` is X and Y only: Z scaling is unavailable when projection mode is Planar and depth culling is disabled, and this action does not set depth culling or backface culling. UV refuses `projection_3d`.

`symmetry` mirrors or radially repeats a Triplanar or Planar fill. `mode` is `Mirror` or `Radial`; the parameters class selects the mode. `enabled` is required. `axis` is `X`, `Y`, or `Z`. `flip_u` and `flip_v` are booleans. `axis_position` is three numbers, each from -10 to 10. `Radial` also takes `count` (an integer from 2 to 16) and `angle_span` (a number from -360 to 360). `count` and `angle_span` are refused on `Mirror`. A value outside those ranges is refused before the symmetry API is called. UV refuses symmetry and does not change the projection. Only the fields that were sent are set. Parameters are applied first, then `enabled`, including when it is false. The projection result includes `symmetry` (`mode`, `enabled`, and those fields) only when the request sent it.

A failure restores the previous projection. When the request included symmetry and the previous projection was Triplanar or Planar, the previous symmetry parameters and enabled flag are restored too. `layer_stack` reports `projection_mode` on each fill layer and fill effect. Checked against the documented Painter Python API and the simulator; not run inside Painter.

## Export

- `export_textures` previews by default; only `dry_run=false` writes. `omitted_files` lists planned maps Painter did not emit. `source_manifest` plus `source_file` records verified provenance in the export manifest.
- `maps` packs channels: `{"name":"T_$textureSet_MaskMap","format":"png","bit_depth":16,"channels":{"R":"metallic","G":"ambientOcclusion","B":"0","A":"1-roughness"}}`. Keys `R`/`G`/`B`/`A`/`RGB`/`L`; sources are document maps (`baseColor`, `roughness`, …), mesh maps (`ambient_occlusion`, `curvature`, `thickness`, `id`, `position`, `world_space_normals`, `normal_base`, `bent_normals`), `normal_opengl`/`normal_directx`/`ao_mixed`, or `0`/`1`. `1-roughness` maps to Painter's Glossiness virtual map; other inversions and constants are refused.
- `target` is `unreal`, `unity`, or `blender`. This process expands it to channel maps, which omit per-map `format` and `bit_depth` so `file_format` and `bit_depth` still apply. `target` together with `preset` or `maps` is refused. An unknown target names `unreal`, `unity`, and `blender`. `unreal` (Unreal Engine 4 packed ORM): `T_$textureSet_BaseColor` RGB `basecolor`, `T_$textureSet_Normal` RGB `normal_directx`, `T_$textureSet_OcclusionRoughnessMetallic` R `ambientocclusion`, G `roughness`, B `metallic`. `unity` (Unity HDRP mask map: metallic, ambient occlusion, detail mask, smoothness): `T_$textureSet_BaseColor` RGB `basecolor`, `T_$textureSet_Normal` RGB `normal_opengl`, `T_$textureSet_MaskMap` R `metallic`, G `ambientocclusion`, B `0`, A `1-roughness`. `blender`: `T_$textureSet_BaseColor` RGB `basecolor`, `T_$textureSet_Normal` RGB `normal_opengl`, `T_$textureSet_Roughness` L `roughness`, `T_$textureSet_Metallic` L `metallic`.

## Baking

- `bake start` configures the selected sets (default all), disables the others, starts `bake_selected_textures_async` and returns. Poll `bake status` or `bake_status` until `busy=false`; `status` is `Success`, `Cancel` or `Fail`. `bake_status` returns `{connected: false, reason}` when Painter is unreachable. `bake cancel` requests a stop. High-poly and cage meshes are workspace files passed as file URLs. Other edits are refused while baking. `project_wait_ready` is the dedicated wait for an editable project.

## Timeouts

Timeouts: 60 s per call, 600 s for save, save_copy and export. A timeout means the outcome
is unknown; check `painter_status` before retrying. A refused connection means Painter is
not reachable. A timed-out export may have written partial files; inspect its destination
before proceeding. Export cancellation and warnings are reported as incomplete rather than
success.

## Response contracts and recovery

Status tools publish declared fields; additional existing details are retained.
Anticipated failures preserve readable text and add versioned error details with
code, operation, outcome, retry_safe and next_action. Transport/protocol failures
retain an unknown outcome even when caused by JSON decoding. Inspect the
application and outputs before deciding whether another mutation is appropriate.
Unexpected defects remain opaque.

## Native brush painting

On macOS, `layer_edit(action="paint")` creates a real Painter paint layer.
`brush(action="prepare", texture_set=..., uid=..., directory=..., lease_id=...)`
activates Painter, selects that layer and the 2D Base Color view, and
writes `viewport.png` and `painter.png` into a new workspace directory. Inspect
both images before dispatch. `mode="paint"` or `"erase"` selects the native tool;
`target="content"` paints a visible paint layer, while `target="mask"` paints an
existing layer mask. `layer_edit fill_mask` creates that mask first.

`settings` accepts native brush `size`, `flow`, `opacity`, and `spacing`. `preset`
applies an exact URL returned by `inspect(action="shelf", usage="brush")` through
native resource activation. `channel_values` sets uniform scalar/RGB working
values using names such as `BaseColor` and `SpecularRoughness` from `ChannelType`;
`enabled_channels` toggles their contribution. For example:

```json
{"action":"settings","settings":{"size":24,"flow":100,"opacity":100,"spacing":8},"channel_values":{"BaseColor":[0.20137,0.40371,0.80719],"SpecularRoughness":0.234567},"enabled_channels":{"BaseColor":true,"Normal":false},"lease_id":"<lease>"}
```

The RGB editor commits the floating-point components together; the hexadecimal
color field is not used. Returned channel details distinguish requested values
from the UI's rounded display. Exported pixels establish the stored result.
A procedural channel needs a uniform source before value editing. Controls may
remain partially changed on a native error; inspect before another mutation.

`texture_set_settings` changes actual working resolution and source channel
formats. Set `channel_formats={"BaseColor":"RGB16","Height":"L16F"}` or explicit
32-bit floating-point formats when needed. Unspecified channels stay unchanged;
explicit 8-bit formats remain available. Export precision cannot reconstruct
detail already lost in the source. `prepare` reports the resulting source formats.

`mesh_maps` binds workspace images (PNG, EXR or TIFF, such as Designer `bake`
outputs) as mesh maps: `{"normal":"bakes/normal.exr","ao":"bakes/ao.exr"}` with keys
`normal`, `world_space_normal`, `id`, `ao`, `curvature`, `position`, `thickness`,
`height`, `opacity`, `bent_normals`. Each image is imported from a private copy; a
failure restores the previous maps and names the imported resources it kept. The
response includes the resulting `mesh_maps`.

Pass the returned `context_token` to `brush(action="stroke", points=...,
lease_id=...)`. Each point is `[x,y,pressure]`: x/y are strictly between 0 and 1,
relative to the captured viewport with its origin at the top left; pressure is
0 through 1. A gesture has 2–128 points. Native AppKit mouse events drive the
actual paint tool; fills or imported bitmaps are not substituted for strokes.

With `uv=true`, each point is `[u,v,pressure]` in the texture set's UV tile, with v
up: `[0.25,0.75,1]` lands on texture column 25% from the left and row 25% from the
top of an exported map. `prepare` reads the tile's position from the 2D view capture
and reports it as `viewport.uv` (`[left, top, right, bottom]` in viewport
coordinates). It is `null` when the whole tile is not visible or the texture set has
UDIM tiles or a non-square resolution; a `uv=true` stroke then refuses with the
reason.

A preparation lasts 60 seconds and permits one stroke. Intervening UI input,
MCP edits, target, viewport, selection or focus changes require preparation again.
The bridge sends a mouse release after partial failures, consumes the context
before input and never retries an uncertain mutation. `dispatched=true` reports
input delivery; inspect the resulting channels or compare exported pixels to
confirm the mark. Save and reopen an owned project copy to verify persistence.

The native path was exercised with Painter 12.2 and PySide6/Qt 6.8 on macOS.
It requires an English Base Color selector. Other platforms or UI versions may
need another native adapter; normal Painter API operations remain portable.


The opt-in native regression covers source precision, preset activation, uniform
channel values, toggles, paint, erasing, masks and exported pixels within one PNG16 sample after
saving and reopening an editable SPP. Start licensed macOS Painter with remote
scripting and no project open, then run:

```sh
CAVI_PAINTER_NATIVE_CONTROLS=1 uv run --locked python -m unittest discover -s tests -p test_painter_controls_native.py
```

It claims an edit lease and creates its own temporary project. It refuses an
open project or another active owner.
