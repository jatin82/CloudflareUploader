# Resumable Cloudflare R2 uploader

Run locally in PowerShell with Python 3.10+ and an existing R2 bucket.
If Python is missing, run `winget install -e --id Python.Python.3.12 --scope user`
and reopen PowerShell. From this directory:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
```

Create [R2 S3 credentials](https://developers.cloudflare.com/r2/api/tokens/)
with Object Read & Write access scoped to the destination bucket. Use the
access key ID and secret access key, not the API token value. Set the
`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY` environment
variables.

Set the destination in `config.json` next to `upload.py`:

```json
{
  "path": "public/software/"
}
```

```powershell
.\.venv\Scripts\python.exe .\upload.py "D:\Videos\movie.mp4"
```

`path` starts with the bucket name followed by optional folders. The uploader
appends the original filename, so the example uploads to `r2://public/software/movie.mp4`.
Use `public` for the bucket root. Append `my-bucket/backups/` to the command
to override the destination, or use `--key` to override the full object key.
Completing an upload replaces any existing
object with the same key. Do not run simultaneous uploads to the same key.

The terminal shows a live progress bar, percentage and MiB sent, including
resumed parts. Wait for `Uploaded to` after R2 finalizes the upload.

Press **Ctrl+C** to pause. Repeat the exact command to resume, even after
rebooting. Keep the file unchanged and in place. The script saves the upload
ID (not credentials) in `%USERPROFILE%\.r2-uploads` and asks R2 which parts
are complete. An unfinished part restarts. Parts are 16 MiB or larger to keep
the count within 10,000. Empty files use a single request.

R2 aborts incomplete multipart uploads after seven days by default. Adjust
the bucket lifecycle rule before starting if you need longer. If an upload
expires or you change the file, remove only the printed checkpoint after
checking R2, then rerun to start over. Abandoned parts may incur storage
charges until cleaned up.
