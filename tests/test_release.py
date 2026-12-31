import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from autopatch import android, build, config, github, release

REPO = "example/autopatch"
APP = config.App("clock", "org.example.clock", ("Clone app",), github="example/clock")
STATE = {"package": "org.example.clock.morphe", "signer": "cert", "version_code": 12}


def published(tag, body="", **options):
    return {
        "tag_name": tag,
        "body": body,
        "assets": [{"name": "clock.apk"}, {"name": "clock.obtainium.json"}],
        "draft": False,
        "prerelease": False,
        **options,
    }


class ReleaseTests(unittest.TestCase):
    def test_patch_only_and_upstream_updates(self):
        release.check_update(None, STATE)
        release.check_update(STATE, STATE)
        release.check_update(STATE, STATE | {"version_code": 13})
        for changed in [
            {"package": "org.wrong.app"},
            {"signer": "new"},
            {"version_code": 11},
        ]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                release.check_update(STATE, STATE | changed)

    @patch.object(subprocess, "check_output")
    def test_parse_signers_and_reject_multiple_identities(self, output):
        for label in ("V2 Signer:", "V3.0 Signer:", "Signer #1"):
            output.return_value = label + " certificate SHA-256 digest: " + "a" * 64
            output.return_value += (
                "\nSource Stamp Signer: certificate SHA-256 digest: " + "b" * 64
            )
            self.assertEqual(android.certificate("test.apk"), "a" * 64)
        output.return_value += "\nSigner #2 certificate SHA-256 digest: " + "b" * 64
        with self.assertRaises(ValueError):
            android.certificate("test.apk")

    @patch.object(subprocess, "check_output")
    def test_verified_key_rotation_uses_current_signer(self, output):
        output.return_value = (
            "Number of signers: 1\n"
            "V3.1 Signer: (minSdkVersion=33, maxSdkVersion=2147483647) "
            f"certificate SHA-256 digest: {'a' * 64}\n"
            "V3.0 Signer: (minSdkVersion=24, maxSdkVersion=32) "
            f"certificate SHA-256 digest: {'b' * 64}\n"
            f"Source Stamp Signer: certificate SHA-256 digest: {'c' * 64}\n"
        )
        self.assertEqual(android.certificate("test.apk"), "a" * 64)
        self.assertIn("--verbose", output.call_args.args[0])
        output.return_value = output.return_value.replace("signers: 1", "signers: 2")
        with self.assertRaises(ValueError):
            android.certificate("test.apk")

    @patch.object(github, "api")
    def test_find_previous_across_pages_ignoring_other_apps_and_drafts(self, api):
        newest = [
            published("autopatch-85.1", assets=[{"name": "clock-pro.apk"}])
        ] * 98 + [
            published("autopatch-83.1", prerelease=True),
            published("autopatch-82.1", draft=True),
        ]
        notes = f"notes\r\n<!-- autopatch clock {json.dumps(STATE)} -->\r\n"
        api.side_effect = [newest, [published("autopatch-81.1", notes)]]
        self.assertEqual(
            github.previous(REPO, "clock"),
            STATE | {"has_apk": True, "refresh": True, "tag": "autopatch-81.1"},
        )
        self.assertEqual(api.call_count, 2)

    @patch.object(github, "api")
    def test_missing_metadata_fails_closed(self, api):
        api.return_value = [published("autopatch-81.1")]
        with self.assertRaisesRegex(ValueError, "metadata"):
            github.previous(REPO, "clock")

    def test_obtainium_filters_and_tag_tracking(self):
        a = release.obtainium(REPO, "clock", "com.example.clock", "autopatch-301.1")
        b = release.obtainium(REPO, "clock-pro", "com.example.pro", "autopatch-302.1")
        self.assertEqual(a["url"], b["url"])
        self.assertNotEqual(a["id"], b["id"])
        settings = json.loads(a["additionalSettings"])
        self.assertRegex(
            "Autopatch · clock, clock-pro", settings["filterReleaseTitlesByRegEx"]
        )
        self.assertNotRegex("Other release", settings["filterReleaseTitlesByRegEx"])
        self.assertRegex("clock.apk", settings["apkFilterRegEx"])
        self.assertNotRegex("clock-pro.apk", settings["apkFilterRegEx"])
        self.assertTrue(settings["fallbackToOlderReleases"])
        self.assertFalse(settings["verifyLatestTag"])
        self.assertEqual(settings["installedVersionMatch"], "off")
        self.assertFalse(settings["versionDetection"])
        self.assertEqual(settings["sortMethodChoice"], "date")

    @patch.dict(
        os.environ, GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2", GITHUB_SHA="deadbeef"
    )
    @patch.object(android, "certificate", return_value=STATE["signer"])
    @patch.object(android, "info", return_value=(STATE["package"], 12, "1.2"))
    @patch.object(github, "api", return_value=[])
    @patch.object(subprocess, "run")
    def test_publish_attaches_apk_import_and_round_trippable_notes(
        self, run, api, info, certificate
    ):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / APP.id
            out.mkdir()
            apk = out / "clock.apk"
            apk.write_bytes(b"apk")
            versions = {"desktop": {"tag": "v2.9.0"}, "patches": {"tag": "v2.8.0"}}
            metadata = {
                "source": {"sha256": "abc", "signer": "upstream"},
                "applied": ["Clone app"],
                "morphe": versions,
                "fingerprint": build.fingerprint(APP, "abc", versions),
            }
            (out / "build.json").write_text(json.dumps(metadata))
            release.publish(REPO, {APP.id: APP}, out.parent)
            cmd = run.call_args.args[0]
            tag = "autopatch-123.2"
            self.assertEqual(cmd[:4], ["gh", "release", "create", tag])
            self.assertNotIn("--prerelease", cmd)
            self.assertNotIn("--draft", cmd)
            self.assertEqual(cmd[cmd.index("--target") + 1], "deadbeef")
            self.assertEqual(cmd[-2:], [apk, out / "clock.obtainium.json"])
            notes = cmd[cmd.index("--notes-file") + 1].read_text()
            downloads = f"https://github.com/{REPO}/releases/download/{tag}"
            self.assertIn(f"[Download APK]({downloads}/clock.apk)", notes)
            self.assertIn(f"[Obtainium JSON]({downloads}/clock.obtainium.json)", notes)
            self.assertIn("### Applied patches\n\n- Clone app", notes)
            (entry,) = json.loads(cmd[-1].read_text())["apps"]
            self.assertEqual(entry["id"], STATE["package"])
            self.assertEqual(entry["latestVersion"], tag)
            self.assertEqual(
                json.loads(entry["apkUrls"]),
                [
                    [
                        "clock.apk",
                        f"https://github.com/{REPO}/releases/download/{tag}/clock.apk",
                    ]
                ],
            )
            redirect = re.search(r"\[Add to Obtainium\]\(([^)]+)\)", notes)[1]
            link = parse_qs(urlsplit(redirect).query)["r"][0]
            self.assertTrue(link.startswith("obtainium://app/"))
            self.assertEqual(
                json.loads(unquote(link.removeprefix("obtainium://app/"))), entry
            )
            api.return_value = [published(tag, notes)]
            previous = github.previous(REPO, APP.id)
            self.assertEqual(previous["fingerprint"], metadata["fingerprint"])
            self.assertEqual(previous["source_signer"], "upstream")
            release.check_update(previous, STATE)
            os.environ["GITHUB_RUN_ATTEMPT"] = "3"
            release.publish(REPO, {APP.id: APP}, out.parent)
            run.assert_called_once()
            with self.assertRaisesRegex(ValueError, "configuration"):
                release.prepare(
                    REPO, config.App("clock", APP.package, ()), out, tag, previous
                )

    @patch.dict(
        os.environ, GITHUB_RUN_ID="400", GITHUB_RUN_ATTEMPT="1", GITHUB_SHA="feed"
    )
    @patch.object(android, "certificate", return_value="cert")
    @patch.object(github, "api", return_value=[])
    @patch.object(subprocess, "run")
    def test_mixed_releases_and_independent_tracking(self, run, api, certificate):
        apps = {
            "clock": APP,
            "clock-pro": config.App(
                "clock-pro",
                "org.example.pro",
                ("Clone app",),
                github="example/pro",
                patch_repo="community/patches",
            ),
        }

        def inspect(apk):
            return apps[apk.stem].package + ".morphe", 12, "1.2"

        self.enterContext(patch.object(android, "info", side_effect=inspect))
        versions = {"desktop": {"tag": "v2"}, "patches": {"tag": "v3"}}
        for number, selected in enumerate(
            [["clock"], ["clock-pro"], ["clock", "clock-pro"], ["clock-pro"], []],
            start=1,
        ):
            with tempfile.TemporaryDirectory() as temp:
                dist = Path(temp)
                for slug in selected:
                    directory = dist / slug
                    directory.mkdir()
                    (directory / f"{slug}.apk").write_bytes(b"signed")
                    metadata = {
                        "fingerprint": build.fingerprint(
                            apps[slug], str(number), versions
                        ),
                        "source": {"sha256": str(number), "signer": "source"},
                        "morphe": versions,
                        "applied": ["Clone app"],
                    }
                    (directory / "build.json").write_text(json.dumps(metadata))
                os.environ["GITHUB_RUN_ID"] = str(number)
                run.reset_mock()
                release.publish(REPO, apps, dist)
                if not selected:
                    run.assert_not_called()
                    continue
                run.assert_called_once()
                command = run.call_args.args[0]
                assets = [
                    {"name": file.name}
                    for file in command[command.index("--latest") + 1 :]
                ]
                self.assertEqual(
                    [a["name"] for a in assets if a["name"].endswith(".apk")],
                    [slug + ".apk" for slug in selected],
                )
                notes = (dist / "notes.md").read_text()
                for slug in selected:
                    repo = apps[slug].patch_repo
                    self.assertIn(f"[{repo}](https://github.com/{repo}) `v3`", notes)
                api.return_value.insert(0, published(command[3], notes, assets=assets))
        for slug, last in [("clock", 3), ("clock-pro", 4)]:
            previous = github.previous(REPO, slug)
            self.assertEqual(
                previous["fingerprint"],
                build.fingerprint(apps[slug], str(last), versions),
            )
            self.assertTrue(previous["has_apk"])
            settings = json.loads(
                release.obtainium(REPO, slug, previous["package"], "old")[
                    "additionalSettings"
                ]
            )
            found = next(
                item
                for item in api.return_value
                if any(
                    re.search(settings["apkFilterRegEx"], asset["name"])
                    for asset in item["assets"]
                )
            )
            self.assertEqual(found["tag_name"], f"autopatch-{last}.1")
