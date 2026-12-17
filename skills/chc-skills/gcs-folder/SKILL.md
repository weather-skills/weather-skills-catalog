---
name: gcs-folder
description: "Work with a Google Cloud Storage folder (gs://bucket/folder): list its folder structure as a tree or JSON, download files, folders or Zarr stores from it, and upload local files, folders, figures or Zarr stores to it. Existing files are never replaced unless asked, and nothing is ever deleted. Listing and downloading from public buckets needs no credentials; private buckets and every upload need Google Cloud credentials. Use when the user asks what is in a bucket or Google Cloud folder, wants data from one, or wants to upload, save or share outputs to Google Cloud. Not Google Drive."
license: MIT
compatibility: "Requires Python 3.12 and uv. Uses the Google Cloud Storage API. Private buckets and uploads need Google Cloud credentials, tried in this order: GCLOUD_SERVICE_CREDENTIALS (raw JSON of a service-account key), GCLOUD_PERSONAL_CREDENTIALS (raw JSON of a personal login's application_default_credentials.json), GOOGLE_APPLICATION_CREDENTIALS (path of such a file), Application Default Credentials, or a `gcloud auth login` session."
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/list.py *) Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/download.py *)
metadata:
  catalog-group: agent-tooling
---

# gcs-folder

`list.py` prints what is in a `gs://` folder. `download.py` copies files and folders from one to your computer, and `upload.py` copies local ones into one.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/list.py gs://BUCKET[/FOLDER] [--depth 1] [--max-entries 1000] [--format tree|json]
uv run ${CLAUDE_SKILL_DIR}/scripts/download.py gs://BUCKET/PATH [gs://... ...] --dest LOCAL_FOLDER [--overwrite] [--dry-run] [--workers 8]
uv run ${CLAUDE_SKILL_DIR}/scripts/upload.py PATH [PATH ...] --dest gs://BUCKET[/FOLDER] [--overwrite] [--dry-run] [--workers 8]
```

### Arguments: list.py
- `uri` — the folder: `gs://bucket` or `gs://bucket/folder`.
- `--depth` — folder levels to show. Default 1, the direct contents.
- `--max-entries` — stop after this many entries. Default 1000; stderr says when the list was cut.
- `--format` — `tree` (default) or `json`.

### Arguments: download.py
- `uris` — files or folders in a bucket. A Zarr store is a folder: pass `gs://.../name.zarr`.
- `--dest` — local folder, created if missing. Each path keeps its own name inside it.
- `--overwrite` — replace local files that already exist.
- `--dry-run` — run every check and print the local paths and total size without saving anything.
- `--workers` — parallel downloads. Default 8.

### Arguments: upload.py
- `paths` — local files or folders. A Zarr store is a folder.
- `--dest` — destination folder. Each path keeps its own name inside it: `out.zarr` with `--dest gs://b/x` becomes `gs://b/x/out.zarr`. Folders are created as needed.
- `--overwrite` — replace objects that already exist.
- `--dry-run` — run every check and print the destinations without sending anything.
- `--workers` — parallel uploads. Default 8.

### Output
- `list.py` stdout, `tree`: the folder, then indented entries; folders end in `/`, files show size and last-modified date. `json`: a list of `{type, uri, level}` with `type` `folder`, `zarr` or `file`, plus `size` and `updated` for files.
- `download.py` stdout: one local path per given URI, ready for the next skill. stderr: files, size, and how many local files are replaced.
- `upload.py` stdout: one `gs://` URI per given path. stderr: files, size, and how many objects are replaced.

### Notes
- Before an upload, tell the user the exact destination and get their go-ahead, unless they named it themselves. An upload is visible to everyone who can read the bucket, and some buckets are public (any with "public" in its name, and `gs://africa-forecasting-data`).
- Never upload licensed or private data (KMSA WRF, raw ECMWF 0.4° fields) to a public bucket, and never upload a folder that holds keys or credentials: hidden files are uploaded too.
- `download.py` copies whole objects; it does not cut out a region or a time range. List first to see sizes, and run `--dry-run` for the total before a big download. To use only part of a big store, download it and then run `clip-region` or `select`.
- Without `--overwrite`, one existing object stops the whole upload before anything is sent. Ask the user before adding `--overwrite`.
- Never print a credential value.

### Example
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/list.py gs://africa-forecasting-data --depth 2 --max-entries 50
uv run ${CLAUDE_SKILL_DIR}/scripts/download.py gs://africa-forecasting-data/era5/era5_olr_2015.nc --dest data
uv run ${CLAUDE_SKILL_DIR}/scripts/upload.py onset.png onset.zarr --dest gs://my-bucket/briefings/2026-11-30 --dry-run
```
The first two need no credentials; the second saves and prints `data/era5_olr_2015.nc` (27 MB). The third only checks and prints the destinations; run it without `--dry-run` to upload.

## Details

### Credentials
- `GCLOUD_SERVICE_CREDENTIALS` — the full contents of a GCP service-account key JSON, or of the `application_default_credentials.json` (type `authorized_user`) that `gcloud auth application-default login` writes. The account needs `roles/storage.objectViewer` on the bucket to list and download, and `roles/storage.objectUser` to upload. Prefer a service account limited to the bucket. Used first when set.
- `GCLOUD_PERSONAL_CREDENTIALS` — the full contents of that `application_default_credentials.json` for a personal Google account with that access. It reaches everything the account can in Google Cloud, so keep it only where you would keep your password. Used only if `GCLOUD_SERVICE_CREDENTIALS` is unset.
- `GOOGLE_APPLICATION_CREDENTIALS` — the path of a JSON file of either type with that access. Used only if neither key JSON variable is set.

### Errors
- Exit 1 — no credentials, an unusable credential JSON, an expired or revoked login, or access denied (the message lists the ways to authenticate); bucket, folder or file not found; files or objects already there; a local Zarr store that would be mixed; an object name that cannot be saved locally (such as `..` or, on Windows, `:`); a transport failure (an interrupted upload or download says how many files were done, and `--overwrite` completes it).
- Exit 2 — not a `gs://` path; a file given to `list.py`; a `download.py --dest` that is a file; two URIs saved to the same local path; a local path that is missing, empty, a drive root, or holds a symbolic link; two paths with the same name; an out-of-range number.

### Write safety
- Nothing is deleted and no permissions are changed. A folder holding a symbolic link is refused.
- A `.zarr` store counts as one entry in a listing and is not opened; pass its own URI to see inside.
- Each downloaded file is saved under a temporary name and renamed when complete, and a Zarr store's root metadata comes last, so an interrupted download never leaves a truncated file or a store that looks complete. A local store is never mixed with files from another one.
- An object replaced in the bucket while it downloads is not mixed in: the run stops, and a rerun with `--overwrite` gets the new version.
- A Zarr store is only overwritten by one that replaces every object in it, so two stores never mix. Its root metadata is uploaded last, so a new store opens only once it is complete.
