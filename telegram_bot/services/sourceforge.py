"""SourceForge mirror: resolve a project file link, download it, and hand it to Drive.

SourceForge answers /download with a 302 to a per-request mirror URL that carries a
time-limited token, so the browser link everyone copies cannot be streamed twice.
This module resolves that redirect itself, follows the mirror host, and reports
progress while the bytes land on disk.
"""
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

from .drive import sanitize_error

SOURCEFORGE_HOSTS = ("sourceforge.net", "sf.net")
# /projects/<project>/files/<path...>[/download]; SourceForge 301s the bare form.
_PROJECT_FILE_RE = re.compile(
    r"^/projects/(?P<project>[A-Za-z0-9._+-]+)/files/(?P<path>.+?)/?$"
)
# Direct mirror links: downloads.sourceforge.net, <mirror>.dl.sourceforge.net, ...
_MIRROR_FILE_RE = re.compile(r"^/project/(?P<project>[A-Za-z0-9._+-]+)/(?P<path>.+)$")
# A released build keeps this shape: <dir>/<version>/<file>
_DIRECT_FILE_RE = re.compile(r"^(?:.+?/)?(?P<version>\d[\w.+-]*)/(?P<file>[^/]+)$")

# SourceForge's bot wall rejects a browser UA string; the tool UAs it expects
# (curl/wget/requests) pass through to the redirect untouched.
_RESOLVE_UA = "python-requests"
MAX_MIRROR_BYTES = int(os.environ.get("MIRROR_MAX_MB", "0") or 0) * 1024 * 1024
MIRROR_TIMEOUT_SECONDS = max(30, int(os.environ.get("MIRROR_TIMEOUT_SECONDS", "1800") or 1800))
_CHUNK_SIZE = 1024 * 256


class SourceForgeUrlError(ValueError):
    """Raised when the pasted link is not a SourceForge file link."""


class SourceForgeBlockedError(RuntimeError):
    """Raised when SourceForge answers with its HTML bot wall instead of a file."""


class SourceForgeEmptyDownloadError(RuntimeError):
    """Raised when the resolved URL returns no bytes."""


class MirrorTooLargeError(RuntimeError):
    """Raised when the release exceeds MIRROR_MAX_MB."""


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def is_sourceforge_url(value: str) -> bool:
    try:
        parsed = urlparse((value or "").strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    return any(_host_matches(host, domain) for domain in SOURCEFORGE_HOSTS)


def parse_sourceforge_url(value: str) -> dict:
    """Return {project, path, fileName, version} for a SourceForge file link.

    Accepts both the browser form (/projects/<p>/files/...) and the direct mirror
    form (/project/<p>/...), with or without the trailing /download. Folder links
    and project pages are rejected before any network call.
    """
    if not is_sourceforge_url(value):
        raise SourceForgeUrlError("Not a SourceForge link.")
    parsed = urlparse(value.strip())
    path = unquote(parsed.path or "")

    match = _PROJECT_FILE_RE.match(path)
    if not match and path.startswith("/project/"):
        match = _MIRROR_FILE_RE.match(path)
    if not match:
        raise SourceForgeUrlError("Send a SourceForge file link, not a project or folder page.")

    project = match.group("project")
    file_path = match.group("path").strip("/")
    if file_path.endswith("/download"):
        file_path = file_path[: -len("/download")].rstrip("/")
    if not file_path:
        raise SourceForgeUrlError("Send a SourceForge file link, not a folder page.")

    name = file_path.rsplit("/", 1)[-1]
    # SourceForge folder URLs carry no /download suffix and no file extension;
    # resolving one would just hand back an HTML listing.
    if not name or ("." not in name and "/" not in file_path):
        raise SourceForgeUrlError("That link points at a folder, not a file.")

    direct = _DIRECT_FILE_RE.match(file_path)
    return {
        "project": project,
        "path": file_path,
        "fileName": name,
        "version": direct.group("version") if direct else None,
        "downloadUrl": f"https://sourceforge.net/projects/{project}/files/{file_path}/download",
    }


def resolve_download_url(url: str, session=None) -> dict:
    """Follow SourceForge's redirect chain and return the mirror file URL.

    Returns {url, fileName, contentType, size}. The mirror URL carries a
    time-limited token, so the caller must start streaming right away.
    """
    session = session or requests
    headers = {"User-Agent": _RESOLVE_UA}
    response = session.get(url, allow_redirects=True, stream=True, timeout=(15, 60), headers=headers)
    try:
        response.raise_for_status()
        content_type = (response.headers.get("Content-Type") or "").lower()
        disposition = response.headers.get("Content-Disposition") or ""
        if "text/html" in content_type and "attachment" not in disposition:
            raise SourceForgeBlockedError(
                "SourceForge answered with a web page instead of the file. "
                "Open the project page once in a browser, then retry."
            )
        name = None
        match = re.search(r'filename\*?="?([^";]+)"?', disposition)
        if match:
            name = os.path.basename(unquote(match.group(1)))
        size = response.headers.get("Content-Length")
        return {
            "url": response.url,
            "fileName": name,
            "contentType": content_type,
            "size": int(size) if size and size.isdigit() else None,
        }
    finally:
        response.close()


def download_sourceforge_file(
    url: str,
    dest_dir: str | None = None,
    *,
    on_progress=None,
    session=None,
    max_bytes: int = MAX_MIRROR_BYTES,
    timeout_seconds: int = MIRROR_TIMEOUT_SECONDS,
    resolve=resolve_download_url,
) -> dict:
    """Download one SourceForge release to dest_dir.

    Returns {filePath, fileName, size, project, version, sourceUrl}. Partial files
    are removed on any failure so a retry never resumes a corrupt prefix.
    """
    session = session or requests
    info = parse_sourceforge_url(url)
    resolved = resolve(info["downloadUrl"], session=session)
    fileName = resolved.get("fileName") or info["fileName"]
    declared = resolved.get("size")
    if max_bytes and declared and declared > max_bytes:
        raise MirrorTooLargeError(
            f"{declared / (1024 ** 2):.1f} MB is over the MIRROR_MAX_MB limit of {max_bytes // (1024 ** 2)} MB."
        )

    directory = Path(dest_dir or tempfile.mkdtemp(prefix="sf-mirror-"))
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / fileName
    tmp = target.with_name(target.name + ".part")

    response = session.get(
        resolved["url"],
        stream=True,
        timeout=(15, max(60, timeout_seconds)),
        headers={"User-Agent": _RESOLVE_UA},
    )
    try:
        response.raise_for_status()
        written = 0
        started = time.time()
        with tmp.open("wb") as output:
            for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                if not chunk:
                    continue
                written += len(chunk)
                if max_bytes and written > max_bytes:
                    raise MirrorTooLargeError(
                        f"The download crossed the MIRROR_MAX_MB limit of {max_bytes // (1024 ** 2)} MB."
                    )
                if time.time() - started > timeout_seconds:
                    raise TimeoutError("SourceForge download timed out.")
                output.write(chunk)
                if on_progress:
                    on_progress(written, declared)
        if written == 0:
            raise SourceForgeEmptyDownloadError("SourceForge returned an empty file.")
        if declared and written != declared:
            raise IOError(f"Expected {declared} bytes, received {written}.")
        tmp.replace(target)
    except Exception:
        tmp.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise
    finally:
        response.close()

    logging.info(
        "[MIRROR] Downloaded %s (%s bytes) from %s",
        fileName,
        written,
        info["project"],
    )
    return {
        "filePath": str(target),
        "fileName": fileName,
        "size": written,
        "project": info["project"],
        "version": info["version"],
        "sourceUrl": url,
        "removed": False,
    }


def remove_downloaded_file(file_path: str) -> None:
    if file_path:
        Path(file_path).unlink(missing_ok=True)


def mirror_error_text(error: Exception) -> str:
    """Map a mirror failure to one short user-facing line."""
    if isinstance(error, SourceForgeUrlError):
        return f"✗ {error}"
    if isinstance(error, MirrorTooLargeError):
        return f"✗ {error}"
    if isinstance(error, SourceForgeBlockedError):
        return f"✗ {error}"
    if isinstance(error, SourceForgeEmptyDownloadError):
        return f"✗ {error}"
    if isinstance(error, TimeoutError):
        return "✗ The SourceForge download timed out. Retry, or pick a smaller file."
    if isinstance(error, requests.HTTPError):
        status = getattr(getattr(error, "response", None), "status_code", None)
        if status == 404:
            return "✗ SourceForge has no file at that path. Check the project page for the current release."
        return f"✗ SourceForge answered HTTP {status}." if status else "✗ SourceForge refused the request."
    return f"✗ Failed to mirror the SourceForge file.\n· reason: {sanitize_error(error)[:180]}"
