"""Download, verify and unpack the offline Vosk speech model.

Models live in ``~/.claudedive/models/<name>``. Downloads use HTTPS only
(redirects to plain HTTP are refused), the default model is checked against a
pinned SHA-256, and the zip is extracted member by member with path checks
before an atomic rename into place.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import stat
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable

log = logging.getLogger("claudedive.voice")

MODEL_BASE_URL = "https://alphacephei.com/vosk/models/"
DEFAULT_MODEL = "vosk-model-small-en-us-0.15"

# SHA-256 of the published zip files. A download that does not match is refused.
PINNED_SHA256: dict[str, str] = {
    "vosk-model-small-en-us-0.15":
        "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498",
}

MAX_ZIP_BYTES = 4 * 1024 ** 3          # refuse absurd downloads
MAX_UNPACKED_BYTES = 8 * 1024 ** 3     # zip-bomb guard
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ModelError(RuntimeError):
    pass


def data_dir() -> Path:
    try:
        from claudedive.config import DATA_DIR  # type: ignore
        return Path(DATA_DIR)
    except Exception:
        return Path.home() / ".claudedive"


def models_dir() -> Path:
    return data_dir() / "models"


def model_path(name: str) -> Path:
    check_name(name)
    return models_dir() / name


def check_name(name: str) -> None:
    if not _NAME_RE.match(name or "") or ".." in name:
        raise ModelError(f"invalid model name: {name!r}")


def is_model_dir(path: Path) -> bool:
    return (path / "am" / "final.mdl").is_file() and (path / "conf").is_dir()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# -- safe extraction ---------------------------------------------------------

def safe_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Return the members to extract, or raise ModelError for anything unsafe."""
    total = 0
    out = []
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        p = PurePosixPath(name)
        if (name.startswith("/") or re.match(r"^[A-Za-z]:", name)
                or any(part == ".." for part in p.parts)):
            raise ModelError(f"unsafe path in archive: {info.filename!r}")
        mode = (info.external_attr >> 16) & 0xFFFF
        if stat.S_ISLNK(mode):
            raise ModelError(f"symbolic link in archive: {info.filename!r}")
        total += info.file_size
        if total > MAX_UNPACKED_BYTES:
            raise ModelError("archive unpacks to more than the allowed size")
        out.append(info)
    return out


def safe_extract(zip_path: Path, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for info in safe_members(zf):
            target = (dest / info.filename.replace("\\", "/")).resolve()
            if dest != target and dest not in target.parents:
                raise ModelError(f"unsafe path in archive: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)


def _find_model_root(folder: Path) -> Path:
    if is_model_dir(folder):
        return folder
    for child in folder.iterdir():
        if child.is_dir() and is_model_dir(child):
            return child
    raise ModelError("archive does not contain a Vosk model")


def install_zip(zip_path: Path, name: str, expected_sha256: str | None = None) -> Path:
    """Verify ``zip_path`` and unpack it to ``models_dir()/name`` atomically."""
    check_name(name)
    expected = expected_sha256 or PINNED_SHA256.get(name)
    if expected:
        actual = sha256_file(zip_path)
        if actual.lower() != expected.lower():
            raise ModelError(f"checksum mismatch for {name}: got {actual}, expected {expected}")
    else:
        log.warning("model %s has no pinned checksum; integrity relies on HTTPS only", name)

    final = model_path(name)
    final.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{name}-", dir=final.parent))
    try:
        safe_extract(zip_path, tmp)
        root = _find_model_root(tmp)
        if final.exists():
            if is_model_dir(final):
                return final          # someone else finished first
            shutil.rmtree(final)
        os.replace(root, final)
        return final
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# -- download ------------------------------------------------------------------

class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise ModelError(f"refusing non-HTTPS redirect to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_HttpsOnlyRedirect())


def download(url: str, dest: Path, progress: Callable[[float], None] | None = None,
             timeout: float = 30.0) -> None:
    if not url.lower().startswith("https://"):
        raise ModelError("model downloads must use HTTPS")
    req = urllib.request.Request(url, headers={"User-Agent": "ClaudeDive"})
    with _opener().open(req, timeout=timeout) as resp:
        if not resp.geturl().lower().startswith("https://"):
            raise ModelError("model download left HTTPS")
        size = int(resp.headers.get("Content-Length") or 0)
        if size > MAX_ZIP_BYTES:
            raise ModelError("model download is too large")
        done = 0
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_ZIP_BYTES:
                    raise ModelError("model download is too large")
                f.write(chunk)
                if progress and size:
                    _progress(progress, min(done / size, 1.0) * 0.95)


def _progress(cb: Callable[[float], None] | None, value: float) -> None:
    if cb is None:
        return
    try:
        cb(value)
    except Exception:
        log.exception("progress callback failed")


def ensure_model(name: str = DEFAULT_MODEL,
                 progress: Callable[[float], None] | None = None) -> Path:
    """Return the folder of model ``name``, downloading it first if needed.

    ``progress`` receives 0..1. Raises ModelError (or OSError) on failure.
    """
    path = model_path(name)
    if is_model_dir(path):
        _progress(progress, 1.0)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmpname = tempfile.mkstemp(prefix=f".{name}-", suffix=".zip.part", dir=path.parent)
    os.close(fd)
    tmpzip = Path(tmpname)
    try:
        log.info("downloading speech model %s", name)
        download(MODEL_BASE_URL + name + ".zip", tmpzip, progress)
        result = install_zip(tmpzip, name)
    finally:
        try:
            tmpzip.unlink()
        except OSError:
            pass
    _progress(progress, 1.0)
    return result
