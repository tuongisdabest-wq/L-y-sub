"""Lấy video đầu vào. Ba nguồn được hỗ trợ (GitHub Actions KHÔNG nhận file đính kèm trực tiếp):

  1. Đường dẫn trong repository      videos/movie.mkv           (file ≤ 100 MB, hoặc Git LFS)
  2. GitHub Release asset            release:TAG/movie.mkv      (≤ 2 GiB / file)
  3. Link HTTPS trực tiếp            https://host/path/movie.mkv (Drive/Dropbox/S3/... dạng direct link)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

from .util import (EXIT_BAD_INPUT, EXIT_TIMEOUT, ExtractorError, human_size,
                   redact_url, run_cmd)

CHUNK = 1024 * 1024
LFS_PREFIX = b"version https://git-lfs"


@dataclass
class Source:
    origin: str               # "url" | "release" | "repo"
    display_name: str         # tên file gốc (dùng để đặt tên thư mục kết quả)
    path: Path | None         # file cục bộ (None nếu chỉ ffprobe trực tiếp qua URL)
    url: str | None = None    # URL gốc (chỉ dùng khi path is None)
    log_ref: str = ""         # chuỗi an toàn để in log (đã ẩn token)
    downloaded: bool = False  # True nếu file nằm trong workdir và sẽ bị xoá khi dọn dẹp


def classify_source(source: str) -> tuple[str, str]:
    s = (source or "").strip()
    if not s:
        raise ExtractorError("Chưa nhập nguồn video (source).", EXIT_BAD_INPUT)
    low = s.lower()
    if low.startswith("https://") or low.startswith("http://"):
        return "url", s
    if low.startswith("release:"):
        return "release", s[len("release:"):].strip()
    return "repo", s


def _safe_repo_rel(path: str) -> str:
    raw = path.strip().replace("\\", "/")
    if raw.startswith("/"):
        raise ExtractorError("Đường dẫn trong repo phải là đường dẫn tương đối.", EXIT_BAD_INPUT)
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or ".." in parts or parts[0].startswith("-"):
        raise ExtractorError("Đường dẫn trong repo không hợp lệ.", EXIT_BAD_INPUT)
    if ".git" in parts:
        raise ExtractorError("Không được trỏ vào thư mục .git.", EXIT_BAD_INPUT)
    return "/".join(parts)


def normalize_share_url(url: str) -> tuple[str, str | None]:
    """Đổi link chia sẻ (Google Drive, Dropbox) thành link tải trực tiếp. Trả (url, tên_dịch_vụ|None)."""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if host in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        if "/folders/" in p.path:
            raise ExtractorError(
                "Đây là link THƯ MỤC Google Drive. Hãy mở riêng file .mkv → Chia sẻ → copy link của file.",
                EXIT_BAD_INPUT)
        m = re.search(r"/file/d/([A-Za-z0-9_-]+)", p.path)
        fid = m.group(1) if m else (parse_qs(p.query).get("id") or [""])[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,}", fid or ""):
            raise ExtractorError(
                "Không đọc được ID file trong link Google Drive. Dùng dạng "
                "https://drive.google.com/file/d/<ID>/view", EXIT_BAD_INPUT)
        return (f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t",
                "Google Drive")
    if host == "dropbox.com" or host.endswith(".dropbox.com"):
        return urlunsplit((p.scheme, p.netloc, p.path, "dl=1", "")), "Dropbox"
    return url, None


def _url_display_name(url: str) -> str:
    name = unquote(Path(urlsplit(url).path).name)
    return name or "video.mkv"


def download_url(url: str, dest: Path, max_bytes: int, timeout: int, allow_http: bool = False,
                 info: dict | None = None) -> int:
    """Tải 1 lần, streaming, có giới hạn dung lượng + timeout. Trả số byte đã tải."""
    parts = urlsplit(url)
    if parts.scheme != "https" and not (allow_http and parts.scheme == "http"):
        raise ExtractorError("Chỉ chấp nhận link HTTPS.", EXIT_BAD_INPUT)
    req = urllib.request.Request(url, headers={"User-Agent": "mkv-subtitle-extractor/1.0"})
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    for attempt in range(1, 4):
        written = 0
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                if resp.headers.get_content_type() == "text/html":
                    raise ExtractorError(
                        "Server trả về một trang web chứ không phải file video. Với Google Drive/Dropbox: "
                        "đặt chia sẻ 'Bất kỳ ai có đường liên kết' (Anyone with the link) rồi thử lại; "
                        "file bị Drive khóa vì quá nhiều lượt tải cũng cho kết quả này.", EXIT_BAD_INPUT)
                if info is not None:
                    info["filename"] = resp.headers.get_filename()
                length = resp.headers.get("Content-Length")
                if length and length.isdigit() and int(length) > max_bytes:
                    raise ExtractorError(
                        f"File quá lớn: {human_size(int(length))} > giới hạn {human_size(max_bytes)}.",
                        EXIT_BAD_INPUT)
                if length and length.isdigit():
                    free = shutil.disk_usage(dest.parent).free
                    if int(length) > free - 256 * CHUNK:
                        raise ExtractorError(
                            f"Không đủ dung lượng ổ đĩa runner: cần {human_size(int(length))}, "
                            f"còn {human_size(free)}.", EXIT_BAD_INPUT)
                part = dest.with_suffix(dest.suffix + ".part")
                next_log = 256 * CHUNK
                with part.open("wb") as out:
                    while True:
                        if time.monotonic() > deadline:
                            raise ExtractorError(f"Tải file quá {timeout}s.", EXIT_TIMEOUT)
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > max_bytes:
                            raise ExtractorError(
                                f"File vượt giới hạn {human_size(max_bytes)} khi đang tải.", EXIT_BAD_INPUT)
                        out.write(chunk)
                        if written >= next_log:
                            print(f"  ... đã tải {human_size(written)}", flush=True)
                            next_log += 256 * CHUNK
                if length and length.isdigit() and written != int(length):
                    raise urllib.error.URLError(f"tải thiếu ({written}/{length} byte)")
                part.replace(dest)
                return written
        except ExtractorError:
            dest.with_suffix(dest.suffix + ".part").unlink(missing_ok=True)
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            last_err = e
            dest.with_suffix(dest.suffix + ".part").unlink(missing_ok=True)
            if isinstance(e, urllib.error.HTTPError) and e.code in (400, 401, 403, 404, 410):
                raise ExtractorError(f"Server từ chối/không có file (HTTP {e.code}).", EXIT_BAD_INPUT)
            if attempt < 3 and time.monotonic() < deadline:
                time.sleep(2 * attempt)
    raise ExtractorError(f"Không tải được file sau 3 lần thử: {last_err}", EXIT_BAD_INPUT)


def _fetch_release(spec: str, workdir: Path, max_bytes: int, timeout: int) -> Source:
    if "/" not in spec:
        raise ExtractorError("Cú pháp release: 'release:TAG/tên_file.mkv'.", EXIT_BAD_INPUT)
    tag, asset = spec.rsplit("/", 1)
    tag, asset = tag.strip(), asset.strip()
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not repo or not tag or not asset:
        raise ExtractorError("Thiếu GITHUB_REPOSITORY/tag/tên asset để tải release.", EXIT_BAD_INPUT)
    if tag.startswith("-") or asset.startswith("-"):
        raise ExtractorError("Tag/asset không hợp lệ.", EXIT_BAD_INPUT)
    proc = run_cmd(["gh", "release", "view", tag, "--repo", repo, "--json", "assets"],
                   120, "gh release view")
    assets = json.loads(proc.stdout).get("assets", [])
    match = next((a for a in assets if a.get("name") == asset), None)
    if not match:
        names = ", ".join(a.get("name", "?") for a in assets) or "(release không có asset)"
        raise ExtractorError(f"Không thấy asset '{asset}' trong release '{tag}'. Có: {names}", EXIT_BAD_INPUT)
    if int(match.get("size", 0)) > max_bytes:
        raise ExtractorError(
            f"Asset quá lớn: {human_size(match['size'])} > giới hạn {human_size(max_bytes)}.", EXIT_BAD_INPUT)
    dl = workdir / "download"
    dl.mkdir(parents=True, exist_ok=True)
    print(f"Đang tải release asset {tag}/{asset} ({human_size(match.get('size', 0))})...", flush=True)
    run_cmd(["gh", "release", "download", tag, "--repo", repo, "--pattern", asset,
             "--dir", str(dl)], timeout, "gh release download")
    path = dl / asset
    if not path.is_file():
        raise ExtractorError("Tải release asset xong nhưng không thấy file.", EXIT_BAD_INPUT)
    return Source("release", asset, path, log_ref=f"release:{tag}/{asset}", downloaded=True)


def _fetch_repo_path(rel_in: str, timeout: int) -> Source:
    rel = _safe_repo_rel(rel_in)
    root = Path(os.environ.get("GITHUB_WORKSPACE") or os.getcwd()).resolve()
    path = (root / rel)

    def pointer_or_missing() -> bool:
        if not path.is_file():
            return True
        with path.open("rb") as f:
            return f.read(64).startswith(LFS_PREFIX)

    if not path.exists():  # checkout dạng sparse: thêm đúng file cần dùng
        cfg = run_cmd(["git", "-C", str(root), "config", "--get", "core.sparseCheckout"], 30,
                      "git config", ok_codes=(0, 1)).stdout.strip()
        if cfg == "true":
            pat = "/" + re.sub(r"([*?\[\]\\!#])", r"\\\1", rel)
            run_cmd(["git", "-C", str(root), "sparse-checkout", "add", pat], timeout, "git sparse-checkout")
    if path.exists() and path.is_file() and path.open("rb").read(64).startswith(LFS_PREFIX):
        print("Phát hiện con trỏ Git LFS - đang pull đối tượng LFS...", flush=True)
        run_cmd(["git", "-C", str(root), "lfs", "install", "--local"], 60, "git lfs install")
        run_cmd(["git", "-C", str(root), "lfs", "pull", f"--include={rel}"], timeout, "git lfs pull")
    if pointer_or_missing():
        raise ExtractorError(f"Không thấy file '{rel}' trong repository (kiểm tra đường dẫn/nhánh).", EXIT_BAD_INPUT)
    real = path.resolve()
    try:
        real.relative_to(root)
    except ValueError:
        raise ExtractorError("Đường dẫn trỏ ra ngoài repository.", EXIT_BAD_INPUT)
    return Source("repo", Path(rel).name, real, log_ref=f"repo:{rel}")


def resolve_source(source: str, workdir: Path, max_bytes: int, timeout: int,
                   need_local: bool = True, allow_http: bool = False) -> Source:
    kind, value = classify_source(source)
    workdir.mkdir(parents=True, exist_ok=True)
    if kind == "repo":
        return _fetch_repo_path(value, timeout)
    if kind == "release":
        return _fetch_release(value, workdir, max_bytes, timeout)
    parts = urlsplit(value)
    if parts.scheme != "https" and not allow_http:
        raise ExtractorError("Chỉ chấp nhận link HTTPS.", EXIT_BAD_INPUT)
    value, service = normalize_share_url(value)
    name = _url_display_name(value) if service is None else "video.mkv"
    log_ref = redact_url(value) if service is None else f"{service} (link chia sẻ)"
    if not need_local and service is None:  # "list": ffprobe đọc thẳng qua HTTP, chỉ tải phần header
        return Source("url", name, None, url=value, log_ref=log_ref)
    # Link Drive/Dropbox cần tải về hẳn (có chuyển hướng/cookie nên ffprobe không đọc trực tiếp được)
    dest = workdir / "download" / "input.mkv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"Đang tải {log_ref} ...", flush=True)
    meta: dict = {}
    size = download_url(value, dest, max_bytes, timeout, allow_http=allow_http, info=meta)
    if meta.get("filename"):
        name = Path(meta["filename"]).name or name
    print(f"Đã tải {human_size(size)}.", flush=True)
    return Source("url", name, dest, log_ref=log_ref, downloaded=True)
