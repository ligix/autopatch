"""Fetch the selected upstream APK and run Morphe without a signing key."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

from . import android, github, play
from .config import App, Config


def morphe(work: Path, *args, **kwargs):
    env = os.environ.copy()
    for secret in (
        "GH_TOKEN",
        "APK_KEYSTORE_PASSWORD",
        "APK_KEYSTORE_BASE64",
        "GOOPDL_ACCOUNT_EMAIL",
        "GOOPDL_AAS_TOKEN",
        "GOOPDL_PROXY",
    ):
        env.pop(secret, None)
    return subprocess.run(
        ["java", "-jar", "morphe.jar", *args],
        cwd=work,
        check=True,
        text=True,
        env=env,
        **kwargs,
    )


def tools(config: Config, app: App):
    desktop = github.release_asset(
        "MorpheApp/morphe-desktop", config.desktop, "morphe-desktop-*-all.jar"
    )
    patches = github.release_asset(
        app.patch_repo, app.patch_tag or config.patches, app.patch_asset
    )
    for asset in (desktop, patches):
        if not asset.digest:
            raise ValueError(f"Missing published SHA-256 digest for {asset.url}")
    return {"desktop": desktop, "patches": patches}


def download_tools(assets, work: Path):
    for kind, filename in (("desktop", "morphe.jar"), ("patches", "patches.mpp")):
        tool = assets[kind]
        github.download(tool.url, work / filename, tool.digest)


def catalog(config: Config, app: App):
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        download_tools(tools(config, app), work)
        for command in ("list-versions", "list-patches"):
            morphe(work, command, "--patches", "patches.mpp", "-f", app.package)


def recommended_version(work: Path, package: str, arch: str) -> tuple[str, str]:
    result = morphe(
        work,
        "list-versions",
        "--patches",
        "patches.mpp",
        "-f",
        package,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    match = re.search(
        r"^[ \t]*([a-zA-Z0-9][\w.+ -]*?)(?: \[versionCodes: ([^\]\n]+)\])? "
        r"\(\d+ patch(?:es)?\)",
        result.stdout,
        re.MULTILINE,
    )
    if not match:
        raise ValueError(
            f"No stable app version listed by Morphe for {package}. "
            "Specify a Google Play version or a direct APK URL."
        )
    codes = (match[2] or "").strip()
    if codes.isdigit():
        return match[1], codes
    abi = play.ABIS[arch].upper().replace("-", "_")
    by_arch = dict(re.findall(r"(\w+)\s*=\s*(\d+)", codes))
    return match[1], by_arch.get(abi, "")


def needs_recommended(app: App, url: str) -> bool:
    return "{version}" in url or app.google_play == "recommended"


def source(app: App, work: Path, asset: github.Asset):
    url = asset.url
    requested = app.google_play
    version_name = ""
    if needs_recommended(app, url):
        version_name, code = recommended_version(work, app.package, app.arch)
        print(f"Using Morphe's suggested version {version_name} for {app.package}")
        requested = code or version_name
        url = url.replace("{version}", quote(version_name, safe=""))
    if app.google_play:
        filename, checksum, signer, version = play.download(
            app, work, requested, version_name
        )
    else:
        filename = "source.apk"
        apk = work / filename
        checksum = github.download(url, apk, asset.digest)
        signer = android.certificate(apk)
        package, _, version = android.info(apk)
        if package != app.package:
            raise ValueError(f"Expected {app.package}, downloaded {package}")
    if app.signer_sha256 and app.signer_sha256 != signer:
        raise ValueError(f"Unexpected source signer for {app.id}")
    return filename, {"sha256": checksum, "signer": signer, "version": version}


def patch_args(app: App, filename="source.apk"):
    args = ["patch", "--unsigned", "-p", "patches.mpp"]
    if app.patches:
        args.append("--exclusive")
        for name in app.patches:
            args.extend(["-e", name])
    return [*args, "-r", "result.json", "-o", "unsigned.apk", filename]


def check_report(app: App, report):
    if (
        not report["success"]
        or report["failedPatches"]
        or report["packageName"] != app.package
        or any(not step["success"] for step in report.get("stepResults", []))
    ):
        raise ValueError(f"Morphe failed to patch {app.package}: {report}")
    applied = report["appliedPatches"]
    if not applied:
        raise ValueError(
            f"No patches applied to {app.package}. Check version and patch selection."
        )
    if app.patches and set(applied) != set(app.patches):
        raise ValueError(f"Requested {list(app.patches)}, Morphe applied {applied}")
    return applied


def fingerprint(app, source_sha256, versions):
    inputs = json.dumps([asdict(app), source_sha256, versions], sort_keys=True)
    return hashlib.sha256(inputs.encode()).hexdigest()


def build(config: Config, app: App, output: Path, previous=None, force=False) -> bool:
    assets = tools(config, app)
    versions = {k: {"tag": v.tag, "sha256": v.digest} for k, v in assets.items()}
    apk = (
        github.release_asset(app.github, "latest", app.asset)
        if app.github
        else github.Asset(app.url)
    )

    def unchanged(checksum):
        if force or not previous or not previous["has_apk"] or not checksum:
            return False
        if previous.get("refresh"):
            print(f"Refreshing {app.id} to keep it in Obtainium's release history")
            return False
        if previous["fingerprint"] != fingerprint(app, checksum, versions):
            return False
        print(f"{app.id} is already up to date")
        return True

    # GitHub supplies the upstream hash; Play and direct URLs are checked after download.
    if unchanged(apk.digest):
        return False
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        needs_version = needs_recommended(app, apk.url)
        if needs_version:
            download_tools(assets, work)
        filename, upstream = source(app, work, apk)
        if (
            previous
            and previous["source_signer"] != upstream["signer"]
            and not app.signer_sha256
        ):
            raise ValueError(
                "Source signer changed. Verify the new signer and pin signer_sha256."
            )
        if unchanged(upstream["sha256"]):
            return False
        if not needs_version:
            download_tools(assets, work)

        morphe(work, *patch_args(app, filename))
        report = json.loads((work / "result.json").read_text())
        applied = check_report(app, report)
        metadata = {
            "fingerprint": fingerprint(app, upstream["sha256"], versions),
            "source": upstream,
            "morphe": versions,
            "applied": applied,
        }
        output.mkdir(parents=True, exist_ok=True)
        shutil.move(work / "unsigned.apk", output / "unsigned.apk")
        (output / "build.json").write_text(json.dumps(metadata, indent=2))
        return True
