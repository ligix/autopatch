"""Operations on standalone Android APKs using Android SDK build-tools."""

import base64
import os
import re
import subprocess
import tempfile
from pathlib import Path


def describe(apk):
    output = subprocess.check_output(
        ["aapt2", "dump", "badging", apk], text=True, errors="replace"
    )
    match = re.search(
        r"^package: name='([\w.]+)' versionCode='(\d+)' versionName='([^']*)'", output
    )
    if not match:
        raise ValueError(f"Could not read package and version from {apk}")
    split = re.search(r" split='([^']+)'", output.splitlines()[0])
    return match[1], int(match[2]), match[3], split[1] if split else ""


def info(apk):
    package, code, version, split = describe(apk)
    if split:
        raise ValueError(f"Expected a base APK, got split {split}")
    return package, code, version


def certificate(apk):
    output = subprocess.check_output(
        ["apksigner", "verify", "--verbose", "--print-certs", apk], text=True
    )
    # A verified signing lineage can have different keys for different Android
    # versions. Pin the current key (highest maximum SDK), excluding source stamps.
    matches = re.findall(
        r"^(?:V[\d.]+ )?Signer(?: #\d+)?:? "
        r"(?:\(minSdkVersion=\d+, maxSdkVersion=(\d+)\) )?"
        r"certificate SHA-256 digest: ([\da-f]{64})$",
        output,
        re.MULTILINE,
    )
    count = re.search(r"^Number of signers: (\d+)$", output, re.MULTILINE)
    if not matches or (count and count[1] != "1"):
        raise ValueError(f"Expected a single signing certificate on {apk}")
    newest = max(int(sdk or 0) for sdk, _ in matches)
    digests = {digest for sdk, digest in matches if int(sdk or 0) == newest}
    if len(digests) != 1:
        raise ValueError(f"Ambiguous signing certificates on {apk}")
    return digests.pop()


def sign(dist: Path, slugs):
    changed = [slug for slug in slugs if (dist / slug / "build.json").exists()]
    if not changed:
        print("No changed APKs to sign")
        return
    encoded = os.environ.pop("APK_KEYSTORE_BASE64", "")
    if not encoded or not os.getenv("APK_KEYSTORE_PASSWORD"):
        raise ValueError(
            "Set the APK_KEYSTORE_BASE64 and APK_KEYSTORE_PASSWORD repository secrets. "
            "See the signing instructions in the README."
        )
    with tempfile.TemporaryDirectory() as temp:
        key = Path(temp) / "signing.p12"
        key.write_bytes(base64.b64decode("".join(encoded.split()), validate=True))
        for slug in changed:
            directory = dist / slug
            apk = directory / f"{slug}.apk"
            aligned = Path(temp) / f"{slug}-aligned.apk"
            subprocess.run(
                ["zipalign", "-P", "16", "4", directory / "unsigned.apk", aligned],
                check=True,
            )
            subprocess.run(
                [
                    "apksigner",
                    "sign",
                    "--ks",
                    key,
                    "--ks-pass",
                    "env:APK_KEYSTORE_PASSWORD",
                    "--key-pass",
                    "env:APK_KEYSTORE_PASSWORD",
                    "--out",
                    apk,
                    aligned,
                ],
                check=True,
            )
            print(f"Signed {apk} with certificate {certificate(apk)}")
