# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "google-auth",
#   "google-cloud-storage>=2.10",
# ]
# ///
"""Download files, folders and Zarr stores from Google Cloud Storage to a local folder."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
# A store is readable once its root metadata is there, so these come down last.
_ROOT_METADATA = ("zarr.json", ".zmetadata", ".zgroup", ".zattrs")
_URI_RE = re.compile(r"gs://([a-z0-9][a-z0-9._-]{1,220}[a-z0-9])(?:/(.*))?", re.DOTALL)

_AUTH_MSG = (
    "Set GCLOUD_SERVICE_CREDENTIALS to the full JSON of a service-account key, or "
    "GCLOUD_PERSONAL_CREDENTIALS to that of an application_default_credentials.json (no file "
    "needed), GOOGLE_APPLICATION_CREDENTIALS to "
    "the path of such a file, or run "
    "`gcloud auth application-default login` (a plain `gcloud auth login` also works when "
    "the gcloud CLI is on PATH). The account needs read access to the bucket "
    "(roles/storage.objectViewer)."
)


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
    """A storage client; anonymous (public buckets only) when there are no credentials."""
    from google.cloud import storage

    creds = _credentials()
    if creds is None:
        print("No Google Cloud credentials found: reading anonymously.", file=sys.stderr)
        return storage.Client.create_anonymous_client()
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


def is_root_metadata(path: str) -> bool:
    """True for the root metadata of a Zarr store: ``.../x.zarr/zarr.json`` and the like."""
    parts = path.split("/")
    return len(parts) >= 2 and parts[-2].endswith(".zarr") and parts[-1] in _ROOT_METADATA


class Item(NamedTuple):
    """One object to download."""

    key: str
    generation: int | None
    size: int
    local: Path
    last: bool  # root metadata of a Zarr store


def _local_path(root: Path, rel: str, uri: str) -> Path:
    """``root/rel`` for an object name below a folder; refuses names that would land
    outside ``root`` or that the local file system cannot hold."""
    parts = rel.split("/")
    bad = '<>:"\\|?*' if os.name == "nt" else "\\"
    if any(p in ("", ".", "..") or any(c in bad for c in p) for p in parts):
        raise DataError(
            f"gs://{uri}/{rel} has a name that cannot be saved locally. Nothing was "
            "downloaded; download its files one by one."
        )
    path = root.joinpath(*parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise DataError(f"gs://{uri}/{rel} would be saved outside {root}. Nothing was downloaded.")
    return path


def plan(client, uris: list[str], dest: Path) -> tuple[list[Item], list[Path]]:
    """Every object to download, and the local path of each URI."""
    items, roots = [], []
    for uri in uris:
        bucket, path = parse_uri(uri)
        shown = f"gs://{bucket}/{path}".rstrip("/")
        name = path.rsplit("/", 1)[-1] if path else bucket
        root = _local_path(dest, name, bucket)
        blob = client.bucket(bucket).get_blob(path) if path else None
        if blob is not None:
            items.append(Item(f"{bucket}/{path}", blob.generation, blob.size, root, False))
            roots.append(root)
            continue
        found = [
            b
            for b in client.list_blobs(bucket, prefix=f"{path}/" if path else "")
            if not b.name.endswith("/")  # placeholder objects of console-made folders
        ]
        if not found:
            raise DataError(f"nothing to download at {shown}: no such file, or an empty folder.")
        for b in found:
            rel = b.name[len(path) + 1 :] if path else b.name
            local = _local_path(root, rel, f"{bucket}/{path}".rstrip("/"))
            items.append(
                Item(
                    f"{bucket}/{b.name}",
                    b.generation,
                    b.size,
                    local,
                    is_root_metadata(f"{name}/{rel}"),
                )
            )
        roots.append(root)

    seen = {}
    for item in items:
        key = os.path.normcase(str(item.local))
        if key in seen:
            raise UsageError(
                f"gs://{seen[key]} and gs://{item.key} would both be saved as {item.local}."
            )
        seen[key] = item.key
    files = {os.path.normcase(str(i.local)) for i in items}
    for item in items:
        for parent in item.local.parents:
            if os.path.normcase(str(parent)) in files:
                raise DataError(
                    f"gs://{item.key} needs a folder where another object is a file "
                    f"({parent}). Nothing was downloaded; download them separately."
                )
    return items, roots


def check_local(items: list[Item], roots: list[Path], overwrite: bool) -> int:
    """Number of local files that will be replaced. Raises when something is in the way: an
    existing file without --overwrite, a file where a folder is needed (or the reverse), or
    a Zarr store that would end up mixed."""
    wanted = {os.path.normcase(str(i.local)) for i in items}
    clashes, count = [], 0
    for item in items:
        for parent in item.local.parents:
            if parent.is_file():
                raise DataError(f"{parent} is a file, but {item.local} needs it to be a folder.")
        if item.local.is_dir():
            raise DataError(f"{item.local} is a folder, but gs://{item.key} is a file.")
        if item.local.exists():
            count += 1
            clashes.append(str(item.local))
    for root in roots:
        if root.suffix == ".zarr" and root.is_dir():
            stale = [
                p for p in root.rglob("*") if p.is_file() and os.path.normcase(str(p)) not in wanted
            ]
            if stale:
                raise DataError(
                    f"{root} holds {len(stale)} files that gs:// does not have, so downloading into "
                    "it would mix two stores. Nothing was downloaded; use another --dest, or "
                    "remove the local store first."
                )
    if clashes and not overwrite:
        raise DataError(
            f"already there: {', '.join(clashes[:10])} ({count} files in all). Nothing was "
            "downloaded; pass --overwrite to replace, or choose another --dest."
        )
    return count


def download_all(client, items: list[Item], workers: int) -> None:
    """Download every item, Zarr root metadata last. Each file is written under a temporary
    name and renamed when complete, so a failure never leaves a truncated file."""

    def fetch(item):
        bucket, key = item.key.split("/", 1)
        item.local.parent.mkdir(parents=True, exist_ok=True)
        # The listed generation: an object replaced meanwhile is not mixed in.
        blob = client.bucket(bucket).blob(key, generation=item.generation)
        fd, tmp = tempfile.mkstemp(prefix=".part-", dir=item.local.parent)
        os.close(fd)
        try:
            blob.download_to_filename(tmp, checksum="crc32c")
            os.replace(tmp, item.local)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    done = 0
    for last in (False, True):
        batch = [item for item in items if item.last == last]
        failure = None
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(fetch, item): item for item in batch}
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
                f" {done} of {len(items)} files were downloaded before it; rerun with "
                "--overwrite to complete the download."
            )
            if isinstance(exc, OSError):
                raise DataError(f"cannot write {item.local}: {exc}.{note}")
            if getattr(exc, "code", None) == 404:
                raise DataError(
                    f"gs://{item.key} was replaced or deleted during the download.{note}"
                )
            raise DataError(str(_gcs_error(f"downloading gs://{item.key}", exc)) + note)


@weather_skill(name="gcs-folder", version=_SKILL_VERSION, output=False)
@weather_skill.argument(
    "uris", nargs="+", help="Files or folders to download: gs://bucket/path (a .zarr is a folder)."
)
@weather_skill.argument(
    "--dest",
    required=True,
    help="Local folder to save into (created if missing); each path keeps its own name in it.",
)
@weather_skill.argument("--overwrite", action="store_true", help="Replace local files that exist.")
@weather_skill.argument(
    "--dry-run", action="store_true", help="Check and list the download without saving anything."
)
@weather_skill.argument("--workers", type=int, default=8, help="Parallel downloads (default 8).")
def download(uris, dest, overwrite, dry_run, workers, **kwargs):
    """Download files, folders and Zarr stores from Google Cloud Storage to a local folder."""
    for uri in uris:
        parse_uri(uri)
    if workers < 1:
        raise UsageError("--workers must be at least 1.")
    dest = Path(os.path.abspath(dest))
    if dest.exists() and not dest.is_dir():
        raise UsageError(f"--dest {dest} is a file; give a folder.")

    try:
        client = _client()
        items, roots = plan(client, uris, dest)
    except (DataError, UsageError):
        raise
    except Exception as exc:  # noqa: BLE001 — surface auth and transport failures cleanly
        raise _gcs_error(f"reading {', '.join(uris[:3])}", exc) from None
    replaced = check_local(items, roots, overwrite)
    total = sum(item.size or 0 for item in items) / 1e6

    if not dry_run:
        download_all(client, items, workers)
    verb = "Would download" if dry_run else "Downloaded"
    print(f"{verb} {len(items)} files ({total:.1f} MB), replacing {replaced}.", file=sys.stderr)
    for root in roots:
        print(root)


if __name__ == "__main__":
    download()
