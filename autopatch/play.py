"""Fetch a Google Play delivery and stage the verified APKs for Morphe."""

import os
import shutil
import subprocess
from pathlib import Path
from zipfile import ZipFile, ZipInfo

from . import android, github
from .config import App

GOOPDL = "https://github.com/Villoh/goopdl/releases/download/v2.0.5/goopdl-linux-x86_64"
GOOPDL_SHA256 = "1dba194e0e4ebd64291a59bd26491d5ba47bbd29d9b68c4b9be401dd0c6541a7"


def stage(work: Path, package: str, requested: str):
    parts = {}
    identities = set()
    base_version = ""
    for apk in (work / "delivery").glob("*.apk"):
        name, code, version, split = android.describe(apk)
        if name != package or split in parts:
            raise ValueError(f"Unexpected package or duplicate split in {apk.name}")
        identities.add((android.certificate(apk), code))
        parts[split] = apk
        if not split:
            base_version = version
            if requested != "latest":
                actual = str(code) if requested.isdigit() else version
                if requested != actual:
                    raise ValueError(f"Play delivered {actual}, requested {requested}")

    if "" not in parts or len(identities) != 1:
        raise ValueError(
            "Play delivery needs one base APK and matching signers and version codes"
        )
    signer, _ = identities.pop()
    if len(parts) == 1:
        target = work / "source.apk"
        parts[""].rename(target)
    else:
        # Stable names, order and timestamps keep the input hash reproducible.
        target = work / "source.apks"
        with ZipFile(target, "w") as bundle:
            for index, split in enumerate(sorted(parts)):
                entry = ZipInfo(f"split_{index}.apk" if split else "base.apk")
                with parts[split].open("rb") as src, bundle.open(entry, "w") as dest:
                    shutil.copyfileobj(src, dest)
    return target.name, github.sha256(target), signer, base_version


def download(app: App, work: Path, requested: str):
    tool = work / "goopdl"
    github.download(GOOPDL, tool, GOOPDL_SHA256)
    tool.chmod(0o700)
    args = [
        tool,
        "download",
        app.package,
        "--arch",
        app.arch,
        "--splits",
        "--output",
        work / "delivery",
    ]
    if requested != "latest":
        args.extend(["--version", requested])
    # Use the public client in a temporary home with no Actions or user credentials.
    try:
        subprocess.run(
            args,
            cwd=work,
            check=True,
            timeout=900,
            env={"PATH": os.environ["PATH"], "HOME": str(work), "LANG": "C.UTF-8"},
        )
    except subprocess.CalledProcessError as error:
        if error.returncode == 4:
            message = f"Google Play could not deliver {app.package} ({requested}, {app.arch})."
            if requested != "latest" and not requested.isdigit():
                message += " Try the numeric version code for this build."
            raise RuntimeError(message) from None
        if error.returncode == 5:
            raise RuntimeError(
                f"Google Play rate limit for {app.id}. The next scheduled run will retry."
            ) from None
        raise
    return stage(work, app.package, requested)
