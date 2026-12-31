"""Fetch APKs from Google Play or APKPure and verify them before patching."""

import os
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile, ZipInfo

from . import android, github
from .config import App

GOOPDL = "https://github.com/Villoh/goopdl/releases/download/v2.0.5/goopdl-linux-x86_64"
GOOPDL_SHA256 = "1dba194e0e4ebd64291a59bd26491d5ba47bbd29d9b68c4b9be401dd0c6541a7"
APKEEP = "https://github.com/EFForg/apkeep/releases/download/1.1.0/apkeep-x86_64-unknown-linux-gnu"
APKEEP_SHA256 = "badd7ad9fa7d2f32abe01eaf33b7ff086361a95bbc000a33bf44b630d4bf2140"
ABIS = {"arm64": "arm64-v8a", "armv7": "armeabi-v7a", "x86": "x86", "x86_64": "x86_64"}


def stage(
    work: Path, package: str, requested: str, version_name: str = "", *, abi: str = ""
):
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

    if "" not in parts or len(identities) != 1:
        raise ValueError(
            "Delivery needs one base APK and matching signers and version codes"
        )
    signer, code = identities.pop()
    if requested.isdigit():
        if str(code) != requested:
            raise ValueError(f"Downloaded code {code}, requested {requested}")
    elif requested != "latest":
        version_name = requested
    if version_name and base_version != version_name:
        raise ValueError(f"Downloaded {base_version}, requested {version_name}")

    # APKPure can return a different ABI split despite apkeep's arch option.
    split_abis = {a for a in ABIS.values() if "config." + a.replace("-", "_") in parts}
    if abi and split_abis and abi not in split_abis:
        raise ValueError(f"Downloaded splits for {sorted(split_abis)}, requested {abi}")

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


def client_env(work: Path):
    return {"PATH": os.environ["PATH"], "HOME": str(work), "LANG": "C.UTF-8"}


def redact(text: str | bytes | None, *secrets: str, proxy: str = "") -> str:
    if not text:
        return ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    values = [s for s in secrets if s]
    if proxy:
        parsed = urlsplit(proxy)
        userinfo = (
            f"{parsed.username}:{parsed.password}"
            if parsed.username and parsed.password
            else ""
        )
        values.extend(
            v
            for part in (
                proxy,
                parsed.netloc,
                userinfo,
                parsed.hostname or "",
                parsed.password or "",
            )
            for v in (part, unquote(part))
            if v
        )
    for value in sorted(set(values), key=len, reverse=True):
        text = text.replace(value, "[REDACTED]")
    return text


def unpack_xapk(archive: Path, delivery: Path):
    with ZipFile(archive) as bundle:
        for entry in bundle.infolist():
            if entry.is_dir() or not entry.filename.endswith(".apk"):
                continue
            # Check both slash styles, including drive letters and UNC paths.
            path = PureWindowsPath(entry.filename)
            if path.anchor or ".." in path.parts:
                raise ValueError(f"Unsafe XAPK path: {entry.filename!r}")
            target = delivery / path.name
            if target.exists():
                raise ValueError(f"Duplicate APK in XAPK: {path.name!r}")
            with bundle.open(entry) as src, target.open("xb") as dest:
                shutil.copyfileobj(src, dest)


def apkpure(app: App, work: Path, version_name: str):
    tool = work / "apkeep"
    github.download(APKEEP, tool, APKEEP_SHA256)
    tool.chmod(0o700)
    outdir = work / "apkpure"
    outdir.mkdir()
    abi = ABIS[app.arch]
    spec = app.package if version_name == "latest" else f"{app.package}@{version_name}"
    subprocess.run(
        [
            tool,
            "-a",
            spec,
            "-d",
            "apk-pure",
            "-o",
            f"acknowledge_dangers=true,arch={abi}",
            outdir,
        ],
        cwd=work,
        check=True,
        timeout=900,
        env=client_env(work),
    )
    # apkeep can exit successfully even when the requested version is missing.
    files = [
        p for p in outdir.iterdir() if p.suffix in {".apk", ".xapk"} and p.is_file()
    ]
    if len(files) != 1:
        raise RuntimeError(f"Expected one APK or XAPK for {spec}, found {len(files)}")

    delivery = work / "delivery"
    if delivery.exists():
        shutil.rmtree(delivery)
    delivery.mkdir()
    apk = files[0]
    if apk.suffix == ".xapk":
        unpack_xapk(apk, delivery)
    else:
        apk.rename(delivery / apk.name)
    return stage(work, app.package, version_name, abi=abi)


def download(app: App, work: Path, requested: str, version_name: str = ""):
    email = os.getenv("GOOPDL_ACCOUNT_EMAIL", "").strip()
    token = os.getenv("GOOPDL_AAS_TOKEN", "").strip()
    proxy = os.getenv("GOOPDL_PROXY", "").strip()
    if bool(email) != bool(token):
        raise ValueError("Set GOOPDL_ACCOUNT_EMAIL and GOOPDL_AAS_TOKEN together")
    env = client_env(work)
    if email:
        env.update(GOOPDL_ACCOUNT_EMAIL=email, GOOPDL_AAS_TOKEN=token)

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
    if proxy:
        args.extend(["--proxy", proxy])
    try:
        subprocess.run(
            args,
            cwd=work,
            check=True,
            timeout=900,
            env=env,
            # Client diagnostics may echo account or proxy credentials.
            capture_output=bool(email or proxy),
            text=True,
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Google Play timed out for {app.package}") from None
    except subprocess.CalledProcessError as error:
        exit_code = error.returncode
        for stream in (error.stdout, error.stderr):
            cleaned = redact(stream, email, token, proxy=proxy).strip()
            if cleaned:
                print(cleaned, file=sys.stderr, flush=True)
    else:
        return stage(work, app.package, requested, version_name, abi=ABIS[app.arch])

    failure = (
        f"Google Play failed for {app.package} ({requested}, {app.arch}) "
        f"with exit code {exit_code}"
    )
    if exit_code == 2:
        raise RuntimeError(f"{failure}. Check the goopdl configuration.")
    version_name = version_name or requested
    if version_name.isdigit():
        raise RuntimeError(f"{failure}. APKPure requires a version name.")

    print(f"{failure}. Falling back to APKPure.", flush=True)
    try:
        return apkpure(app, work, version_name)
    except (
        OSError,
        ValueError,
        RuntimeError,
        BadZipFile,
        subprocess.SubprocessError,
    ) as error:
        raise RuntimeError(f"{failure}. APKPure failed: {error}") from None
