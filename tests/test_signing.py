import base64
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import setup_signing
from autopatch import android


class SigningTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "requires openssl")
    def test_setup_prints_only_secrets_and_writes_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, setup_signing.__file__],
                cwd=tmp,
                env=dict(os.environ, HOME=tmp, TMPDIR=tmp),
                capture_output=True,
                check=True,
                text=True,
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 2)
        values = dict(line.split("=", 1) for line in lines)
        password = values["APK_KEYSTORE_PASSWORD"]
        self.assertRegex(password, r"^[0-9a-f]{64}$")
        keystore = base64.b64decode(values["APK_KEYSTORE_BASE64"], validate=True)
        subprocess.run(
            ["openssl", "pkcs12", "-noout", "-passin", "stdin"],
            input=(password + "\n").encode() + keystore,
            capture_output=True,
            check=True,
        )

    def test_missing_openssl_prints_no_secrets(self):
        with (
            patch.object(subprocess, "run", side_effect=FileNotFoundError),
            redirect_stdout(io.StringIO()) as output,
            self.assertRaisesRegex(SystemExit, "OpenSSL"),
        ):
            setup_signing.setup()
        self.assertEqual(output.getvalue(), "")

    @patch.dict(os.environ, clear=True)
    def test_secrets_are_only_needed_for_changed_apps(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp)
            android.sign(dist, ["demo"])
            (dist / "demo").mkdir()
            (dist / "demo/build.json").touch()
            with self.assertRaisesRegex(ValueError, "APK_KEYSTORE_BASE64"):
                android.sign(dist, ["demo"])
