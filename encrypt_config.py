import base64
import binascii
import getpass
import json
import sys
import tempfile
from pathlib import Path


def xor_bytes(data, key):
    key_bytes = key.encode("utf-8")
    if not key_bytes:
        raise ValueError("The XOR key must not be empty.")
    return bytes(value ^ key_bytes[index % len(key_bytes)] for index, value in enumerate(data))


def decrypt_config(settings):
    if not isinstance(settings, dict) or "data" not in settings:
        return settings
    data = settings.get("data")
    if not isinstance(data, str):
        raise ValueError("Invalid XOR configuration: expected base64 data.")
    key = getpass.getpass("Key to decrypt configStartup.json: ")
    try:
        plaintext = xor_bytes(base64.b64decode(data, validate=True), key)
        return json.loads(plaintext.decode("utf-8"))
    except (ValueError, binascii.Error) as error:
        raise ValueError("Cannot decrypt configStartup.json: wrong key or invalid data.") from error


def main():
    path = Path(__file__).with_name("configStartup.json")
    plaintext = path.read_text(encoding="utf-8-sig")
    settings = json.loads(plaintext)
    if isinstance(settings, dict) and "data" in settings:
        raise ValueError("configStartup.json is already XOR-obfuscated; it was not changed.")
    if not isinstance(settings, dict) or not all(isinstance(v, str) for v in settings.values()):
        raise ValueError("configStartup.json must be a JSON object with string values.")
    print("Warning: XOR is obfuscation, not secure encryption.")
    key = getpass.getpass("Key to encrypt configStartup.json: ")
    if not key:
        raise ValueError("The XOR key must not be empty.")
    if key != getpass.getpass("Confirm key: "):
        raise ValueError("Keys do not match; configStartup.json was not changed.")
    encrypted = {
        "data": base64.b64encode(xor_bytes(plaintext.encode("utf-8"), key)).decode("ascii"),
    }
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="configStartup.", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write(json.dumps(encrypted, indent=2) + "\n")
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    print("configStartup.json is now XOR-obfuscated. The key was not saved.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nCancelled. No key was saved.")
    except (OSError, ValueError) as error:
        sys.exit(f"\nEncryption failed: {error}")
