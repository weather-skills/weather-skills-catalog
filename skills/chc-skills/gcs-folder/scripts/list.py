# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "google-auth",
#   "google-cloud-storage>=2.10",
# ]
# ///
"""Print the folder structure under a Google Cloud Storage path."""

import json
import os
import re
import shutil
import subprocess
import sys
import warnings

from weather_skills_core import DataError, UsageError, weather_skill

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.4"

# Secrets holding a key JSON, checked in this order: a service account (the name runners
# store the shared key under), then a personal login.
_CREDENTIAL_ENVS = ("GCLOUD_SERVICE_CREDENTIALS", "GCLOUD_PERSONAL_CREDENTIALS")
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


def _gcs_error(uri: str, exc: Exception) -> DataError:
    """Classify a GCS failure: missing bucket, auth, or transport."""
    code = getattr(exc, "code", None)
    if code == 404:
        return DataError(f"the bucket of {uri} does not exist.")
    if code in (401, 403) or type(exc).__name__ in ("RefreshError", "DefaultCredentialsError"):
        return DataError(f"cannot list {uri}: access denied. {_AUTH_MSG}")
    return DataError(f"listing {uri} failed ({type(exc).__name__}: {str(exc)[:200]}); retry later.")


def children(client, bucket: str, path: str, limit: int) -> tuple[list[dict], bool]:
    """The folders, then the files, directly inside ``path``; at most about ``limit`` of
    them, and whether there are more."""
    prefix = f"{path}/" if path else ""
    folders, files = [], []
    pages = client.list_blobs(bucket, prefix=prefix, delimiter="/").pages
    # Counting per page bounds a flat folder of millions of objects.
    for page in pages:
        folders += [{"type": "folder", "path": p.rstrip("/")} for p in page.prefixes]
        for blob in page:
            if blob.name.endswith("/"):  # the placeholder object of a console-made folder
                continue
            updated = blob.updated.strftime("%Y-%m-%dT%H:%M:%SZ") if blob.updated else None
            files.append({"type": "file", "path": blob.name, "size": blob.size, "updated": updated})
        if len(folders) + len(files) > limit:
            break
    entries = sorted(folders, key=lambda e: e["path"]) + sorted(files, key=lambda e: e["path"])
    return entries[:limit], len(entries) > limit


def walk(client, bucket: str, path: str, depth: int, limit: int) -> tuple[list[dict], bool]:
    """Depth-first entries under ``path``, each with its ``level``; a ``.zarr`` is one entry."""
    out = []

    def visit(folder, level):
        entries, more = children(client, bucket, folder, limit - len(out))
        for entry in entries:
            if len(out) >= limit:
                return True
            out.append({**entry, "level": level})
            if entry["type"] == "folder":
                if entry["path"].endswith(".zarr"):
                    entry["type"] = out[-1]["type"] = "zarr"
                elif level < depth and visit(entry["path"], level + 1):
                    return True
        return more

    return out, visit(path, 1)


def human(size: int | None) -> str:
    """1536 -> '1.5 KB'."""
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def tree_line(entry: dict) -> str:
    name = entry["path"].rsplit("/", 1)[-1]
    indent = "  " * entry["level"]
    if entry["type"] != "file":
        return f"{indent}{name}/"
    return f"{indent}{name}  ({human(entry['size'])}, {(entry['updated'] or '?')[:10]})"


@weather_skill(name="gcs-folder", version=_SKILL_VERSION, output=False)
@weather_skill.argument("uri", help="Folder to list: gs://bucket or gs://bucket/folder.")
@weather_skill.argument(
    "--depth", type=int, default=1, help="Folder levels to show (default 1: direct contents)."
)
@weather_skill.argument(
    "--max-entries", type=int, default=1000, help="Stop after this many entries (default 1000)."
)
@weather_skill.argument(
    "--format",
    choices=("tree", "json"),
    default="tree",
    help="tree (default): indented names; json: one object per entry.",
)
def list_folder(uri, depth, max_entries, format, **kwargs):
    """Print the folder structure under a Google Cloud Storage path."""
    bucket, path = parse_uri(uri)
    if depth < 1:
        raise UsageError("--depth must be at least 1.")
    if max_entries < 1:
        raise UsageError("--max-entries must be at least 1.")
    shown = f"gs://{bucket}/{path}".rstrip("/")

    try:
        client = _client()
        entries, truncated = walk(client, bucket, path, depth, max_entries)
        if not entries and path:
            # A file, a folder holding only its placeholder object, or nothing.
            blob = client.bucket(bucket).get_blob(path)
            if blob is not None:
                raise UsageError(
                    f"{shown} is a file ({human(blob.size)}), not a folder; list its parent."
                )
            if client.bucket(bucket).get_blob(f"{path}/") is None:
                raise DataError(f"nothing at {shown}: no such folder or file.")
    except (DataError, UsageError):
        raise
    except Exception as exc:  # noqa: BLE001 — surface auth and transport failures cleanly
        raise _gcs_error(shown, exc) from None

    if format == "json":
        for entry in entries:
            entry["uri"] = f"gs://{bucket}/{entry.pop('path')}"
        print(json.dumps(entries, indent=2))
    else:
        print(f"{shown}/")
        for entry in entries:
            print(tree_line(entry))
    if truncated:
        print(
            f"Stopped at {len(entries)} entries: raise --max-entries, lower --depth, or list "
            "a subfolder.",
            file=sys.stderr,
        )


if __name__ == "__main__":
    list_folder()
