"""Create app-specific Obtainium imports and regular GitHub Releases."""

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import quote, urlencode

from . import android, github
from .build import fingerprint
from .config import App


def obtainium(repo, slug, package, tag):
    url = f"https://github.com/{repo}"
    name = f"{slug}.apk"
    settings = {
        "appName": slug,
        "filterReleaseTitlesByRegEx": "^Autopatch · ",
        "apkFilterRegEx": rf"^{slug}\.apk$",
        "fallbackToOlderReleases": True,
        "sortMethodChoice": "date",
        "verifyLatestTag": False,
        # A patch-only release can keep both Android version fields unchanged.
        "installedVersionMatch": "off",
        "versionDetection": False,
    }
    return {
        "id": package,
        "url": url,
        "author": repo.split("/")[0],
        "name": slug,
        "latestVersion": tag,
        "apkUrls": json.dumps([[name, f"{url}/releases/download/{tag}/{name}"]]),
        "additionalSettings": json.dumps(settings),
    }


def import_url(entry):
    data = json.dumps(entry, separators=(",", ":"))
    link = "obtainium://app/" + quote(data, safe="")
    return "https://apps.obtainium.imranr.dev/redirect?" + urlencode({"r": link})


def check_update(previous, current):
    if previous:
        for key in ("package", "signer"):
            if previous[key] != current[key]:
                raise ValueError(
                    f"Output {key} changed. Restore it or choose a new app ID."
                )
        if current["version_code"] < previous["version_code"]:
            raise ValueError("Android would reject this versionCode downgrade")


def prepare(repo: str, app: App, directory: Path, tag: str, previous):
    build = json.loads((directory / "build.json").read_text())
    source, versions = build["source"], build["morphe"]
    if fingerprint(app, source["sha256"], versions) != build["fingerprint"]:
        raise ValueError("Build does not match the app configuration")
    apk = directory / f"{app.id}.apk"
    package, code, version = android.info(apk)
    state = {
        "fingerprint": build["fingerprint"],
        "source_signer": source["signer"],
        "package": package,
        "signer": android.certificate(apk),
        "version_code": code,
    }
    check_update(previous, state)
    entry = obtainium(repo, app.id, package, tag)
    config = directory / f"{app.id}.obtainium.json"
    config.write_text(json.dumps({"apps": [entry]}, indent=2) + "\n")
    downloads = f"https://github.com/{repo}/releases/download/{tag}"
    patches = "\n".join(f"- {name}" for name in build["applied"])
    dependency = ""
    if "MicroG support" in build["applied"]:
        dependency = "Install [Morphe MicroG](https://morphe.software/microg) before opening this app.\n\n"
    notes = (
        f"## {app.id} {version}\n\n"
        f"[Add to Obtainium]({import_url(entry)}) · "
        f"[Obtainium JSON]({downloads}/{config.name}) · "
        f"[Download APK]({downloads}/{apk.name})\n\n"
        f"{dependency}"
        "<details>\n<summary>Build details and applied patches</summary>\n\n"
        f"- Android package `{package}`\n"
        f"- Version code `{code}`\n"
        f"- Morphe Desktop `{versions['desktop']['tag']}`\n"
        f"- Patches [{app.patch_repo}](https://github.com/{app.patch_repo}) "
        f"`{versions['patches']['tag']}`\n"
        f"- Signing certificate SHA-256 `{state['signer']}`\n\n"
        f"### Applied patches\n\n{patches}\n\n</details>\n\n"
        f"<!-- autopatch {app.id} {json.dumps(state)} -->\n"
    )
    return notes, apk, config, package


def publish(repo: str, apps: dict[str, App], dist: Path):
    tag = f"autopatch-{os.environ['GITHUB_RUN_ID']}.{os.environ['GITHUB_RUN_ATTEMPT']}"
    sections, files, packages = {}, [], set()
    failed = []
    for slug, app in apps.items():
        directory = dist / slug
        if not (directory / "build.json").exists():
            continue
        try:
            previous = github.previous(repo, slug)
            # A retry of a failed matrix job also sees successful siblings' artifacts.
            if (
                previous
                and previous["has_apk"]
                and previous["tag"].split(".")[0] == tag.split(".")[0]
            ):
                print(f"{slug} was already released by this workflow run")
                continue
            section, apk, config, package = prepare(repo, app, directory, tag, previous)
            if package in packages:
                raise ValueError(f"Duplicate output package {package}")
        except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
            print(f"Failed to prepare {slug}: {error}")
            failed.append(slug)
            continue
        packages.add(package)
        sections[slug] = section
        files.extend([apk, config])

    if sections:
        notes = dist / "notes.md"
        notes.write_text("\n".join(sections.values()))
        title = "Autopatch · " + ", ".join(sections)
        subprocess.run(
            [
                "gh",
                "release",
                "create",
                tag,
                "--repo",
                repo,
                "--target",
                os.environ["GITHUB_SHA"],
                "--title",
                title,
                "--notes-file",
                notes,
                "--latest",
                *files,
            ],
            check=True,
        )
    if failed:
        raise ValueError(f"Could not release: {', '.join(failed)}")
    if not sections:
        print("No changed APKs to release")
