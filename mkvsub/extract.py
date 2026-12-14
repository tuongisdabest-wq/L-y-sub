"""Trích xuất subtitle: một lượt đọc video duy nhất, không encode lại, chỉ chạm vào subtitle stream.

Luồng:
  1. mkvextract (ưu tiên, giữ nguyên bản gốc 100%) trích TẤT CẢ track đã chọn trong MỘT lệnh = một lượt đọc file.
     Nếu mkvextract không có / lỗi → ffmpeg (-c:s copy), cũng chỉ MỘT lệnh cho mọi track.
     VobSub (.idx/.sub) chỉ làm được bằng mkvextract.
  2. Nếu người dùng yêu cầu đổi định dạng: chuyển file .srt/.ass/.vtt nhỏ đã trích (không đọc lại video).
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .probe import Track
from .util import ExtractorError, run_cmd

TARGET_FORMATS = {"srt": "srt", "ass": "ass", "vtt": "webvtt"}              # đuôi -> muxer/encoder ffmpeg
FFMPEG_MUXER = {"srt": "srt", "ass": "ass", "ssa": "ass", "vtt": "webvtt", "sup": "sup"}
FFMPEG_BASE = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n"]  # -n: không ghi đè


@dataclass
class TrackResult:
    track: Track
    selected: bool = False
    status: str = "not_selected"   # not_selected | pending | extracted | ok | failed | skipped
    backend: str | None = None
    files: list = field(default_factory=list)       # [{"name":..., "size_bytes":...}]
    converted_from: str | None = None
    warnings: list = field(default_factory=list)
    error: str | None = None
    raw: list = field(default_factory=list)         # đường dẫn tạm (nội bộ)


def base_name(t: Track) -> str:
    return f"track_{t.number}_{t.language}"


def is_vobsub(t: Track) -> bool:
    return t.codec_name == "dvd_subtitle"


def native_names(t: Track) -> list[str]:
    b = base_name(t)
    return [f"{b}.idx", f"{b}.sub"] if is_vobsub(t) else [f"{b}.{t.ext}"]


def _fail(r: TrackResult, msg: str) -> None:
    r.status, r.error = "failed", msg


def _extract_with_mkvextract(input_path: Path, group: list[TrackResult], raw_dir: Path, timeout: int) -> None:
    cmd = ["mkvextract", str(input_path), "tracks"]
    for r in group:
        cmd.append(f"{r.track.mkv_id}:{raw_dir / native_names(r.track)[0]}")
    proc = run_cmd(cmd, timeout, "mkvextract", ok_codes=(0, 1))  # 1 = có cảnh báo
    warns = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.lower().startswith("warning")]
    for r in group:
        r.backend = "mkvextract"
        r.warnings.extend(warns[:3])


def _extract_with_ffmpeg(input_path: Path, group: list[TrackResult], raw_dir: Path, timeout: int) -> None:
    cmd = FFMPEG_BASE + ["-i", str(input_path)]
    for r in group:
        t = r.track
        cmd += ["-map", f"0:{t.stream_index}", "-c:s", "copy", "-f", FFMPEG_MUXER[t.ext],
                str(raw_dir / native_names(t)[0])]
    run_cmd(cmd, timeout, "ffmpeg")
    for r in group:
        r.backend = "ffmpeg"


def extract_native(input_path: Path, results: list[TrackResult], raw_dir: Path,
                   backend: str, timeout: int, warnings: list[str]) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    pending = [r for r in results if r.status == "pending"]
    have_mkvextract = shutil.which("mkvextract") is not None
    if backend in ("auto", "mkvextract") and not have_mkvextract:
        warnings.append("Không có mkvextract" + (" - chuyển sang ffmpeg." if backend == "auto" else "."))

    mk_group: list[TrackResult] = []
    ff_group: list[TrackResult] = []
    for r in pending:
        if backend != "ffmpeg" and have_mkvextract and r.track.mkv_id is not None:
            mk_group.append(r)
        else:
            ff_group.append(r)

    if backend == "mkvextract":
        for r in ff_group:
            _fail(r, "backend=mkvextract nhưng thiếu mkvextract/mkvmerge hoặc không xác định được track ID.")
        ff_group = []

    if mk_group:
        try:
            _extract_with_mkvextract(input_path, mk_group, raw_dir, timeout)
        except ExtractorError as e:
            if backend == "auto":
                warnings.append(f"mkvextract lỗi, chuyển sang ffmpeg: {e}")
                ff_group.extend(mk_group)
            else:
                for r in mk_group:
                    _fail(r, str(e))

    runnable = []
    for r in ff_group:
        if is_vobsub(r.track):
            _fail(r, "VobSub (.idx/.sub) cần mkvextract + mkvmerge; ffmpeg không ghi được định dạng này.")
        else:
            runnable.append(r)
    if runnable:
        # Dọn file dở dang do lần mkvextract thất bại trước đó (tránh -n bị chặn)
        for r in runnable:
            for n in native_names(r.track):
                (raw_dir / n).unlink(missing_ok=True)
        try:
            _extract_with_ffmpeg(input_path, runnable, raw_dir, timeout)
        except ExtractorError as e:
            for r in runnable:
                _fail(r, str(e))

    # Kiểm tra từng file đầu ra
    for r in pending:
        if r.status == "failed":
            continue
        paths = [raw_dir / n for n in native_names(r.track)]
        bad = [p.name for p in paths if not p.is_file() or p.stat().st_size == 0]
        if bad:
            _fail(r, f"Không tạo được file đầu ra hợp lệ: {', '.join(bad)}")
            continue
        if r.track.ext == "sup" and paths[0].read_bytes()[:2] != b"PG":
            r.warnings.append("File .sup không bắt đầu bằng 'PG' - có thể không phải PGS hợp lệ.")
        r.raw = paths
        r.status = "extracted"


def convert_text(src: Path, dest: Path, target_ext: str, timeout: int) -> None:
    fmt = TARGET_FORMATS[target_ext]
    run_cmd(FFMPEG_BASE + ["-i", str(src), "-map", "0:s:0", "-c:s", fmt, "-f", fmt, str(dest)],
            timeout, "ffmpeg (chuyển đổi)")
    if not dest.is_file() or dest.stat().st_size == 0:
        dest.unlink(missing_ok=True)
        raise ExtractorError("Chuyển đổi tạo file rỗng.")


def _place(src: Path, dest: Path) -> None:
    if dest.exists():
        raise ExtractorError(f"Từ chối ghi đè file có sẵn: {dest.name}")
    shutil.move(str(src), str(dest))


def finalize(results: list[TrackResult], out_dir: Path, out_format: str, timeout: int) -> None:
    """Đưa file vào thư mục kết quả; chuyển đổi nếu được yêu cầu và codec hỗ trợ."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for r in results:
        if r.status != "extracted":
            continue
        t = r.track
        try:
            if out_format != "original" and t.kind == "bitmap":
                r.warnings.append(
                    f"{t.label} là phụ đề dạng ảnh - không chuyển được sang {out_format.upper()} "
                    "(giữ nguyên dữ liệu ảnh gốc, chưa OCR).")
            if out_format != "original" and t.kind == "text" and t.ext != out_format:
                dest = out_dir / f"{base_name(t)}.{out_format}"
                if dest.exists():
                    raise ExtractorError(f"Từ chối ghi đè file có sẵn: {dest.name}")
                try:
                    convert_text(r.raw[0], dest, out_format, timeout)
                    r.converted_from = t.label
                    r.files = [dest]
                    if t.kind == "text" and t.ext in ("ass", "ssa") and out_format in ("srt", "vtt"):
                        r.warnings.append(
                            f"Chuyển {t.label} → {out_format.upper()} làm mất styling "
                            "(font, màu, vị trí, hiệu ứng). Bản gốc không nằm trong ZIP.")
                    elif out_format == "ass":
                        r.warnings.append(f"Chuyển {t.label} → ASS dùng style mặc định (không có styling gốc).")
                except ExtractorError as e:
                    r.warnings.append(f"Chuyển đổi sang {out_format.upper()} thất bại, giữ bản gốc: {e}")
                    r.files = []
            if not r.files:
                r.files = []
                for src in r.raw:
                    dest = out_dir / src.name
                    _place(src, dest)
                    r.files.append(dest)
            r.files = [{"name": p.name, "size_bytes": p.stat().st_size} for p in r.files]
            r.status = "ok"
        except ExtractorError as e:
            _fail(r, str(e))


def run_extraction(input_path: Path, tracks: list[Track], selected: list[int], raw_dir: Path,
                   out_dir: Path, backend: str, out_format: str, timeout: int,
                   warnings: list[str]) -> list[TrackResult]:
    results = [TrackResult(track=t, selected=t.number in selected) for t in tracks]
    for r in results:
        if not r.selected:
            continue
        if not r.track.supported:
            r.status = "skipped"
            r.error = f"Codec '{r.track.codec_name}' chưa được hỗ trợ trích xuất."
        else:
            r.status = "pending"
            r.warnings.extend(r.track.warnings)
    if any(r.status == "pending" for r in results):
        extract_native(input_path, results, raw_dir, backend, timeout, warnings)
        finalize(results, out_dir, out_format, timeout)
    return results
