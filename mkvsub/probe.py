"""Kiểm tra file đầu vào và phân tích subtitle track bằng ffprobe (+ mkvmerge để lấy track ID)."""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .util import (EXIT_BAD_INPUT, ExtractorError, human_size, lang_name,
                   normalize_lang, run_cmd)

EBML_MAGIC = b"\x1a\x45\xdf\xa3"  # mọi file Matroska/WebM đều bắt đầu bằng EBML header


@dataclass(frozen=True)
class CodecInfo:
    label: str           # tên hiển thị
    ext: str             # đuôi file khi trích xuất nguyên bản
    kind: str            # "text" (chuyển đổi được) | "bitmap" (chỉ ảnh)
    mkv_ids: tuple       # codec ID của Matroska tương ứng (để đối chiếu mkvmerge)


# Khoá = codec_name của ffprobe
CODECS: dict[str, CodecInfo] = {
    "subrip": CodecInfo("SRT", "srt", "text", ("S_TEXT/UTF8", "S_TEXT/ASCII")),
    "srt": CodecInfo("SRT", "srt", "text", ("S_TEXT/UTF8", "S_TEXT/ASCII")),
    "ass": CodecInfo("ASS", "ass", "text", ("S_TEXT/ASS", "S_TEXT/SSA", "S_ASS", "S_SSA")),
    "ssa": CodecInfo("SSA", "ssa", "text", ("S_TEXT/SSA", "S_SSA", "S_TEXT/ASS", "S_ASS")),
    "webvtt": CodecInfo("WebVTT", "vtt", "text", ("S_TEXT/WEBVTT", "D_WEBVTT/SUBTITLES",
                                                  "D_WEBVTT/CAPTIONS", "D_WEBVTT/DESCRIPTIONS",
                                                  "D_WEBVTT/METADATA")),
    "hdmv_pgs_subtitle": CodecInfo("PGS", "sup", "bitmap", ("S_HDMV/PGS",)),
    "dvd_subtitle": CodecInfo("VobSub", "idx", "bitmap", ("S_VOBSUB",)),
}
SSA_CODEC_IDS = ("S_TEXT/SSA", "S_SSA")  # ffprobe báo "ass" cho cả SSA; mkvmerge phân biệt được


@dataclass
class Track:
    number: int                    # số thứ tự trong các subtitle track (0,1,2...) - số người dùng chọn
    stream_index: int              # chỉ số stream của ffprobe
    mkv_id: int | None             # track ID của mkvextract (None nếu không có mkvmerge)
    codec_name: str
    codec_id: str | None
    label: str                     # ASS / SRT / PGS ...
    ext: str                       # đuôi file nguyên bản
    kind: str                      # text | bitmap | unsupported
    language: str                  # mã 3 ký tự, vd jpn
    title: str
    default: bool
    forced: bool
    hearing_impaired: bool
    warnings: list = field(default_factory=list)

    @property
    def supported(self) -> bool:
        return self.kind != "unsupported"

    def describe(self) -> str:
        s = f"Track {self.number}: {lang_name(self.language)} — {self.label}"
        if self.title:
            s += f' · "{self.title}"'
        flags = [n for n, v in (("default", self.default), ("forced", self.forced),
                                ("SDH", self.hearing_impaired)) if v]
        if flags:
            s += " [" + ", ".join(flags) + "]"
        if self.kind == "bitmap":
            s += " (ảnh)"
        elif self.kind == "unsupported":
            s += " (không hỗ trợ)"
        return s


def validate_input_file(path, max_bytes: int) -> int:
    """Kiểm tra file cục bộ: tồn tại, không rỗng, không quá lớn, đúng header Matroska."""
    p = Path(path)
    if not p.exists():
        raise ExtractorError(f"Không tìm thấy file đầu vào: {p.name}", EXIT_BAD_INPUT)
    if not p.is_file():
        raise ExtractorError(f"Đường dẫn không phải file: {p.name}", EXIT_BAD_INPUT)
    size = p.stat().st_size
    if size == 0:
        raise ExtractorError("File đầu vào rỗng (0 byte).", EXIT_BAD_INPUT)
    if size > max_bytes:
        raise ExtractorError(
            f"File quá lớn: {human_size(size)} > giới hạn {human_size(max_bytes)}.", EXIT_BAD_INPUT)
    try:
        with p.open("rb") as f:
            head = f.read(64)
    except OSError as e:
        raise ExtractorError(f"Không đọc được file: {e}", EXIT_BAD_INPUT)
    if head.startswith(b"version https://git-lfs"):
        raise ExtractorError("File là con trỏ Git LFS chưa được tải về (chưa pull LFS).", EXIT_BAD_INPUT)
    if head[:4] != EBML_MAGIC:
        raise ExtractorError(
            "File không phải Matroska/MKV (sai EBML header) - có thể bị hỏng hoặc sai định dạng.",
            EXIT_BAD_INPUT)
    return size


def ffprobe_json(target: str, timeout: int) -> dict:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
           "-select_streams", "s"]
    if target.startswith(("http://", "https://")):
        cmd += ["-protocol_whitelist", "http,https,tcp,tls,crypto"]
    else:
        cmd += ["-protocol_whitelist", "file"]
    cmd.append(target)
    try:
        proc = run_cmd(cmd, timeout, "ffprobe")
    except ExtractorError as e:
        if "quá thời gian" in str(e):
            raise
        raise ExtractorError(f"Không đọc được video (file lỗi?). {e}", EXIT_BAD_INPUT)
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        raise ExtractorError("ffprobe trả về dữ liệu không hợp lệ.", EXIT_BAD_INPUT)
    if "format" not in data:
        raise ExtractorError("ffprobe không nhận diện được container của file.", EXIT_BAD_INPUT)
    return data


def mkvmerge_json(path: str, timeout: int) -> dict | None:
    """Lấy danh sách track của mkvmerge. Trả None nếu mkvmerge không có."""
    if shutil.which("mkvmerge") is None:
        return None
    proc = run_cmd(["mkvmerge", "-J", path], timeout, "mkvmerge", ok_codes=(0, 1))
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ExtractorError("mkvmerge trả về JSON không hợp lệ.")


def collect_tracks(ff: dict, mkv: dict | None) -> tuple[list[Track], list[str]]:
    """Gộp thông tin ffprobe (nguồn chính) + mkvmerge (track ID, codec ID). Trả (tracks, warnings)."""
    warnings: list[str] = []
    ff_subs = [s for s in ff.get("streams", []) if s.get("codec_type") == "subtitle"]
    mk_subs: list[dict] = []
    if mkv is not None:
        mk_subs = [t for t in mkv.get("tracks", []) if t.get("type") == "subtitles"]
        if len(mk_subs) != len(ff_subs):
            warnings.append(
                f"ffprobe thấy {len(ff_subs)} subtitle track nhưng mkvmerge thấy {len(mk_subs)}; "
                "bỏ qua ánh xạ mkvmerge, dùng ffmpeg.")
            mk_subs = []
    tracks: list[Track] = []
    for n, s in enumerate(ff_subs):
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        disp = s.get("disposition") or {}
        codec_name = s.get("codec_name", "unknown")
        info = CODECS.get(codec_name)
        mk = mk_subs[n] if mk_subs else None
        mk_props = (mk or {}).get("properties", {})
        codec_id = mk_props.get("codec_id")
        mkv_id = mk.get("id") if mk else None
        lang = tags.get("language")
        if (not lang or lang == "und") and mk_props.get("language") not in (None, "und"):
            lang = mk_props["language"]
        t_warn: list[str] = []
        if info and codec_id and codec_id not in info.mkv_ids:
            t_warn.append(f"codec_id mkvmerge ({codec_id}) không khớp ffprobe ({codec_name}); dùng ffmpeg.")
            mkv_id = None
        if info:
            label, ext, kind = info.label, info.ext, info.kind
            if codec_id in SSA_CODEC_IDS:
                label, ext = "SSA", "ssa"
        else:
            label, ext, kind = codec_name.upper(), "bin", "unsupported"
        tracks.append(Track(
            number=n, stream_index=int(s["index"]), mkv_id=mkv_id, codec_name=codec_name,
            codec_id=codec_id, label=label, ext=ext, kind=kind, language=normalize_lang(lang),
            title=(tags.get("title") or "").strip(),
            default=bool(disp.get("default")), forced=bool(disp.get("forced")),
            hearing_impaired=bool(disp.get("hearing_impaired")), warnings=t_warn))
    return tracks, warnings


def video_info(ff: dict, display_name: str) -> dict:
    fmt = ff.get("format", {})
    try:
        duration = round(float(fmt["duration"]), 3)
    except (KeyError, TypeError, ValueError):
        duration = None
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    return {"name": display_name, "title": tags.get("title"), "duration_seconds": duration,
            "container": fmt.get("format_name")}


def format_duration(seconds) -> str:
    if seconds is None:
        return "không rõ"
    s = int(round(seconds))
    return f"{s // 3600:d}:{s % 3600 // 60:02d}:{s % 60:02d}"
