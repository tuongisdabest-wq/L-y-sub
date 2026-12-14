"""Tiện ích dùng chung: lỗi, chạy lệnh có timeout, chuẩn hoá tên, parse lựa chọn track."""
from __future__ import annotations

import re
import subprocess
import unicodedata
from urllib.parse import urlsplit

VERSION = "1.0.0"

# Mã thoát (exit code) của CLI
EXIT_OK = 0
EXIT_FAILED = 1          # lỗi xử lý / tất cả track thất bại
EXIT_BAD_INPUT = 2       # file đầu vào sai / hỏng / quá lớn
EXIT_NO_SUBS = 3         # video không có subtitle track
EXIT_BAD_SELECTION = 4   # lựa chọn track không hợp lệ
EXIT_TIMEOUT = 5         # quá thời gian


class ExtractorError(Exception):
    """Lỗi có chủ đích, kèm mã thoát và thông điệp thân thiện."""

    def __init__(self, message: str, code: int = EXIT_FAILED):
        super().__init__(message)
        self.code = code


LANG_NAMES = {
    "jpn": "Japanese", "eng": "English", "vie": "Vietnamese", "kor": "Korean",
    "chi": "Chinese", "zho": "Chinese", "cmn": "Chinese", "yue": "Cantonese",
    "fre": "French", "fra": "French", "ger": "German", "deu": "German",
    "spa": "Spanish", "por": "Portuguese", "ita": "Italian", "rus": "Russian",
    "tha": "Thai", "ind": "Indonesian", "may": "Malay", "msa": "Malay",
    "ara": "Arabic", "hin": "Hindi", "tur": "Turkish", "pol": "Polish",
    "dut": "Dutch", "nld": "Dutch", "swe": "Swedish", "nor": "Norwegian",
    "dan": "Danish", "fin": "Finnish", "cze": "Czech", "ces": "Czech",
    "heb": "Hebrew", "ukr": "Ukrainian", "gre": "Greek", "ell": "Greek",
    "fil": "Filipino", "und": "Undetermined", "mul": "Multiple",
}


def lang_name(code: str) -> str:
    return LANG_NAMES.get(code, code.upper() if code else "Undetermined")


def normalize_lang(code: str | None) -> str:
    code = re.sub(r"[^a-z0-9]", "", (code or "").lower())[:8]
    return code or "und"


def human_size(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"  # pragma: no cover


def sanitize_name(name: str, fallback: str = "video", max_len: int = 60) -> str:
    """Tên an toàn cho file/thư mục (giữ chữ Unicode, loại bỏ ký tự nguy hiểm)."""
    name = unicodedata.normalize("NFC", name or "")
    name = re.sub(r"[^\w.\-]+", "_", name, flags=re.UNICODE)
    name = re.sub(r"_+", "_", name).strip("._-")
    name = name[:max_len].strip("._-")
    return name or fallback


def redact_url(url: str) -> str:
    """Bỏ query/fragment/userinfo để không lộ token trong log."""
    p = urlsplit(url)
    host = p.hostname or ""
    if p.port:
        host += f":{p.port}"
    return f"{p.scheme}://{host}{p.path}"


def run_cmd(cmd: list[str], timeout: int, label: str, ok_codes: tuple[int, ...] = (0,)):
    """Chạy lệnh (không qua shell) có timeout; lỗi → ExtractorError."""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, errors="replace",
            timeout=timeout, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        raise ExtractorError(f"{label}: quá thời gian cho phép ({timeout}s).", EXIT_TIMEOUT)
    except FileNotFoundError:
        raise ExtractorError(f"{label}: không tìm thấy lệnh '{cmd[0]}'.", EXIT_FAILED)
    if proc.returncode not in ok_codes:
        tail = (proc.stderr or proc.stdout or "").strip()[-800:]
        raise ExtractorError(f"{label} thất bại (mã {proc.returncode}): {tail}", EXIT_FAILED)
    return proc


def parse_track_selection(spec: str | None, available: list[int]) -> list[int]:
    """'all' | '0,2' | '0-2,4' → danh sách số track (đã sắp xếp, không trùng)."""
    spec = (spec or "").strip().lower()
    if spec in ("", "all", "*", "tất cả", "tat ca"):
        return list(available)
    chosen: set[int] = set()
    for tok in re.split(r"[,\s;]+", spec):
        if not tok:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", tok)
        if not m:
            raise ExtractorError(
                f"Lựa chọn track không hợp lệ: '{tok}'. Dùng 'all', '0,2' hoặc '0-2'.",
                EXIT_BAD_SELECTION,
            )
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) is not None else a
        if b < a:
            raise ExtractorError(f"Khoảng track không hợp lệ: '{tok}'.", EXIT_BAD_SELECTION)
        chosen.update(range(a, b + 1))
    missing = sorted(chosen - set(available))
    if missing:
        have = ", ".join(map(str, available)) or "(không có)"
        raise ExtractorError(
            f"Track {', '.join(map(str, missing))} không tồn tại. Các track có sẵn: {have}.",
            EXIT_BAD_SELECTION,
        )
    return sorted(chosen)
