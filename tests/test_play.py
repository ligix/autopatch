import contextlib
import io
import os
import subprocess
import tempfile
import traceback
import unittest
from dataclasses import replace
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
        self.enterContext(
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True)
        )
        self.fetch = self.enterContext(
            patch.object(
                github, "download", side_effect=lambda url, path, digest: path.touch()
            )
        )
        self.run = self.enterContext(patch.object(subprocess, "run"))

    def fail_play(self, code, deliver=None):
        def run(args, **kwargs):
            if args[0] == self.work / "goopdl":
                raise subprocess.CalledProcessError(code, args)
            self.assertEqual(args[0], self.work / "apkeep")
            if deliver:
                deliver(args[-1])

        self.run.side_effect = run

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

    def test_latest_and_exact_code_requests(self):
        play.download(APP, self.work, "latest")
        self.assertNotIn("--version", self.run.call_args.args[0])
        self.assertNotIn("--proxy", self.run.call_args.args[0])
        play.download(APP, self.work, "10")
        args = self.run.call_args.args[0]
        self.assertEqual(args[args.index("--version") + 1], "10")
        with self.assertRaisesRegex(ValueError, "requested 9"):
            play.download(APP, self.work, "9")

    def test_partial_credentials_fail_before_downloading(self):
        for key in ("GOOPDL_ACCOUNT_EMAIL", "GOOPDL_AAS_TOKEN"):
            with (
                self.subTest(key=key),
                patch.dict(os.environ, {key: "value"}),
                self.assertRaisesRegex(
                    ValueError, "GOOPDL_ACCOUNT_EMAIL.*GOOPDL_AAS_TOKEN"
                ),
            ):
                play.download(APP, self.work, "latest")
        self.fetch.assert_not_called()
        self.run.assert_not_called()

    def test_proxy_and_credentials_are_private_to_goopdl(self):
        proxy = "https://user:private@proxy.example.org"
        os.environ.update(
            GOOPDL_ACCOUNT_EMAIL=" test@example.org ",
            GOOPDL_AAS_TOKEN="  secret-token\n",
            GOOPDL_PROXY=f" {proxy}\n",
            GH_TOKEN="github",
            APK_KEYSTORE_PASSWORD="password",
            APK_KEYSTORE_BASE64="key",
        )
        self.fail_play(3, lambda out: (out / self.base.name).write_bytes(b"new apk"))
        filename, *_ = play.download(APP, self.work, "latest")
        self.assertEqual((self.work / filename).read_bytes(), b"new apk")
        self.assertFalse(self.split.exists())
        google, pure = self.run.call_args_list
        env = {"PATH": os.environ["PATH"], "HOME": str(self.work), "LANG": "C.UTF-8"}
        self.assertEqual(
            google.kwargs["env"],
            env
            | {
                "GOOPDL_ACCOUNT_EMAIL": "test@example.org",
                "GOOPDL_AAS_TOKEN": "secret-token",
            },
        )
        self.assertEqual(google.args[0][-2:], ["--proxy", proxy])
        self.assertNotIn("secret-token", google.args[0])
        self.assertTrue(google.kwargs["capture_output"])
        self.assertEqual(pure.kwargs["env"], env)
        self.assertEqual(
            pure.args[0],
            [
                self.work / "apkeep",
                "-a",
                APP.package,
                "-d",
                "apk-pure",
                "-o",
                "acknowledge_dangers=true,arch=arm64-v8a",
                self.work / "apkpure",
            ],
        )
        self.fetch.assert_called_with(
            play.APKEEP, self.work / "apkeep", play.APKEEP_SHA256
        )

    def test_config_error_and_bare_code_do_not_fall_back(self):
        os.environ["GOOPDL_PROXY"] = "https://user:private@proxy.example.org"
        for code, request, message in [
            (2, "latest", "configuration"),
            (4, "74211", "requires a version name"),
        ]:
            with self.subTest(code=code):
                self.fail_play(code)
                with self.assertRaisesRegex(
                    RuntimeError, f"exit code {code}.*{message}"
                ) as caught:
                    play.download(APP, self.work, request)
                self.assertNotIn(
                    "private", "".join(traceback.format_exception(caught.exception))
                )
                self.run.assert_called_once()
                self.run.reset_mock()
                self.assertFalse((self.work / "apkeep").exists())

    def test_no_credentials_in_failure_output(self):
        os.environ.update(
            GOOPDL_ACCOUNT_EMAIL="test@example.org",
            GOOPDL_AAS_TOKEN="secret-token",
            GOOPDL_PROXY="https://user:private@proxy.example.org",
        )

        def fail_with_output(args, **kwargs):
            if args[0] == self.work / "goopdl":
                raise subprocess.CalledProcessError(
                    4,
                    args,
                    output="Account: test@example.org token=secret-token",
                    stderr="Delivery failed via https://user:private@proxy.example.org (HTTP 403).",
                )
            return None

        self.run.side_effect = fail_with_output
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
            self.assertRaisesRegex(
                RuntimeError, r"Google Play.*exit code 4.*APKPure.*found 0"
            ) as caught,
        ):
            play.download(APP, self.work, "1.3")
        log = output.getvalue() + "".join(traceback.format_exception(caught.exception))
        self.assertIn("Falling back to APKPure", log)
        self.assertIn("Delivery failed via", log)
        self.assertIn("HTTP 403", log)
        for secret in (
            "private",
            "secret-token",
            "test@example.org",
            "proxy.example.org",
            "user:private",
        ):
            self.assertNotIn(secret, log)
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.run.call_args.args[0][2], APP.package + "@1.3")

    def test_timeout_does_not_expose_proxy(self):
        os.environ["GOOPDL_PROXY"] = "https://user:private@proxy.example.org"

        def timeout(args, **kwargs):
            raise subprocess.TimeoutExpired(args, 900)

        self.run.side_effect = timeout
        with self.assertRaisesRegex(RuntimeError, "timed out") as caught:
            play.download(APP, self.work, "latest")
        self.assertNotIn(
            "private", "".join(traceback.format_exception(caught.exception))
        )

    @patch.object(build, "morphe")
    def test_recommended_code_falls_back_to_named_xapk(self, morphe):
        app = replace(
            APP, google_play="recommended", arch="armv7", signer_sha256="a" * 64
        )
        morphe.return_value.stdout = (
            "1.4 [versionCodes: ARM64_V8A=20, ARMEABI_V7A=21] (77 patches)"
        )
        self.metadata[self.split] = (APP.package, 10, "", "config.armeabi_v7a")

        def deliver(out):
            with ZipFile(out / "app.xapk", "w") as bundle:
                bundle.writestr("manifest.json", "{}")
                bundle.writestr("icon.png", b"icon")
                bundle.mkdir("nested")
                bundle.writestr("nested/" + self.base.name, b"new base")
                bundle.writestr(self.split.name, b"new split")

        self.fail_play(5, deliver)
        filename, upstream = build.source(app, self.work, github.Asset(""))
        self.assertEqual(upstream["version"], "1.4")
        google, pure = self.run.call_args_list
        self.assertEqual(google.args[0][-2:], ["--version", "21"])
        self.assertEqual(pure.args[0][2], APP.package + "@1.4")
        self.assertIn("acknowledge_dangers=true,arch=armeabi-v7a", pure.args[0])
        self.assertEqual(
            set((self.work / "delivery").iterdir()), {self.base, self.split}
        )
        with ZipFile(self.work / filename) as bundle:
            self.assertEqual(bundle.read("base.apk"), b"new base")
            self.assertEqual(bundle.read("split_1.apk"), b"new split")

    def test_fallback_rejects_different_version(self):
        self.fail_play(4, lambda out: (out / self.base.name).write_bytes(b"apk"))
        with self.assertRaisesRegex(
            RuntimeError, r"exit code 4.*APKPure.*requested 1\.3"
        ):
            play.download(APP, self.work, "1.3")
        self.assertEqual(self.run.call_count, 2)

    def test_unavailable_play_version_uses_exact_apkpure_name(self):
        self.fail_play(4, lambda out: (out / self.base.name).write_bytes(b"apk"))
        app = replace(APP, google_play="1.4", arch="x86_64")
        filename, upstream = build.source(app, self.work, github.Asset(""))
        self.assertEqual((filename, upstream["version"]), ("source.apk", "1.4"))
        google, pure = self.run.call_args_list
        self.assertEqual(google.args[0][-2:], ["--version", "1.4"])
        self.assertEqual(pure.args[0][2], APP.package + "@1.4")
        self.assertIn("acknowledge_dangers=true,arch=x86_64", pure.args[0])

    def test_apkeep_process_failure_reports_both_sources(self):
        self.run.side_effect = [
            subprocess.CalledProcessError(3, ["goopdl"]),
            subprocess.CalledProcessError(1, ["apkeep"]),
        ]
        with self.assertRaisesRegex(
            RuntimeError, "Google Play.*exit code 3.*APKPure.*apkeep"
        ):
            play.download(APP, self.work, "latest")

    def test_fallback_rejects_wrong_abi_split(self):
        def deliver(out):
            with ZipFile(out / "app.xapk", "w") as bundle:
                bundle.writestr(self.base.name, b"base")
                bundle.writestr(self.split.name, b"split")

        self.fail_play(3, deliver)
        with self.assertRaisesRegex(
            RuntimeError, "exit code 3.*APKPure.*arm64-v8a.*requested x86"
        ):
            play.download(replace(APP, arch="x86"), self.work, "latest")

    def test_fallback_checks_pinned_signer(self):
        self.fail_play(3, lambda out: (out / self.base.name).write_bytes(b"apk"))
        with self.assertRaisesRegex(ValueError, "Unexpected source signer"):
            build.source(
                replace(APP, signer_sha256="b" * 64), self.work, github.Asset("")
            )

    def test_fallback_rejects_ambiguous_delivery(self):
        def deliver(out):
            (out / "first.apk").touch()
            (out / "second.xapk").touch()

        self.fail_play(3, deliver)
        with self.assertRaisesRegex(RuntimeError, "exit code 3.*APKPure.*found 2"):
            play.download(APP, self.work, "latest")

    def test_reject_unsafe_and_duplicate_xapk_paths(self):
        for name in (
            "../outside.apk",
            "sub/../outside.apk",
            "/outside.apk",
            r"..\outside.apk",
            r"C:\outside.apk",
            "other/base.apk",
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                delivery = Path(tmp)
                archive = self.work / "app.xapk"
                with ZipFile(archive, "w") as bundle:
                    bundle.writestr("nested/base.apk", b"base")
                    bundle.writestr(name, b"invalid")
                with self.assertRaisesRegex(ValueError, "Unsafe|Duplicate"):
                    play.unpack_xapk(archive, delivery)
                self.assertEqual((delivery / "base.apk").read_bytes(), b"base")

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

    @patch.object(build, "morphe")
    def test_recommended_version_and_isolated_client(self, morphe):
        app = replace(APP, google_play="recommended")
        morphe.return_value.stdout = "1.4 (3 patches)"
        with patch.dict(os.environ, GH_TOKEN="token", APK_KEYSTORE_PASSWORD="password"):
            filename, source = build.source(app, self.work, github.Asset(""))
        self.assertEqual(filename, "source.apks")
        self.assertEqual(source["version"], "1.4")
        self.fetch.assert_called_once_with(
            play.GOOPDL, self.work / "goopdl", play.GOOPDL_SHA256
        )
        args = self.run.call_args.args[0]
        self.assertIn("--splits", args)
        self.assertEqual(args[args.index("--version") + 1], "1.4")
        self.assertEqual(args[args.index("--arch") + 1], "arm64")
        env = self.run.call_args.kwargs["env"]
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("APK_KEYSTORE_PASSWORD", env)

    @patch.object(build, "morphe")
    def test_recommended_play_delivery_checks_both_code_and_name(self, morphe):
        app = replace(APP, google_play="recommended", arch="x86_64")
        morphe.return_value.stdout = "1.4 [versionCodes: X86=9, X86_64=10] (3 patches)"
        self.metadata[self.split] = (APP.package, 10, "", "config.x86_64")
        build.source(app, self.work, github.Asset(""))
        self.assertEqual(self.run.call_args.args[0][-2:], ["--version", "10"])
        for code, version in [(9, "1.4"), (10, "1.3")]:
            self.metadata[self.base] = (APP.package, code, version, "")
            self.metadata[self.split] = (APP.package, code, "", "config.x86_64")
            with (
                self.subTest(code=code),
                self.assertRaisesRegex(ValueError, "requested"),
            ):
                build.source(app, self.work, github.Asset(""))
        self.assertFalse((self.work / "apkeep").exists())
