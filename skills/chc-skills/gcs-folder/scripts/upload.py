# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "google-auth",
#   "google-cloud-storage>=2.10",
# ]
# ///
"""Upload local files and folders (including Zarr stores) to a Google Cloud Storage folder."""

import json
import os
import re
import shutil
import subprocess
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NamedTuple

from weather_skills_core import DataError, UsageError, weather_skill

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.4"

# Secrets holding a key JSON, checked in this order: a service account (the name runners
# store the shared key under), then a personal login.
_CREDENTIAL_ENVS = ("GCLOUD_SERVICE_CREDENTIALS", "GCLOUD_PERSONAL_CREDENTIALS")
_URI_RE = re.compile(r"gs://([a-z0-9][a-z0-9._-]{1,220}[a-z0-9])(?:/(.*))?", re.DOTALL)
# A store is readable once its root metadata is there, so these go up last.
_ROOT_METADATA = ("zarr.json", ".zmetadata", ".zgroup", ".zattrs")

_AUTH_MSG = (
    "Set GCLOUD_SERVICE_CREDENTIALS to the full JSON of a service-account key, or "
    "GCLOUD_PERSONAL_CREDENTIALS to that of an application_default_credentials.json (no file "
    "needed), GOOGLE_APPLICATION_CREDENTIALS to "
    "the path of such a file, or run "
    "`gcloud auth application-default login` (a plain `gcloud auth login` also works when "
    "the gcloud CLI is on PATH). The account must be allowed to list and create objects in "
    "the bucket, and to delete them for --overwrite (roles/storage.objectUser)."
)


def is_root_metadata(path: str) -> bool:
    """True for the root metadata of a Zarr store: ``.../x.zarr/zarr.json`` and the like."""
    parts = path.split("/")
    return len(parts) >= 2 and parts[-2].endswith(".zarr") and parts[-1] in _ROOT_METADATA


class Item(NamedTuple):
    """One file to upload."""

    local: Path
    key: str
    last: bool  # root metadata of a Zarr store


def parse_uri(uri: str) -> tuple[str, str]:
    """``gs://bucket/a/b/`` -> ``("bucket", "a/b")``."""
    match = _URI_RE.fullmatch(uri)
    if match is None:
        raise UsageError(f"{uri!r} is not a gs://bucket[/folder] path.")
    path = (match.group(2) or "").strip("/")
    if path and any(part in ("", ".", "..") for part in path.split("/")):
        raise UsageError(f"{uri!r} has an empty, '.' or '..' folder name.")
    return match.group(1), path


def _gcloud_token():
    """Access token of the gcloud CLI's login, or None when gcloud is unavailable."""
    exe = shutil.which("gcloud")
    if exe is None:
        return None
    try:
        result = subprocess.run(
            [exe, "auth", "print-access-token"], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip() or None


def _key_credentials(info: dict):
    """Credentials from a service-account key, or from the authorized_user login file that
    `gcloud auth application-default login` writes. Other types raise ValueError: they can
    name URLs or commands to run."""
    import google.oauth2.credentials
    import google.oauth2.service_account

    kind = info.get("type")
    if kind == "service_account":
        return google.oauth2.service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
    if kind == "authorized_user":
        # The scopes were fixed at login; asking for others fails.
        return google.oauth2.credentials.Credentials.from_authorized_user_info(info)
    raise ValueError("unsupported credential type")


def _credentials():
    """The key JSON in GCLOUD_SERVICE_CREDENTIALS or GCLOUD_PERSONAL_CREDENTIALS, else Application Default Credentials, else the gcloud
    login, else None (no credentials found)."""
    import google.auth
    import google.auth.exceptions
    import google.oauth2.credentials

    for name in _CREDENTIAL_ENVS:
        raw = os.environ.get(name, "").strip()
        if not raw:
            continue
        # The error text can quote key material, so it is not shown.
        try:
            return _key_credentials(json.loads(raw))
        except (ValueError, TypeError, AttributeError):
            raise DataError(
                f"{name} does not hold a valid service-account key JSON or "
                "application_default_credentials.json (type authorized_user)."
            ) from None
    try:
        with warnings.catch_warnings():
            # Object reads and writes bill the bucket's project, so a personal login needs
            # no quota project; the warning would only add noise.
            warnings.filterwarnings("ignore", message=".*without a quota project")
            creds, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
        return creds
    except google.auth.exceptions.DefaultCredentialsError:
        token = _gcloud_token()
        return google.oauth2.credentials.Credentials(token) if token else None


def _client():
    from google.cloud import storage

    creds = _credentials()
    if creds is None:
        raise DataError(f"no Google Cloud credentials found. {_AUTH_MSG}")
    # Object calls need no project, and a gcloud-token login has none to infer.
    return storage.Client(project=None, credentials=creds)


def _gcs_error(action: str, exc: Exception) -> DataError:
    """Classify a GCS failure: missing bucket, auth, or transport."""
    code = getattr(exc, "code", None)
    if code == 404:
        return DataError(f"{action} failed: the bucket does not exist.")
    if code in (401, 403) or type(exc).__name__ in ("RefreshError", "DefaultCredentialsError"):
        return DataError(f"{action} failed: access denied. {_AUTH_MSG}")
    return DataError(f"{action} failed ({type(exc).__name__}: {str(exc)[:200]}); retry later.")


def plan(paths: list[str], folder: str) -> tuple[list[Item], list[str]]:
    """Every file to upload, and the top-level key of each path (folders end in ``/``)."""
    items, roots = [], []
    for raw in paths:
        # Gives '.' and '..' a name; a symlink keeps its own.
        path = Path(os.path.abspath(raw))
        if not path.exists():
            raise UsageError(f"{raw} does not exist.")
        if not path.name:
            raise UsageError(f"{raw} is a drive root; upload a file or folder inside it.")
        root = f"{folder}/{path.name}" if folder else path.name
        if path.is_file():
            items.append(Item(path, root, False))
            roots.append(root)
            continue
        files = []
        for base, dirs, names in os.walk(path):
            for name in [*dirs, *names]:
                # Following one could send files from outside the folder.
                if (Path(base) / name).is_symlink():
                    raise UsageError(f"{Path(base) / name} is a symbolic link; not uploaded.")
            files += [Path(base) / name for name in names]
        if not files:
            raise UsageError(f"{raw} holds no files.")
        for file in sorted(files):
            rel = file.relative_to(path).as_posix()
            items.append(Item(file, f"{root}/{rel}", is_root_metadata(f"{path.name}/{rel}")))
        roots.append(f"{root}/")
    keys = [item.key for item in items]
    if len(set(keys)) < len(keys):
        raise UsageError("two of the given paths would upload to the same name.")
    return items, roots


def check_destination(client, bucket, items, roots, overwrite) -> int:
    """Number of objects that will be replaced. Raises when something is in the way: any
    existing object without --overwrite, or a Zarr store that would end up mixed."""
    keys = {item.key for item in items}
    clashes, count = [], 0
    for root in roots:
        is_zarr = root.endswith(".zarr/")
        there = set()
        for blob in client.list_blobs(bucket, prefix=root):
            if blob.name == root and root.endswith("/"):
                continue  # placeholder object of a console-made folder
            if not root.endswith("/") and blob.name != root:
                break  # names sort, so the object itself comes first
            there.add(blob.name)
        stale = there - keys
        if is_zarr and overwrite and stale:
            raise DataError(
                f"gs://{bucket}/{root} holds {len(stale)} objects that the local store does "
                "not have, so overwriting would mix two stores. Nothing was uploaded; use "
                "another name, or ask for the old store to be removed first."
            )
        hits = there if is_zarr else there & keys
        if hits:
            count += len(hits)
            clashes.append(f"gs://{bucket}/{root if is_zarr else min(hits)}")
    if clashes and not overwrite:
        raise DataError(
            f"already there: {', '.join(clashes[:10])} ({count} objects in all). Nothing was "
            "uploaded; pass --overwrite to replace, or choose another --dest."
        )
    return count


def upload_all(client, bucket, items, overwrite, workers):
    """Upload every item, Zarr root metadata last; returns nothing or raises DataError."""
    target = client.bucket(bucket)

    def send(item):
        # Generation 0 makes GCS refuse an object created since the check.
        target.blob(item.key).upload_from_filename(
            str(item.local),
            checksum="crc32c",
            if_generation_match=None if overwrite else 0,
        )

    done = 0
    for last in (False, True):
        batch = [item for item in items if item.last == last]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(send, item): item for item in batch}
            failure = None
            for future in as_completed(futures):
                if future.cancelled():
                    continue
                exc = future.exception()
                if exc is None:
                    done += 1
                elif failure is None:
                    failure = (futures[future], exc)
                    for other in futures:
                        other.cancel()
        if failure:
            item, exc = failure
            note = (
                f" {done} of {len(items)} files were uploaded before it; rerun with "
                "--overwrite to complete the upload."
            )
            if getattr(exc, "code", None) == 412:
                raise DataError(
                    f"gs://{bucket}/{item.key} appeared during the upload "
                    f"and was not replaced. {done} of {len(items)} files were uploaded."
                )
            raise DataError(str(_gcs_error(f"uploading gs://{bucket}/{item.key}", exc)) + note)


@weather_skill(name="gcs-folder", version=_SKILL_VERSION, output=False)
@weather_skill.argument("paths", nargs="+", help="Local files or folders to upload.")
@weather_skill.argument(
    "--dest",
    required=True,
    help="Destination folder gs://bucket[/folder]; each path keeps its own name inside it.",
)
@weather_skill.argument(
    "--overwrite", action="store_true", help="Replace objects that already exist."
)
@weather_skill.argument(
    "--dry-run", action="store_true", help="Check and list the upload without sending anything."
)
@weather_skill.argument("--workers", type=int, default=8, help="Parallel uploads (default 8).")
def upload(paths, dest, overwrite, dry_run, workers, **kwargs):
    """Upload local files and folders (including Zarr stores) to a Google Cloud Storage folder."""
    bucket, folder = parse_uri(dest)
    if workers < 1:
        raise UsageError("--workers must be at least 1.")
    items, roots = plan(paths, folder)
    total = sum(item.local.stat().st_size for item in items) / 1e6

    try:
        client = _client()
        replaced = check_destination(client, bucket, items, roots, overwrite)
    except DataError:
        raise
    except Exception as exc:  # noqa: BLE001 — surface auth and transport failures cleanly
        raise _gcs_error(f"checking gs://{bucket}/{folder}", exc) from None

    if not dry_run:
        upload_all(client, bucket, items, overwrite, workers)
    verb = "Would upload" if dry_run else "Uploaded"
    print(f"{verb} {len(items)} files ({total:.1f} MB), replacing {replaced}.", file=sys.stderr)
    for root in roots:
        print(f"gs://{bucket}/{root.rstrip('/')}")


if __name__ == "__main__":
    upload()
