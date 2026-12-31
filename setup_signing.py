"""Generate a new APK signing key and print both GitHub Actions secrets to stdout."""

import base64
import secrets
import subprocess


def generate_keystore(password: str) -> bytes:
    line = (password + "\n").encode("ascii")
    pem = subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:3072",
            "-sha256",
            "-days",
            "10000",
            "-subj",
            "/CN=Autopatch",
            "-keyout",
            "-",
            "-out",
            "-",
            "-passout",
            "stdin",
        ],
        input=line,
        capture_output=True,
        check=True,
    ).stdout
    # OpenSSL reads the two passwords first, then the key and certificate.
    return subprocess.run(
        [
            "openssl",
            "pkcs12",
            "-export",
            "-name",
            "autopatch",
            "-passin",
            "stdin",
            "-passout",
            "stdin",
        ],
        input=line * 2 + pem,
        capture_output=True,
        check=True,
    ).stdout


def setup():
    password = secrets.token_hex(32)
    try:
        keystore = generate_keystore(password)
    except FileNotFoundError:
        raise SystemExit("Install OpenSSL and make sure openssl is on PATH.") from None
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.stderr.decode(errors="replace").strip()) from None

    print(f"APK_KEYSTORE_BASE64={base64.b64encode(keystore).decode('ascii')}")
    print(f"APK_KEYSTORE_PASSWORD={password}")


if __name__ == "__main__":
    setup()
