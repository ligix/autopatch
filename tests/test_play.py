import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from autopatch import android, build, config, github, play

APP = config.parse_app("math", {"package": "org.example.math", "google_play": "latest"})


class PlayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        directory = self.work / "delivery"
        directory.mkdir()
        self.base = directory / "org.example.math-10.apk"
        self.base.write_bytes(b"base")
        self.split = directory / "org.example.math-10-config.arm64_v8a.apk"
        self.split.write_bytes(b"split")
        self.metadata = {
            self.base: (APP.package, 10, "1.4", ""),
            self.split: (APP.package, 10, "", "config.arm64_v8a"),
        }
        self.enterContext(
            patch.object(android, "describe", side_effect=self.metadata.__getitem__)
        )
        self.signer = self.enterContext(
            patch.object(android, "certificate", return_value="a" * 64)
        )

    def test_version_and_source_config(self):
        for version in ["latest", "recommended", "1.2.3", "10"]:
            app = config.parse_app(
                "math",
                {"package": APP.package, "google_play": version, "arch": "x86_64"},
            )
            self.assertEqual(app.google_play, version)
        for options in [
            {"google_play": "latest", "github": "example/app"},
            {"google_play": "latest", "arch": "arm"},
            {"google_play": "auto"},
            {"google_play": "latest", "asset": "*"},
            {"url": "https://example.org/a.apk", "arch": "x86"},
        ]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                config.parse_app("math", {"package": APP.package, **options})

    def test_reproducible_split_archive(self):
        first = play.stage(self.work, APP.package, "1.4")
        os.utime(self.split, (1234567890, 1234567890))
        second = play.stage(self.work, APP.package, "10")
        self.assertEqual(first, second)
        self.assertEqual(first[0], "source.apks")
        self.assertEqual(first[2:], ("a" * 64, "1.4"))
        self.assertEqual(first[1], github.sha256(self.work / "source.apks"))
        with ZipFile(self.work / "source.apks") as archive:
            self.assertEqual(archive.read("base.apk"), b"base")
            self.assertEqual(archive.read("split_1.apk"), b"split")
        self.assertEqual(self.signer.call_count, 4)

    def test_standalone_apk(self):
        self.split.unlink()
        filename, digest, _, _ = play.stage(self.work, APP.package, "latest")
        self.assertEqual(filename, "source.apk")
        self.assertEqual(digest, github.sha256(self.work / "source.apk"))
        self.assertFalse((self.work / "source.apks").exists())

    @patch.object(github, "download")
    @patch("subprocess.run")
    def test_latest_and_exact_code_requests(self, run, _fetch):
        (self.work / "goopdl").touch()
        play.download(APP, self.work, "latest")
        self.assertNotIn("--version", run.call_args.args[0])
        play.download(APP, self.work, "10")
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("--version") + 1], "10")
        with self.assertRaisesRegex(ValueError, "requested 9"):
            play.download(APP, self.work, "9")

    @patch.object(github, "download")
    @patch("subprocess.run", side_effect=subprocess.CalledProcessError(4, "goopdl"))
    def test_unavailable_version_does_not_fall_back_to_latest(self, run, _fetch):
        (self.work / "goopdl").touch()
        with self.assertRaisesRegex(RuntimeError, r"1\.3.*numeric version code"):
            play.download(APP, self.work, "1.3")
        run.assert_called_once()
        self.assertFalse((self.work / "source.apks").exists())

    def test_reject_missing_base_or_mixed_delivery(self):
        for metadata in [
            ("wrong.app", 10, "", "config.en"),
            (APP.package, 11, "", "config.en"),
            (APP.package, 10, "", ""),
        ]:
            with self.subTest(metadata=metadata), self.assertRaises(ValueError):
                self.metadata[self.split] = metadata
                play.stage(self.work, APP.package, "latest")
        self.metadata[self.split] = (APP.package, 10, "", "config.en")
        with self.assertRaisesRegex(ValueError, "requested"):
            play.stage(self.work, APP.package, "1.5")
        self.signer.side_effect = ["a", "b"]
        with self.assertRaisesRegex(ValueError, "signers"):
            play.stage(self.work, APP.package, "latest")
        self.signer.side_effect = None
        self.base.unlink()
        with self.assertRaisesRegex(ValueError, "base APK"):
            play.stage(self.work, APP.package, "latest")

    @patch.object(build, "recommended_version", return_value="1.4")
    @patch.object(github, "download")
    @patch("subprocess.run")
    def test_recommended_version_and_isolated_client(self, run, fetch, recommended):
        app = config.parse_app(
            "math", {"package": APP.package, "google_play": "recommended"}
        )
        (self.work / "goopdl").touch()
        with patch.dict(os.environ, GH_TOKEN="token", APK_KEYSTORE_PASSWORD="password"):
            filename, source = build.source(app, self.work, github.Asset(""))
        self.assertEqual(filename, "source.apks")
        self.assertEqual(source["version"], "1.4")
        recommended.assert_called_once_with(self.work, APP.package)
        fetch.assert_called_once_with(
            play.GOOPDL, self.work / "goopdl", play.GOOPDL_SHA256
        )
        args = run.call_args.args[0]
        self.assertIn("--splits", args)
        self.assertEqual(args[args.index("--version") + 1], "1.4")
        self.assertEqual(args[args.index("--arch") + 1], "arm64")
        env = run.call_args.kwargs["env"]
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("APK_KEYSTORE_PASSWORD", env)
