import argparse
import hashlib
import io
import json
import os
import sys
import time
import uuid
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from encrypt_config import decrypt_config


def progress(sent, total):
    filled = sent * 20 // total
    bar = "#" * filled + "-" * (20 - filled)
    percent = sent * 1000 // total / 10
    print(f"\r[{bar}] {percent:5.1f}%  {sent / 1048576:.1f}/{total / 1048576:.1f} MiB",
          end="", flush=True)


class UploadBody(io.BytesIO):
    def __init__(self, data, offset, total):
        super().__init__(data)
        self.offset = offset
        self.total = total
        self.next_update = None

    def read(self, size=-1):
        chunk = super().read(size)
        if chunk and self.next_update is not None and time.monotonic() >= self.next_update:
            progress(self.offset + self.tell(), self.total)
            self.next_update = time.monotonic() + 0.2
        return chunk


def start_sending(request, **kwargs):
    # Ignore SDK reads for signing; count only reads by the HTTP transport.
    if isinstance(request.body, UploadBody):
        request.body.next_update = 0


def fingerprint(file):
    stat = os.fstat(file.fileno())
    return [stat.st_size, stat.st_mtime_ns, stat.st_ino]


def upload(client, path, bucket, key, checkpoint):
    target = {"Bucket": bucket, "Key": key}
    with path.open("rb") as file:
        source = fingerprint(file)
        size = source[0]
        if size > 5 * 1024**4:
            raise ValueError("R2 objects cannot exceed 5 TiB.")

        if checkpoint.exists():
            state = json.loads(checkpoint.read_text())
            if state["source"] != source:
                raise ValueError(f"Source changed. Refusing to resume {checkpoint}.")
        elif size == 0:
            client.put_object(**target, Body=b"")
            return
        else:
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            token = uuid.uuid4().hex
            result = client.create_multipart_upload(**target, Metadata={"transfer": token})
            state = {
                "source": source,
                "part_size": max(16 * 1024**2, (size + 9999) // 10000),
                "id": result["UploadId"],
                "token": token,
            }
            temp = checkpoint.with_suffix(".tmp")
            temp.write_text(json.dumps(state))
            temp.replace(checkpoint)

        request = dict(target, UploadId=state["id"])
        part_size = state["part_size"]
        existing = {}
        try:
            pages = client.get_paginator("list_parts").paginate(**request)
            for page in pages:
                for part in page.get("Parts", []):
                    existing[part["PartNumber"]] = part
        except ClientError as error:
            if error.response["Error"]["Code"] != "NoSuchUpload":
                raise
            # Completion may have succeeded before the laptop lost its connection.
            try:
                head = client.head_object(**target)
            except ClientError as lookup:
                if lookup.response["Error"]["Code"] not in ("404", "NoSuchKey", "NotFound"):
                    raise
                raise ValueError(f"Upload expired or aborted. Remove {checkpoint} to restart.") from lookup
            if head["Metadata"].get("transfer") != state["token"] or head["ContentLength"] != size:
                raise ValueError(f"Upload unavailable. Check R2 before removing {checkpoint}.") from error
            checkpoint.unlink()
            return

        parts = []
        for number, offset in enumerate(range(0, size, part_size), 1):
            length = min(part_size, size - offset)
            part = existing.get(number)
            if part is None or part["Size"] != length:
                file.seek(offset)
                data = file.read(length)
                if len(data) != length or fingerprint(file) != source:
                    raise ValueError("Source changed during upload.")
                progress(offset, size)
                with UploadBody(data, offset, size) as body:
                    del data
                    part = client.upload_part(**request, PartNumber=number, Body=body)
            parts.append({"PartNumber": number, "ETag": part["ETag"]})

        if fingerprint(file) != source:
            raise ValueError("Source changed during upload.")
        progress(size, size)
        print("\nFinalizing upload...", flush=True)
        client.complete_multipart_upload(**request, MultipartUpload={"Parts": parts})
        checkpoint.unlink()


def main():
    parser = argparse.ArgumentParser(description="Upload to R2. Ctrl+C pauses; repeat to resume.")
    parser.add_argument("file", type=Path)
    parser.add_argument("destination", nargs="?", help="Override the configured bucket/folder path")
    parser.add_argument("--key", help="Override the full object key instead of using folder/filename")
    args = parser.parse_args()
    def load_config(filename):
        config_path = Path(__file__).with_name(filename)
        settings = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.exists() else {}
        if filename == "configStartup.json":
            settings = decrypt_config(settings)
        if not isinstance(settings, dict) or not all(isinstance(v, str) for v in settings.values()):
            parser.error(f"{filename} must be a JSON object with string values.")
        return settings

    settings = load_config("config.json")
    startup = load_config("configStartup.json")

    def credential(field):
        variable = "R2_" + field.upper()
        value = os.environ.get(variable) or startup.get(field)
        if not value:
            parser.error(f"Set {field} in configStartup.json or define {variable}.")
        return value

    destination = args.destination or settings.get("path", settings.get("bucket", ""))
    bucket, _, folder = destination.rstrip("/").partition("/")
    if not bucket:
        parser.error("Set path in config.json to bucket/folder or supply it on the command line.")
    path = args.file.resolve(strict=True)
    filename = args.file.name
    key = args.key or (f"{folder}/{filename}" if folder else filename)
    account = credential("account_id")
    if len(account) != 32 or any(c not in "0123456789abcdefABCDEF" for c in account):
        parser.error("Expected a 32-character hexadecimal R2_ACCOUNT_ID.")
    client = boto3.client(
        "s3",
        endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
        region_name="auto",
        aws_access_key_id=credential("access_key_id"),
        aws_secret_access_key=credential("secret_access_key"),
        config=Config(
            signature_version="s3v4",
            request_checksum_calculation="when_required",
            retries={"mode": "standard", "total_max_attempts": 5},
        ),
    )
    client.meta.events.register("before-send.s3.UploadPart", start_sending)
    identity = json.dumps([account, bucket, key, str(path)])
    name = hashlib.sha256(identity.encode()).hexdigest() + ".json"
    checkpoint = Path.home() / ".r2-uploads" / name
    print(f"Checkpoint: {checkpoint}")
    upload(client, path, bucket, key, checkpoint)
    print(f"Uploaded to r2://{bucket}/{key}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nInterrupted. Repeat the same command to resume.")
    except EOFError:
        sys.exit("\nUpload failed: no decryption key was entered.")
    except (OSError, ValueError, KeyError, BotoCoreError, ClientError) as error:
        sys.exit(f"\nUpload failed: {error}")
