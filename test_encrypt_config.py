import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from encrypt_config import decrypt_config, main


class EncryptConfigTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.script = Path(directory.name) / "encrypt_config.py"
        self.path = self.script.with_name("configStartup.json")
        self.settings = dict(account_id="a" * 32, access_key_id="example", secret_access_key="dummy")
        self.original = json.dumps(self.settings).encode("utf-8")
        self.path.write_bytes(self.original)

    def encrypt(self, keys):
        with patch("encrypt_config.__file__", str(self.script)), \
                patch("encrypt_config.getpass.getpass", side_effect=keys):
            main()

    def test_round_trip_and_repeated_encryption(self):
        key = "test-\N{LATIN SMALL LETTER E WITH ACUTE}"
        self.encrypt([key, key])
        encrypted = json.loads(self.path.read_text())
        self.assertEqual(set(encrypted), {"data"})
        self.assertNotIn("secret_access_key", self.path.read_text())
        self.assertNotIn(key, self.path.read_text())
        with patch("encrypt_config.getpass.getpass", return_value=key):
            self.assertEqual(decrypt_config(encrypted), self.settings)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "already XOR-obfuscated"):
            self.encrypt([])
        self.assertEqual(self.path.read_bytes(), original)

    def test_empty_or_mismatched_keys_leave_original_unchanged(self):
        for keys in ([""], ["first", "second"]):
            with self.subTest(keys=keys):
                with self.assertRaises(ValueError):
                    self.encrypt(keys)
                self.assertEqual(self.path.read_bytes(), self.original)

    def test_wrong_key_and_invalid_data_fail(self):
        self.encrypt(["right", "right"])
        encrypted = json.loads(self.path.read_text())
        with patch("encrypt_config.getpass.getpass", return_value="wrong"):
            with self.assertRaisesRegex(ValueError, "wrong key or invalid data"):
                decrypt_config(encrypted)
        with patch("encrypt_config.getpass.getpass", return_value="right"):
            with self.assertRaisesRegex(ValueError, "wrong key or invalid data"):
                decrypt_config({"data": "!"})

    def test_failed_replace_preserves_plaintext_and_cleans_temporary_file(self):
        with patch("encrypt_config.Path.replace", side_effect=PermissionError("blocked")):
            with self.assertRaises(PermissionError):
                self.encrypt(["key", "key"])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.path.parent.glob("configStartup.*.tmp")), [])
