import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from home import isolate_home

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))

from cavi_mcp_core import proc
from designer_fake_cli import install as install_designer
from env import SAMPLER, patched_environment
from launcher import write_launcher
from sampler_fake_cli import ENV, install

from cavi_substance_mcp import receipts
from cavi_substance_mcp.sampler import launch, runner, server

TIMEOUT = 30


class SamplerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        self.workspace = root / "ws"
        (self.workspace / "maps").mkdir(parents=True)
        (self.workspace / "assets").mkdir()
        (self.workspace / "maps/basecolor.png").write_bytes(b"fake-png")
        (self.workspace / "maps/normal.png").write_bytes(b"fake-png")
        (self.workspace / "assets/custom.sbsar").write_bytes(b"fake-sbsar")
        (self.workspace / "outside").mkdir()
        (self.workspace / "outside/escape.ssa").write_text("{}")
        app = install(root)
        self.env = patched_environment(SAMPLER, {
            ENV: str(app), "CAVI_SUBSTANCE_WORKSPACE": str(self.workspace)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def call(self, operation, **arguments):
        return asyncio.run(launch.invoke(operation, arguments, TIMEOUT))

    def create_project(self):
        return self.call("create_project", directory="projects", name="Rock")

    def test_capture_writes_a_viewport_png(self):
        self.create_project()
        result = self.call("capture", project="projects/Rock.ssa", directory="view",
                           asset="Rock")
        self.assertEqual(result["path"], "view/viewport.png")
        self.assertTrue((self.workspace / "view/viewport.png").is_file())

    def test_status(self):
        status = launch.status()
        self.assertTrue(status["available"])
        self.assertEqual(status["version"], "0.0.0-fake")
        self.assertFalse(status["running"])
        self.assertEqual(status["workspace"], str(self.workspace.resolve()))

    def test_create_inspect_and_save_as(self):
        created = self.create_project()
        self.assertEqual(created["project"], "projects/Rock.ssa")
        self.assertTrue((self.workspace / "projects/Rock.ssa").is_file())
        inspected = self.call("inspect_project", project="projects/Rock.ssa")
        self.assertEqual(inspected["project"], "projects/Rock.ssa")
        self.assertEqual([item["name"] for item in inspected["assets"]], ["Rock"])
        created_receipt = json.loads(
            (self.workspace / created["manifest"]).read_text()
        )
        self.assertEqual((created_receipt["app"], created_receipt["operation"]),
                         ("sampler", "create_project"))
        # The host reads the installed version; the script inside Sampler only records it.
        self.assertEqual(created_receipt["version"], "0.0.0-fake")
        self.assertEqual(created_receipt["outputs"][0]["path"], "projects/Rock.ssa")
        copied = self.call("save_as", project="projects/Rock.ssa", directory="copy",
                           name="RockCopy")
        self.assertEqual(copied["project"], "copy/RockCopy.ssa")
        self.assertTrue((self.workspace / "copy/RockCopy.ssa").is_file())
        copied_receipt = json.loads(
            (self.workspace / copied["manifest"]).read_text()
        )
        self.assertEqual((copied_receipt["app"], copied_receipt["operation"]),
                         ("sampler", "save_as"))
        self.assertEqual(copied_receipt["inputs"][0]["path"], "projects/Rock.ssa")

    def test_asset_create_delete_and_catalog(self):
        self.create_project()
        made = self.call("create_asset", project="projects/Rock.ssa", name="Brick")
        self.assertEqual(made["asset"]["name"], "Brick")
        self.assertTrue(made["saved"])
        self.assertEqual(
            [item["name"] for item in
             self.call("inspect_project", project="projects/Rock.ssa")["assets"]],
            ["Rock", "Brick"],
        )
        removed = self.call("delete_asset", project="projects/Rock.ssa", asset="Brick")
        self.assertEqual(removed["deleted"], "Brick")
        catalog = self.call("catalog")
        self.assertIn("Tiling", catalog["filters"])
        self.assertIn("Blender Cycles/Eevee", catalog["export_presets"])

    def test_probe_and_catalog(self):
        probe = self.call("probe")
        self.assertTrue(probe["b2m_available"])
        self.assertIn("openpbr", probe["material_models"])
        self.assertIn("base_material", probe["predefined_presets"])
        for name in ("unreal", "unity", "blender"):
            self.assertTrue(probe["targets"][name]["available"])
        catalog = self.call("catalog")
        self.assertIn("image_to_material_B2M", catalog["import_options"])
        self.assertTrue(catalog["export_targets"]["unreal"]["available"])

    def test_create_asset_refuses_duplicate_names(self):
        self.create_project()
        self.call("create_asset", project="projects/Rock.ssa", name="Brick")
        project = self.workspace / "projects/Rock.ssa"
        before = project.read_bytes()
        for name in ("Brick", "Rock"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "already exists"):
                self.call("create_asset", project="projects/Rock.ssa", name=name)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.call("create_asset", project="projects/Rock.ssa", name="Brick", empty=True)
        self.assertEqual(project.read_bytes(), before)
        self.assertEqual(
            [item["name"] for item in
             self.call("inspect_project", project="projects/Rock.ssa")["assets"]],
            ["Rock", "Brick"],
        )

    def test_nonzero_exit_fails_even_when_a_response_was_written(self):
        self.create_project()
        with patch.dict(os.environ, {"FAKE_SAMPLER_EXIT": "3"}):
            with self.assertRaisesRegex(RuntimeError, "Sampler exited 3"):
                self.call("inspect_project", project="projects/Rock.ssa")
            before = (self.workspace / "projects/Rock.ssa").read_bytes()
            with self.assertRaisesRegex(RuntimeError, "Sampler exited 3"):
                self.call("insert_filter", project="projects/Rock.ssa", asset="Rock",
                          filter="Tiling", position=0)
        self.assertEqual((self.workspace / "projects/Rock.ssa").read_bytes(), before)
        self.assertEqual(self.call("inspect_project", project="projects/Rock.ssa")["project"],
                         "projects/Rock.ssa")

    def test_target_export_requires_every_map(self):
        self.create_project()
        arguments = {"project": "projects/Rock.ssa", "asset": "Rock", "target": "unreal",
                     "format": "png", "dry_run": False}
        with (
            patch.dict(os.environ, {"FAKE_SAMPLER_EXPORT": "missing"}),
            self.assertRaisesRegex(RuntimeError, "missing.*occlusionroughnessmetallic"),
        ):
            self.call("export", directory="partial", wait_seconds=1, **arguments)
        self.assertFalse((self.workspace / "partial").exists())
        exported = self.call("export", directory="whole", **arguments)
        self.assertEqual(
            sorted(Path(item).name for item in exported["files"]),
            ["Rock_basecolor.png", "Rock_normal.png", "Rock_occlusionroughnessmetallic.png"],
        )
        generic = self.call("export", directory="raw", project="projects/Rock.ssa",
                            asset="Rock", target="generic", format="png", dry_run=False)
        self.assertTrue(generic["files"])

    def test_own_preset_still_requires_target_maps(self):
        self.create_project()
        base = {"project": "projects/Rock.ssa", "asset": "Rock", "target": "unreal",
                "format": "png", "dry_run": False}
        with patch.dict(os.environ, {"FAKE_SAMPLER_EXPORT": "missing"}):
            with self.assertRaisesRegex(RuntimeError, "missing.*occlusionroughnessmetallic"):
                self.call("export", directory="own-preset", wait_seconds=1,
                          preset="Unreal Engine 5", **base)
            self.assertFalse((self.workspace / "own-preset").exists())
            with self.assertRaisesRegex(RuntimeError, "missing.*occlusionroughnessmetallic"):
                self.call("export", directory="padded-preset", wait_seconds=1,
                          preset="  Unreal Engine 5  ", **base)
            self.assertFalse((self.workspace / "padded-preset").exists())
            exported = self.call(
                "export", directory="other-preset", wait_seconds=1,
                preset="Blender Cycles/Eevee", **base,
            )
        self.assertEqual(
            sorted(Path(item).name for item in exported["files"]),
            ["Rock_basecolor.png", "Rock_normal.png", "Rock_roughness.png"],
        )

    def test_reported_export_failure_does_not_wait_for_files(self):
        self.create_project()
        with (
            patch.dict(os.environ, {"FAKE_SAMPLER_EXPORT": "controller-failed"}),
            self.assertRaisesRegex(RuntimeError, "Sampler export failed"),
        ):
            self.call("export", project="projects/Rock.ssa", asset="Rock", directory="failed",
                      format="sbsar", wait_seconds=1, dry_run=False)
        self.assertFalse((self.workspace / "failed").exists())

    def test_export_waits_for_files_to_stop_growing(self):
        self.create_project()
        with patch.dict(os.environ, {"FAKE_SAMPLER_EXPORT": "growing"}):
            exported = self.call("export", project="projects/Rock.ssa", asset="Rock",
                                 directory="grown", format="sbsar", dry_run=False)
        sbsar = self.workspace / "grown/Rock.sbsar"
        self.assertEqual(sbsar.read_text(), "fake" + "-late" * 5)
        manifest = receipts.load(self.workspace / exported["manifest"])
        self.assertEqual(receipts.verify(manifest, self.workspace)["outputs"][0]["size"], 29)

    def test_create_empty_asset(self):
        self.create_project()
        made = self.call("create_asset", project="projects/Rock.ssa", name="Empty", empty=True)
        self.assertEqual(made["asset"]["name"], "Empty")
        self.assertEqual(made["asset"]["layer_count"], 0)
        with self.assertRaisesRegex(ValueError, "empty assets"):
            self.call("create_asset", project="projects/Rock.ssa", name="Bad",
                      empty=True, preset="base_material")

    def test_import_resource(self):
        self.create_project()
        imported = self.call(
            "import_resource", project="projects/Rock.ssa", path="assets/custom.sbsar"
        )
        self.assertEqual(imported["resources"][0]["name"], "custom")
        with self.assertRaisesRegex(ValueError, "inside the workspace"):
            self.call("import_resource", project="missing.ssa", path="assets/custom.sbsar")

    def test_import_resource_receipt(self):
        self.create_project()
        manifest = receipts.build(
            "designer", "cook", self.workspace,
            outputs=[self.workspace / "assets/custom.sbsar"],
        )
        receipts.write(self.workspace / "assets", manifest)
        imported = self.call(
            "import_resource", project="projects/Rock.ssa",
            path="assets/custom.sbsar", source_manifest="assets/manifest.json",
        )
        self.assertTrue(imported["verified"])
        self.assertEqual(imported["source"]["path"], "assets/custom.sbsar")
        self.assertEqual(imported["source_manifest"], "assets/manifest.json")
        with self.assertRaisesRegex(ValueError, "expected_sha256"):
            self.call("import_resource", project="projects/Rock.ssa",
                      path="assets/custom.sbsar", expected_sha256="0" * 64)

    def test_a_resource_replaced_during_import_is_refused(self):
        self.create_project()
        resource = self.workspace / "assets/custom.sbsar"
        expected = receipts.sha256_file(resource)
        (self.workspace / "assets/custom.sbsar.swap").write_bytes(b"swapped")
        with self.assertRaisesRegex(ValueError, "changed while"):
            self.call("import_resource", project="projects/Rock.ssa",
                      path="assets/custom.sbsar", expected_sha256=expected)

    def test_export_wait_seconds(self):
        self.create_project()
        with self.assertRaisesRegex(ValueError, "wait_seconds"):
            self.call("export", project="projects/Rock.ssa", asset="Rock", directory="x",
                      dry_run=False, wait_seconds=0)
        exported = self.call("export", project="projects/Rock.ssa", asset="Rock",
                             directory="waited", format="sbsar", dry_run=False,
                             wait_seconds=1)
        self.assertEqual(exported["files"], ["waited/Rock.sbsar"])
        receipt = json.loads((self.workspace / exported["manifest"]).read_text())
        self.assertEqual((receipt["app"], receipt["operation"]), ("sampler", "export"))
        self.assertEqual(receipt["outputs"][0]["path"], "waited/Rock.sbsar")

    def test_metadata_channels_and_blend(self):
        self.create_project()
        metadata = self.call("set_metadata", project="projects/Rock.ssa", asset="Rock",
                             author="Cavi", category="rock", description="test",
                             tags=["game"], physical_size=[1.0, 2.0, 3.0],
                             custom_metadata={"engine": "unreal"})
        self.assertEqual(metadata["metadata"]["author"], "Cavi")
        self.assertEqual(metadata["metadata"]["tags"], ["game"])
        self.assertEqual(metadata["metadata"]["physical_size"], [1.0, 2.0, 3.0])
        activated = self.call("activate_channels", project="projects/Rock.ssa", asset="Rock",
                              channels=["normal", "height"])
        self.assertTrue(activated["activated"])
        self.assertEqual(activated["channels"], ["normal", "height"])
        deactivated = self.call("deactivate_channels", project="projects/Rock.ssa",
                                asset="Rock", channels=["height"])
        self.assertFalse(deactivated["activated"])
        self.call("insert_filter", project="projects/Rock.ssa", asset="Rock",
                  filter="Tiling", position=0)
        channels = self.call("set_channels", project="projects/Rock.ssa", asset="Rock",
                             layer="Tiling", applies_to=["baseColor"])
        self.assertEqual(channels["applies_to"], ["baseColor"])
        labeled = self.call("set_parameters", project="projects/Rock.ssa", asset="Rock",
                            layer="Tiling", parameters={"Detect Edges": "Off"})
        self.assertEqual(labeled["parameters"]["detect_edges"], 0)
        asset = self.call("inspect_asset", project="projects/Rock.ssa", asset="Rock")
        layer = next(item for item in asset["layers"] if item["name"] == "Tiling")
        with self.assertRaisesRegex(ValueError, "not found"):
            self.call("set_channels", project="projects/Rock.ssa", asset="Rock",
                      layer="Tiling", applies_to=["Missing"])
        edge = next(item for item in layer["parameters"]
                    if item["identifier"] == "detect_edges")
        self.assertEqual(edge["enum_values"], [["Off", 0], ["On", 1]])
        self.assertIn("baseColor", layer["applied_channels"])
        self.call("insert_material", project="projects/Rock.ssa", asset="Rock",
                  material="Brick", position=0)
        blended = self.call("set_blend_parameters", project="projects/Rock.ssa",
                            asset="Rock", layer="Brick", parameters={"Opacity": 0.5})
        self.assertEqual(blended["parameters"]["opacity"], 0.5)

    def test_grouped_exports_and_metadata(self):
        self.create_project()
        self.call("insert_filter", project="projects/Rock.ssa", asset="Rock",
                  filter="Tiling", position=0)
        self.call("expose", project="projects/Rock.ssa", asset="Rock", layer="Tiling",
                  exposures=[{"parameter": "tiling", "label": "Repeat",
                              "group": "Material/Proof"}])
        metadata = self.call("set_metadata", project="projects/Rock.ssa", asset="Rock",
                             custom_metadata={"user": "value"})["metadata"]
        self.assertEqual(metadata["custom_metadata"], {"user": "value"})
        with self.assertRaisesRegex(ValueError, "reserved"):
            self.call("set_metadata", project="projects/Rock.ssa", asset="Rock",
                      custom_metadata={"cavi_exposure_groups": "{}"})
        self.call("export", project="projects/Rock.ssa", asset="Rock",
                  directory="raw-group", format="sbs", dry_run=False)
        import xml.etree.ElementTree as ET
        xml = ET.parse(self.workspace / "raw-group/Rock.sbs")
        item = xml.find("./content/graph/paraminputs/paraminput")
        self.assertEqual(item.find("identifier").get("v"), "tiling_1")
        self.assertEqual(item.find("group").get("v"), "Material/Proof")
        with patch.object(launch.designer_runner, "installation") as missing:
            missing.return_value.binary.return_value = None
            with self.assertRaisesRegex(RuntimeError, "requires Designer sbscooker"):
                self.call("export", project="projects/Rock.ssa", asset="Rock",
                          directory="missing-cooker", format="sbsar", dry_run=False)
        self.assertFalse((self.workspace / "missing-cooker").exists())
        silent = write_launcher(Path(self.folder.name) / "silent", "sbscooker", "pass\n")
        with patch.object(launch.designer_runner, "installation") as broken:
            broken.return_value.binary.return_value = silent
            with self.assertRaisesRegex(RuntimeError, "expected SBSAR"):
                self.call("export", project="projects/Rock.ssa", asset="Rock",
                          directory="empty-cooker", format="sbsar", dry_run=False)
        self.assertFalse((self.workspace / "empty-cooker").exists())
        with patch.dict(os.environ, {"CAVI_DESIGNER_BIN_DIR": str(install_designer(
                Path(self.folder.name)))}):
            self.call("export", project="projects/Rock.ssa", asset="Rock",
                      directory="cooked-group", format="sbsar", dry_run=False)
        self.assertTrue((self.workspace / "cooked-group/Rock.sbsar").is_file())
        self.assertFalse(list((self.workspace / "cooked-group").rglob("*.sbs")))

    def test_expose_publishes_parameters(self):
        self.create_project()
        self.call("insert_filter", project="projects/Rock.ssa", asset="Rock",
                  filter="Tiling", position=0)
        self.call("import_images", project="projects/Rock.ssa", asset="Rock",
                  images=["maps/basecolor.png"], position=0, import_option="use_as_bitmap")
        log = self.workspace / "expose.log"
        os.environ["FAKE_SAMPLER_EXPOSE_LOG"] = str(log)
        project = self.workspace / "projects/Rock.ssa"
        result = asyncio.run(server.sampler_layer(
            action="expose", project="projects/Rock.ssa", asset="Rock", layer="Tiling",
            exposures=[
                {"parameter": "Tiling", "label": "Repeat", "group": "Material"},
                {"parameter": "opacity", "label": "Amount"},
            ],
        ))
        self.assertEqual(result["project"], "projects/Rock.ssa")
        self.assertEqual(result["asset"], "Rock")
        self.assertTrue(result["saved"])
        self.assertEqual(result["layer"]["name"], "Tiling")
        self.assertEqual(result["exposures"], [
            {"parameter": "tiling", "label": "Repeat", "group": "Material"},
            {"parameter": "opacity", "label": "Amount", "group": ""},
        ])
        saved = json.loads(project.read_text())
        layer = next(item for item in saved["assets"][0]["layers"] if item["name"] == "Tiling")
        groups = saved["assets"][0]["custom_metadata"]["cavi_exposure_groups"]
        self.assertEqual(json.loads(groups), {"tiling_1": "Material"})
        calls = [
            {"parameter": "tiling", "exposed_label": "Repeat", "exposed_group": "Material"},
            {"parameter": "opacity", "exposed_label": "Amount", "exposed_group": ""},
        ]
        self.assertEqual(layer["published"], calls)
        self.assertEqual([json.loads(line) for line in log.read_text().splitlines()], calls)
        before = project.read_bytes()
        log.unlink()
        with self.assertRaisesRegex(ValueError, "not found"):
            asyncio.run(server.sampler_layer(
                action="expose", project="projects/Rock.ssa", asset="Rock", layer="Tiling",
                exposures=[{"parameter": "Missing", "label": "Nope"}],
            ))
        self.assertFalse(log.exists())
        self.assertEqual(project.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "image parameter and is not supported"):
            asyncio.run(server.sampler_layer(
                action="expose", project="projects/Rock.ssa", asset="Rock", layer="Image Import",
                exposures=[{"parameter": "Input Image", "label": "Photo"}],
            ))
        self.assertFalse(log.exists())
        self.assertEqual(project.read_bytes(), before)

    def test_layer_mutations_and_export(self):
        self.create_project()
        imported = self.call(
            "import_images", project="projects/Rock.ssa", asset="Rock",
            images=["maps/basecolor.png"], position=0, import_option="use_as_bitmap",
        )
        self.assertEqual(imported["layer"]["name"], "Image Import")
        textures = self.call(
            "import_textures", project="projects/Rock.ssa", asset="Rock",
            images={"basecolor": "maps/basecolor.png", "normal": "maps/normal.png"},
            position=0, insert_above=True,
        )
        self.assertEqual(textures["layer"]["output_usages"], ["basecolor", "normal"])
        filtered = self.call(
            "insert_filter", project="projects/Rock.ssa", asset="Rock",
            filter="Equalize", position=1,
        )
        self.assertEqual(filtered["layer"]["name"], "Equalize")
        material = self.call(
            "insert_material", project="projects/Rock.ssa", asset="Rock",
            material="Brick", position=0, blend_mode="blend_normal",
        )
        self.assertEqual(material["layer"]["name"], "Brick")
        layers = self.call("inspect_asset", project="projects/Rock.ssa", asset="Rock")
        self.assertEqual(len(layers["layers"]), 4)
        self.assertEqual(
            {item["type"] for item in layers["layers"]},
            {"layer_image_import", "layer_material", "layer_filter"},
        )

    def test_resource_names_may_contain_slashes(self):
        self.create_project()
        filtered = self.call(
            "insert_filter", project="projects/Rock.ssa", asset="Rock",
            filter="Brightness/Contrast", position=0,
        )
        self.assertEqual(filtered["layer"]["name"], "Brightness/Contrast")
        preview = self.call(
            "export", project="projects/Rock.ssa", asset="Rock", directory="preview",
            preset="Blender Cycles/Eevee", dry_run=True,
        )
        self.assertEqual(preview["preset"], "Blender Cycles/Eevee")
        self.assertFalse((self.workspace / "preview").exists())

    def test_export_dry_run_and_files(self):
        self.create_project()
        self.call("insert_filter", project="projects/Rock.ssa", asset="Rock",
                  filter="Equalize", position=0)
        preview = self.call(
            "export", project="projects/Rock.ssa", asset="Rock", directory="out",
            format="sbsar", dry_run=True,
        )
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["files"], [])
        self.assertFalse((self.workspace / "out").exists())
        exported = self.call(
            "export", project="projects/Rock.ssa", asset="Rock", directory="out",
            format="sbsar", dry_run=False,
        )
        self.assertEqual(exported["files"], ["out/Rock.sbsar"])
        self.assertTrue((self.workspace / "out/Rock.sbsar").is_file())
        self.assertIn("manifest", exported)
        self.assertFalse((self.workspace / "out/manifest.json").is_symlink())

    def test_export_failure_removes_directory(self):
        self.create_project()
        self.call("create_asset", project="projects/Rock.ssa", name="fail")
        with self.assertRaisesRegex(RuntimeError, "fake export failure"):
            self.call("export", project="projects/Rock.ssa", asset="fail", directory="bad",
                      format="png", dry_run=False)
        self.assertFalse((self.workspace / "bad").exists())

    def test_paths_and_existing_outputs_are_refused(self):
        self.create_project()
        for path in ("../outside.ssa", "/etc/passwd", "missing.ssa"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.call("inspect_project", project=path)
        (self.workspace / "existing").mkdir()
        with self.assertRaises(FileExistsError):
            self.call("export", project="projects/Rock.ssa", asset="Rock",
                      directory="existing", dry_run=False)
        with self.assertRaises(ValueError):
            self.call("import_images", project="projects/Rock.ssa", asset="Rock",
                      images=["../outside.png"], position=0)

    def test_invalid_action_arguments(self):
        self.create_project()
        with self.assertRaisesRegex(ValueError, "Unknown operation"):
            self.call("unknown")
        with self.assertRaisesRegex(ValueError, "not found"):
            self.call("insert_filter", project="projects/Rock.ssa", asset="Rock",
                      filter="Missing", position=0)


class VersionProbeBudgetTests(unittest.TestCase):
    def test_a_program_that_never_answers_version_cannot_outlast_the_budget(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        program = write_launcher(root, "sampler", "import time\ntime.sleep(60)\n")
        environment = {"CAVI_SAMPLER_BIN": str(program), "CAVI_SUBSTANCE_WORKSPACE": str(root)}
        with patch.dict(os.environ, environment):
            started = time.monotonic()
            with self.assertRaisesRegex(TimeoutError, "exceeded"):
                asyncio.run(launch.invoke("catalog", {}, 1.0))
            self.assertLess(time.monotonic() - started, 4)


class SamplerRunnerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def program(self, body):
        return write_launcher(self.root, "sampler", f"import signal, sys, time\n{body}")

    def run_script(self, program, timeout):
        with patch.dict(os.environ, {"CAVI_SAMPLER_BIN": str(program)}):
            return asyncio.run(runner.run_script(self.root / "run.py", timeout, self.root))

    def test_timeout_kills_child(self):
        program = self.program("time.sleep(30)\n")
        with self.assertRaisesRegex(TimeoutError, "Sampler exceeded .* killed"):
            self.run_script(program, 0.5)

    @unittest.skipIf(os.name == "nt", "a Windows process cannot catch a termination request")
    def test_timeout_asks_politely_before_killing(self):
        marker = self.root / "terminated"
        program = self.program(
            "def stop(*_):\n"
            f"    open({str(marker)!r}, 'w').write('term')\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, stop)\n"
            "time.sleep(30)\n"
        )
        with self.assertRaisesRegex(TimeoutError, "exceeded"):
            self.run_script(program, 1.5)
        self.assertTrue(marker.is_file())

    @unittest.skipIf(os.name == "nt", "a Windows process cannot ignore a termination request")
    def test_process_ignoring_sigterm_is_killed_after_the_grace_period(self):
        program = self.program(
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "time.sleep(30)\n"
        )
        started = time.monotonic()
        with (
            patch.object(proc, "TERM_GRACE", 0.5),
            self.assertRaisesRegex(TimeoutError, "killed"),
        ):
            self.run_script(program, 1.5)
        self.assertLess(time.monotonic() - started, 10)

    def test_app_bundle_layout(self):
        # A macOS bundle, built by hand and never run: only discovery is under test.
        app = self.root / "Fake Sampler.app"
        macos = app / "Contents/MacOS"
        macos.mkdir(parents=True)
        (app / "Contents/Info.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<plist version="1.0"><dict>'
            '<key>CFBundleExecutable</key><string>Adobe Substance 3D Sampler</string>'
            '<key>CFBundleShortVersionString</key><string>6.0.4</string>'
            '</dict></plist>'
        )
        (macos / "Adobe Substance 3D Sampler").write_text("not run")
        with (
            patch.dict(os.environ, {"CAVI_SAMPLER_APP": str(app)}),
            patch.object(runner.apps.sys, "platform", "darwin"),
        ):
            found = runner.installation()
            self.assertEqual(found.executable, macos / "Adobe Substance 3D Sampler")
            self.assertEqual(found.source, "CAVI_SAMPLER_APP")
            self.assertEqual(found.version, "6.0.4")

    def test_running_asks_discovery_about_the_installed_executable(self):
        installed = runner.Installation(Path("/fake/Adobe Substance 3D Sampler"), "test")
        with (
            patch.object(runner, "installation", return_value=installed),
            patch.object(runner.apps, "running", return_value=True) as ask,
        ):
            self.assertTrue(runner.running())
        ask.assert_called_once_with(installed.executable)

    def test_script_folder_override_has_the_cavi_prefix(self):
        with patch.dict(os.environ, {"CAVI_SAMPLER_SCRIPT_PATH": "/x/scripts",
                                     "SAMPLER_SCRIPT_PATH": "/adobe/other"}):
            self.assertEqual(runner.scripts_dir(), Path("/x/scripts"))
        with patched_environment(
                add={"SAMPLER_SCRIPT_PATH": "/adobe/other"}, drop=("CAVI_SAMPLER_SCRIPT_PATH",)):
            self.assertNotEqual(runner.scripts_dir(), Path("/adobe/other"))
            self.assertEqual(runner.scripts_dir().name, "scripts")

    def test_the_launched_sampler_gets_adobes_own_script_variable(self):
        # SAMPLER_SCRIPT_PATH is Adobe's variable (Sampler 4.0 and later reads it at
        # startup), so the launch keeps setting it even though our override is CAVI_ prefixed.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            program = write_launcher(
                root, "sampler",
                "import os\nprint('script_path=' + os.environ.get('SAMPLER_SCRIPT_PATH', ''))\n")
            with patch.dict(os.environ, {"CAVI_SAMPLER_BIN": str(program),
                                         "SAMPLER_SCRIPT_PATH": "/user/set/this"}):
                result = asyncio.run(runner.run_script(root / "run.py", 30, root))
            self.assertEqual(result.stdout.strip(), f"script_path={root}")

    def test_installation_override(self):
        executable = write_launcher(self.root, "sampler", "pass\n")
        with patch.dict(os.environ, {"CAVI_SAMPLER_BIN": str(executable)}):
            found = runner.installation()
            self.assertEqual(found.executable, executable)
            self.assertEqual(found.source, "CAVI_SAMPLER_BIN")


class SamplerWorkspaceRootTests(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self)
        self.default = self.home / "Documents/SubstanceMCP"
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        patcher = patch.dict(os.environ, {ENV: str(install(Path(scratch.name)))})
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, operation, **arguments):
        return asyncio.run(launch.invoke(operation, arguments, TIMEOUT))

    def test_status_does_not_create_the_default_workspace(self):
        status = launch.status()
        self.assertEqual(status["workspace"], str(self.default))
        self.assertFalse(status["workspace_exists"])
        self.assertFalse(self.default.exists())

    def test_a_launch_creates_the_default_workspace(self):
        self.assertTrue(self.call("catalog"))
        self.assertTrue(self.default.is_dir())

    def test_a_missing_explicit_workspace_is_refused_and_not_created(self):
        missing = self.home / "not-there"
        with patch.dict(os.environ, {"CAVI_SUBSTANCE_WORKSPACE": str(missing)}), \
                self.assertRaisesRegex(ValueError, "CAVI_SUBSTANCE_WORKSPACE.*does not exist"):
            self.call("catalog")
        self.assertFalse(missing.exists())


class SharedMutatingSetTests(unittest.TestCase):
    def test_launch_and_jobs_share_the_edits_that_save(self):
        from cavi_substance_mcp.sampler import names, operations

        self.assertIs(launch.MUTATING, names.MUTATING)
        self.assertIs(operations.MUTATING, names.MUTATING)
        self.assertIn("delete_asset", names.MUTATING)
        self.assertIn("MUTATING", operations.execute_job.__code__.co_names)


class SamplerServerTests(unittest.TestCase):
    def test_tools_listed(self):
        from cavi_substance_mcp.sampler.server import mcp

        tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
        self.assertEqual(
            set(tools),
            {"sampler_status", "sampler_inspect", "sampler_project", "sampler_asset",
             "sampler_layer", "sampler_export", "sampler_build", "sampler_pack",
             "sampler_capture"},
        )
        self.assertTrue(tools["sampler_status"].annotations.read_only_hint)
        self.assertTrue(tools["sampler_inspect"].annotations.read_only_hint)
        self.assertFalse(tools["sampler_asset"].annotations.read_only_hint)


if __name__ == "__main__":
    unittest.main()
