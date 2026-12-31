"""GitHub release discovery and downloads. Only API requests get a token."""

import fnmatch
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request, urlopen


def api(endpoint):
    request = Request(
        f"https://api.github.com/repos/{endpoint}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "autopatch",
        },
    )
    if token := os.getenv("GH_TOKEN"):
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=60) as response:
        return json.load(response)


@dataclass(frozen=True)
class Asset:
    url: str
    digest: str = ""
    tag: str = ""


def release_asset(repo, tag, pattern) -> Asset:
    ref = "latest" if tag == "latest" else f"tags/{tag}"
    release = api(f"{repo}/releases/{ref}")
    matches = [a for a in release["assets"] if fnmatch.fnmatchcase(a["name"], pattern)]
    if len(matches) != 1:
        names = [a["name"] for a in release["assets"]]
        raise ValueError(
            f"Expected one {pattern!r} in {repo} {tag}, found {len(matches)} among {names}"
        )
    asset = matches[0]
    digest = (asset.get("digest") or "").removeprefix("sha256:")
    return Asset(asset["browser_download_url"], digest, release["tag_name"])


def sha256(path: Path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(url, destination, expected=""):
    subprocess.run(
        [
            "curl",
            "--proto",
            "=https",
            "--globoff",
            "--fail",
            "--silent",
            "--show-error",
            "--location",
            "--retry",
            "3",
            "--max-time",
            "900",
            "--output",
            destination,
            "--",
            url,
        ],
        check=True,
    )
    digest = sha256(destination)
    if expected and digest != expected:
        raise ValueError(f"SHA-256 mismatch for {destination.name}")
    return digest


def releases(repo):
    page = 1
    while True:
        batch = api(f"{repo}/releases?per_page=100&page={page}")
        yield from batch
        if len(batch) < 100:
            return
        page += 1


def previous(repo, slug):
    """A newer release may contain only other apps. Follow this app's own history."""
    for position, release in enumerate(releases(repo), start=1):
        if release["draft"] or release["prerelease"]:
            continue
        if not re.fullmatch(r"autopatch-\d+\.\d+", release["tag_name"]):
            continue
        names = {a["name"] for a in release["assets"]}
        match = re.search(
            rf"^<!-- autopatch {slug} (.+) -->\r?$", release["body"] or "", re.MULTILINE
        )
        if match:
            state = json.loads(match[1])
            state["has_apk"] = {f"{slug}.apk", f"{slug}.obtainium.json"} <= names
            state["tag"] = release["tag_name"]
            # Obtainium requests one page of at most 100 GitHub releases.
            if position >= 100:
                state["refresh"] = True
            return state
        if f"{slug}.apk" in names or f"{slug}.obtainium.json" in names:
            raise ValueError(f"Missing {slug} update metadata in {release['tag_name']}")
    return None
