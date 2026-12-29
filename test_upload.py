import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from encrypt_config import main as encrypt_startup
from upload import main, start_sending, upload


class UploadTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "video.bin"
        self.checkpoint = self.path.with_suffix(".json")
        self.client = Mock()
        self.client.create_multipart_upload.return_value = {"UploadId": "session"}
        self.pages = self.client.get_paginator.return_value.paginate
        self.pages.return_value = [{}]

    def transfer(self):
        upload(self.client, self.path, "bucket", "backup", self.checkpoint)

    @patch.dict("os.environ", R2_ACCOUNT_ID="", R2_ACCESS_KEY_ID="", R2_SECRET_ACCESS_KEY="")
    @patch("upload.upload")
    @patch("upload.boto3.client")
    def test_local_config_and_overrides(self, client, send):
        self.path.touch()
        (self.path.parent / "config.json").write_text(json.dumps({"path": "public/software/"}))
        startup = dict(account_id="a" * 32, access_key_id="example", secret_access_key="dummy")
        (self.path.parent / "configStartup.json").write_text(json.dumps(startup))
        with patch("upload.__file__", str(self.path)), patch("sys.argv", ["upload.py", str(self.path)]):
            main()
            self.assertEqual(send.call_args.args[2:4], ("public", "software/video.bin"))
            self.assertEqual(client.call_args.kwargs["aws_access_key_id"], "example")
            with patch("sys.argv", ["upload.py", str(self.path), "other"]):
                main()
                self.assertEqual(send.call_args.args[2:4], ("other", "video.bin"))
            with patch("sys.argv", ["upload.py", str(self.path), "other", "--key", "override"]), \
                    patch.dict("os.environ", R2_ACCESS_KEY_ID="env"):
                main()
                self.assertEqual(send.call_args.args[2:4], ("other", "override"))
                self.assertEqual(client.call_args.kwargs["aws_access_key_id"], "env")
                self.assertEqual(client.call_args.kwargs["aws_secret_access_key"], "dummy")
                self.assertEqual(client.call_args.kwargs["endpoint_url"],
                                 f"https://{'a' * 32}.r2.cloudflarestorage.com")

    @patch.dict("os.environ", R2_ACCOUNT_ID="", R2_ACCESS_KEY_ID="", R2_SECRET_ACCESS_KEY="")
    @patch("upload.boto3.client")
    def test_credentials_are_not_read_from_path_config(self, client):
        self.path.touch()
        settings = dict(path="public/", account_id="a" * 32,
                        access_key_id="example", secret_access_key="dummy")
        (self.path.parent / "config.json").write_text(json.dumps(settings))
        with patch("upload.__file__", str(self.path)), \
                patch("sys.argv", ["upload.py", str(self.path)]), patch("sys.stderr") as error:
            with self.assertRaises(SystemExit) as result:
                main()
        self.assertEqual(result.exception.code, 2)
        self.assertIn("Set account_id in configStartup.json or define R2_ACCOUNT_ID.",
                      "".join(call.args[0] for call in error.write.call_args_list))
        client.assert_not_called()

    def test_invalid_startup_config(self):
        for settings in ([], {"account_id": 123}):
            with self.subTest(settings=settings):
                (self.path.parent / "configStartup.json").write_text(json.dumps(settings))
                with patch("upload.__file__", str(self.path)), \
                        patch("sys.argv", ["upload.py", str(self.path)]), patch("sys.stderr") as error:
                    with self.assertRaises(SystemExit) as result:
                        main()
                self.assertEqual(result.exception.code, 2)
                self.assertIn("configStartup.json must be a JSON object with string values.",
                              "".join(call.args[0] for call in error.write.call_args_list))

    @patch.dict("os.environ", R2_ACCOUNT_ID="", R2_ACCESS_KEY_ID="", R2_SECRET_ACCESS_KEY="")
    @patch("upload.upload")
    @patch("upload.boto3.client")
    def test_encrypted_startup_config(self, client, send):
        self.path.touch()
        (self.path.parent / "config.json").write_text(json.dumps({"path": "public/software/"}))
        startup = dict(account_id="a" * 32, access_key_id="example", secret_access_key="dummy")
        config_path = self.path.parent / "configStartup.json"
        config_path.write_text(json.dumps(startup))
        with patch("encrypt_config.__file__", str(self.path)), \
                patch("encrypt_config.getpass.getpass", return_value="test-key"):
            encrypt_startup()
        encrypted = config_path.read_bytes()
        with patch("upload.__file__", str(self.path)), \
                patch("sys.argv", ["upload.py", str(self.path)]), \
                patch("encrypt_config.getpass.getpass", return_value="test-key") as prompt:
            main()
        prompt.assert_called_once()
        self.assertEqual(send.call_args.args[2:4], ("public", "software/video.bin"))
        self.assertEqual(client.call_args.kwargs["aws_access_key_id"], "example")
        self.assertEqual(client.call_args.kwargs["aws_secret_access_key"], "dummy")
        self.assertEqual(config_path.read_bytes(), encrypted)

    def test_resume_after_interruption(self):
        size = 16 * 1024**2
        self.path.write_bytes(b"a" * size + b"tail")
        self.client.upload_part.side_effect = [{"ETag": "first"}, KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            self.transfer()

        def send_tail(Body, **kwargs):
            self.assertEqual(Body.read(), b"tail")
            return {"ETag": "last"}

        self.client.upload_part.side_effect = send_tail
        self.pages.return_value = [{"Parts": [{"PartNumber": 1, "Size": size, "ETag": "first"}]}]
        self.transfer()
        self.client.create_multipart_upload.assert_called_once()
        calls = self.client.upload_part.call_args_list
        self.assertEqual([call.kwargs["PartNumber"] for call in calls], [1, 2, 2])
        self.client.complete_multipart_upload.assert_called_once_with(
            Bucket="bucket", Key="backup", UploadId="session",
            MultipartUpload={"Parts": [{"PartNumber": 1, "ETag": "first"},
                                       {"PartNumber": 2, "ETag": "last"}]},
        )
        self.assertFalse(self.checkpoint.exists())

    @patch("sys.stdout")
    def test_progress_during_part(self, output):
        self.path.write_bytes(b"abcd")

        def send(Body, **kwargs):
            Body.read()
            Body.seek(0)
            self.assertNotIn("100.0%", str(output.write.call_args_list))
            start_sending(Mock(body=Body))
            Body.read(2)
            self.assertIn("50.0%", str(output.write.call_args_list))
            Body.read()
            return {"ETag": "part"}

        self.client.upload_part.side_effect = send
        self.transfer()
        self.assertIn("100.0%", str(output.write.call_args_list))

    def test_changed_source_is_rejected(self):
        self.path.write_bytes(b"original")
        self.client.upload_part.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.transfer()
        self.path.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.transfer()
        self.client.put_object.assert_not_called()
        self.client.complete_multipart_upload.assert_not_called()

    def test_lost_completion_response(self):
        self.path.write_bytes(b"file")
        self.client.upload_part.return_value = {"ETag": "part"}
        self.client.complete_multipart_upload.side_effect = ConnectionError
        with self.assertRaises(ConnectionError):
            self.transfer()
        self.pages.side_effect = ClientError({"Error": {"Code": "NoSuchUpload"}}, "ListParts")
        metadata = self.client.create_multipart_upload.call_args.kwargs["Metadata"]
        self.client.head_object.return_value = {"ContentLength": 4, "Metadata": metadata}
        self.transfer()
        self.client.upload_part.assert_called_once()
        self.assertFalse(self.checkpoint.exists())
