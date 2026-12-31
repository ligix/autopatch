import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from autopatch import android, build, config, github

SOURCE = {"package": "example.app", "url": "https://example.org/app.apk"}
APP = config.parse_app("demo", SOURCE)
MANUAL = replace(APP, patches=("First", "Second"))
GITHUB_APP = replace(APP, github="example/app", url="")
TOOLS = {
    "desktop": github.Asset("https://example.org/cli.jar", "1" * 64, "v1"),
    "patches": github.Asset("https://example.org/patches.mpp", "2" * 64, "v2"),
}
REPORT = {
    "packageName": APP.package,
    "success": True,
    "appliedPatches": ["Second", "First"],
    "failedPatches": [],
}


class ConfigurationTests(unittest.TestCase):
    def test_example_is_opt_in_and_ready_to_copy(self):
        root = Path(__file__).resolve().parents[1]
        example = root / "apps.example.toml"
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / example.name).write_bytes(example.read_bytes())

            def list_apps():
                return subprocess.run(
                    [sys.executable, "-m", "autopatch", "list"],
                    check=False,
                    env={"PYTHONPATH": str(root)},
                    cwd=work,
                    capture_output=True,
                    text=True,
                )

            missing = list_apps()
            self.assertEqual(missing.returncode, 2)
            self.assertIn("Copy apps.example.toml to apps.toml", missing.stderr)
            (work / "apps.toml").write_bytes(example.read_bytes())
            configured = list_apps()
            self.assertEqual(configured.returncode, 0, configured.stderr)
            self.assertEqual(json.loads(configured.stdout), ["calculator", "clock"])

    def test_independent_apps_and_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "apps.toml"
            file.write_text("""
                [morphe]
                patches = "v2.7.0"
                patch_repo = "Org/Bundles"
                [apps.one]
                package = "example.one"
                github = "Org/Repo"
                patches = "default"
                [apps.two]
                package = "example.two"
                url = "https://example.org/{version}.apk"
                patch_repo = "Other/Patches"
                patch_tag = "v1.1"
                patch_asset = "mobile-*.mpp"
                patches = ["Clone app"]
            """)
            cfg = config.load(file)
        self.assertEqual(list(cfg.apps), ["one", "two"])
        self.assertEqual(cfg.apps["one"].patches, ())
        self.assertEqual(cfg.apps["two"].patches, ("Clone app",))
        self.assertEqual(cfg.patches, "v2.7.0")
        self.assertEqual(cfg.desktop, "latest")
        with patch.object(github, "release_asset") as resolve:
            build.tools(cfg, cfg.apps["one"])
            resolve.assert_called_with("Org/Bundles", "v2.7.0", "*.mpp")
            build.tools(cfg, cfg.apps["two"])
            resolve.assert_called_with("Other/Patches", "v1.1", "mobile-*.mpp")
            build.tools(config.Config({APP.id: APP}), APP)
            resolve.assert_called_with("MorpheApp/morphe-patches", "latest", "*.mpp")

    def test_ambiguous_or_invalid_settings_are_rejected(self):
        for extra in [
            {"patches": []},
            {"patches": ["one", "one"]},
            {"patches": [1]},
            {"patches": "Clone app"},
            {"patch_repo": "https://github.com/example/patches"},
            {"patch_repo": "example/.."},
            {"patch_tag": "v1?other"},
            {"patch_asset": "*.jar"},
            {"github": "owner/app"},
            {"asset": "*.apk"},
            {"url": "http://example.org/app.apk"},
            {"signer_sha256": "xyz"},
            {"package": ""},
            {"patchees": "default"},
        ]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                config.parse_app("demo", SOURCE | extra)
        with self.assertRaises(ValueError):
            config.parse_app("../demo", SOURCE)

    def test_select_defaults_or_only_the_named_patches(self):
        self.assertNotIn("--exclusive", build.patch_args(APP))
        self.assertNotIn("-e", build.patch_args(APP))
        args = build.patch_args(MANUAL)
        self.assertIn("--unsigned", args)
        self.assertNotIn("--force", args)
        i = args.index("--exclusive")
        self.assertEqual(
            args[i : i + 5], ["--exclusive", "-e", "First", "-e", "Second"]
        )

    def test_report_must_confirm_success_and_actual_selection(self):
        self.assertEqual(build.check_report(MANUAL, REPORT), ["Second", "First"])
        self.assertEqual(build.check_report(APP, REPORT), ["Second", "First"])
        for changes in [
            {"appliedPatches": []},
            {"appliedPatches": ["First"]},
            {"failedPatches": ["First"]},
            {"success": False},
            {"packageName": "wrong.app"},
            {"stepResults": [{"step": "REBUILDING", "success": False}]},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                build.check_report(MANUAL, REPORT | changes)
        with self.assertRaisesRegex(ValueError, "No patches"):
            build.check_report(APP, REPORT | {"appliedPatches": []})


class DownloadTests(unittest.TestCase):
    @patch.object(subprocess, "run")
    def test_morphe_receives_no_secrets(self, run):
        secrets = {
            "GOOPDL_ACCOUNT_EMAIL": "me@example.org",
            "GOOPDL_AAS_TOKEN": "example-token",
            "GOOPDL_PROXY": "http://user:password@proxy.example.org",
            "APK_KEYSTORE_BASE64": "key",
            "APK_KEYSTORE_PASSWORD": "password",
            "GH_TOKEN": "github-token",
        }
        with patch.dict(os.environ, secrets):
            build.morphe(Path("work"), "list-versions")
        env = run.call_args.kwargs["env"]
        self.assertTrue(secrets.keys().isdisjoint(env))
        self.assertEqual(env["PATH"], os.environ["PATH"])

    @patch.object(build, "morphe")
    @patch.object(github, "download")
    @patch.object(github, "release_asset")
    def test_catalog_uses_the_selected_bundle(self, resolve, download, morphe):
        app = replace(APP, patch_repo="owner/community", patch_asset="phone-*.mpp")
        resolve.side_effect = [TOOLS["desktop"], TOOLS["patches"]]
        build.catalog(config.Config({app.id: app}), app)
        resolve.assert_called_with("owner/community", "latest", "phone-*.mpp")
        work = morphe.call_args.args[0]
        download.assert_called_with(
            TOOLS["patches"].url, work / "patches.mpp", TOOLS["patches"].digest
        )
        self.assertEqual(
            [call.args[1:] for call in morphe.call_args_list],
            [
                (command, "--patches", "patches.mpp", "-f", app.package)
                for command in ("list-versions", "list-patches")
            ],
        )

    @patch.object(github, "release_asset")
    def test_community_bundle_requires_a_published_digest(self, resolve):
        app = replace(APP, patch_repo="owner/community")
        resolve.side_effect = [TOOLS["desktop"], replace(TOOLS["patches"], digest="")]
        with self.assertRaisesRegex(ValueError, "Missing published SHA-256"):
            build.tools(config.Config({app.id: app}), app)

    @patch.object(build, "morphe")
    def test_recommended_code_matches_architecture(self, morphe):
        morphe.return_value.stdout = (
            "Most common compatible versions:\n"
            "\t14.0.0 TV [versionCodes: ARM64_V8A=100, ARMEABI_V7A=101, "
            "X86_64=102, X86=103] (1 patch)\n"
            "\t15.0.0 (2 patches)\n"
        )
        for arch, code in [
            ("arm64", "100"),
            ("armv7", "101"),
            ("x86_64", "102"),
            ("x86", "103"),
        ]:
            with self.subTest(arch=arch):
                self.assertEqual(
                    build.recommended_version(Path("work"), APP.package, arch),
                    ("14.0.0 TV", code),
                )

    @patch.object(build, "morphe")
    def test_recommended_unkeyed_or_missing_code(self, morphe):
        for annotation, code in [
            ("", ""),
            (" [versionCodes: 74211]", "74211"),
            (" [versionCodes: ARM64_V8A=74211]", "74211"),
            (" [versionCodes: X86=74212]", ""),
        ]:
            with self.subTest(annotation=annotation):
                morphe.return_value.stdout = f"13.4.6{annotation} (77 patches)"
                self.assertEqual(
                    build.recommended_version(Path("work"), APP.package, "arm64"),
                    ("13.4.6", code),
                )

    @patch.object(github, "api")
    def test_git_release_requires_one_match(self, api):
        asset = {
            "name": "foss.apk",
            "browser_download_url": "https://example.org/a.apk",
            "digest": "sha256:" + "a" * 64,
        }
        api.return_value = {
            "tag_name": "v7",
            "assets": [asset, asset | {"name": "play.apk"}],
        }
        with self.assertRaises(ValueError):
            github.release_asset("owner/repo", "latest", "*.apk")
        with self.assertRaises(ValueError):
            github.release_asset("owner/repo", "latest", "*.jar")
        result = github.release_asset("owner/repo", "v7", "foss*.apk")
        api.assert_called_with("owner/repo/releases/tags/v7")
        self.assertEqual(result.digest, "a" * 64)
        self.assertEqual(result.url, asset["browser_download_url"])

    @patch.object(subprocess, "run")
    def test_reject_corrupt_download(self, _run):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "app.apk"
            target.write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                github.download(APP.url, target, "0" * 64)

    @patch.object(build, "morphe")
    @patch.object(github, "download", return_value="123")
    @patch.object(android, "certificate", return_value="abc")
    @patch.object(android, "info", return_value=(APP.package, 3, "1.2.3"))
    def test_template_and_source_checks(self, info, certificate, download, morphe):
        morphe.return_value.stdout = (
            "Most common compatible versions:\n"
            "\t1.2.3 [versionCodes: ARM64_V8A=123] (14 patches)\n"
            "\t1.2.1 (13 patches)"
        )
        template = github.Asset("https://example.org/{version}/arm.apk")
        work = Path("work")
        filename, upstream = build.source(APP, work, template)
        self.assertEqual(filename, "source.apk")
        self.assertEqual(upstream["version"], "1.2.3")
        download.assert_called_once_with(
            "https://example.org/1.2.3/arm.apk", work / "source.apk", ""
        )
        with self.assertRaisesRegex(ValueError, "signer"):
            build.source(replace(APP, signer_sha256="wrong"), work, template)
        asset = github.Asset(APP.url, "b" * 64)
        build.source(GITHUB_APP, work, asset)
        download.assert_called_with(asset.url, work / "source.apk", asset.digest)
        info.return_value = ("wrong.app", 1, "1")
        with self.assertRaisesRegex(ValueError, "wrong.app"):
            build.source(APP, work, template)
        morphe.return_value.stdout = "No compatible versions"
        with self.assertRaisesRegex(ValueError, "No stable"):
            build.source(APP, work, template)


class ChangeDetectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "dist"
        self.cfg = config.Config({"demo": GITHUB_APP})
        self.source = {"sha256": "a" * 64, "signer": "cert", "version": "1.0"}
        self.tools = self.enterContext(patch.object(build, "tools", return_value=TOOLS))
        self.enterContext(
            patch.object(
                github, "release_asset", return_value=github.Asset(APP.url, "a" * 64)
            )
        )
        self.fetch = self.enterContext(
            patch.object(build, "source", return_value=("source.apk", self.source))
        )
        self.download = self.enterContext(patch.object(build, "download_tools"))
        self.morphe = self.enterContext(
            patch.object(build, "morphe", side_effect=self.stub_patch)
        )

    @staticmethod
    def stub_patch(work, *args):
        (work / "result.json").write_text(json.dumps(REPORT))
        (work / "unsigned.apk").write_bytes(b"patched")

    def first_release(self, app):
        self.assertTrue(build.build(self.cfg, app, self.dest))
        self.assertEqual((self.dest / "unsigned.apk").read_bytes(), b"patched")
        metadata = json.loads((self.dest / "build.json").read_text())
        self.fetch.reset_mock()
        self.download.reset_mock()
        self.morphe.reset_mock()
        return {
            "fingerprint": metadata["fingerprint"],
            "source_signer": "cert",
            "has_apk": True,
        }

    def test_unchanged_github_release_needs_no_downloads(self):
        previous = self.first_release(GITHUB_APP)
        self.assertFalse(build.build(self.cfg, GITHUB_APP, self.dest, previous))
        self.fetch.assert_not_called()
        self.download.assert_not_called()
        self.morphe.assert_not_called()

    def test_rebuild_on_new_selection_tool_or_force_or_missing_apk(self):
        prev = self.first_release(GITHUB_APP)
        other = replace(GITHUB_APP, patch_repo="other/patches")
        self.assertTrue(build.build(self.cfg, other, self.dest, prev))
        self.tools.assert_called_with(self.cfg, other)
        self.assertTrue(
            build.build(
                self.cfg, replace(GITHUB_APP, patches=MANUAL.patches), self.dest, prev
            )
        )
        self.assertTrue(build.build(self.cfg, GITHUB_APP, self.dest, prev, force=True))
        self.assertTrue(
            build.build(self.cfg, GITHUB_APP, self.dest, prev | {"has_apk": False})
        )
        self.assertTrue(
            build.build(self.cfg, GITHUB_APP, self.dest, prev | {"refresh": True})
        )
        self.tools.return_value = TOOLS | {
            "patches": replace(TOOLS["patches"], digest="c" * 64)
        }
        self.assertTrue(build.build(self.cfg, GITHUB_APP, self.dest, prev))

    def test_direct_url_is_checked_by_content_and_signer(self):
        prev = self.first_release(APP)
        self.assertFalse(build.build(self.cfg, APP, self.dest, prev))
        self.fetch.assert_called_once()
        self.download.assert_not_called()
        self.fetch.return_value = ("source.apk", self.source | {"sha256": "b" * 64})
        self.assertTrue(build.build(self.cfg, APP, self.dest, prev))
        self.fetch.return_value = ("source.apk", self.source | {"signer": "new-cert"})
        with self.assertRaisesRegex(ValueError, "signer changed"):
            build.build(self.cfg, APP, self.dest, prev, force=True)
