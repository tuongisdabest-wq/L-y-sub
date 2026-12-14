"""Metadata, bản tóm tắt cho GitHub Actions (Job Summary) và outputs."""
from __future__ import annotations

import datetime as dt
import os

from .extract import TrackResult
from .probe import Track, format_duration
from .util import VERSION, human_size, lang_name

STATUS_TEXT = {
    "success": "✅ Thành công",
    "partial": "⚠️ Thành công một phần",
    "failed": "❌ Thất bại",
    "listed": "📋 Đã liệt kê track",
    "no_subtitles": "ℹ️ Video không có subtitle",
}
TRACK_STATUS = {"ok": "✅ đã trích xuất", "failed": "❌ lỗi", "skipped": "⏭️ bỏ qua",
                "not_selected": "— không chọn", "pending": "…"}

LIMITS_NOTE = (
    "**Giới hạn của GitHub Actions:** runner miễn phí có ~14 GB ổ đĩa trống, job tối đa 6 giờ "
    "(workflow này đặt 45 phút); Artifact bị xoá sau số ngày đã chọn (tối đa 90 ngày theo cấu hình repo); "
    "Release asset ≤ 2 GiB/file, file đẩy trực tiếp lên repo ≤ 100 MB. Actions không phải nơi lưu video lâu dài."
)


def md(text: str) -> str:
    return (str(text).replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")
            .replace("`", "'").replace("\n", " ").replace("\r", " "))


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def track_to_dict(r: TrackResult) -> dict:
    t = r.track
    return {
        "number": t.number, "stream_index": t.stream_index, "mkv_track_id": t.mkv_id,
        "language": t.language, "language_name": lang_name(t.language),
        "codec_name": t.codec_name, "codec_id": t.codec_id, "format": t.label,
        "kind": t.kind, "title": t.title, "default": t.default, "forced": t.forced,
        "hearing_impaired": t.hearing_impaired,
        "selected": r.selected, "status": r.status, "backend": r.backend,
        "files": r.files, "converted_from": r.converted_from,
        "warnings": r.warnings, "error": r.error,
    }


def build_metadata(video: dict, source: dict, request: dict, results: list[TrackResult],
                   warnings: list[str]) -> dict:
    return {
        "tool": {"name": "mkv-subtitle-extractor", "version": VERSION},
        "generated_at": now_iso(),
        "video": video,
        "source": source,
        "request": request,
        "tracks": [track_to_dict(r) for r in results],
        "warnings": warnings,
        "notes": ["PGS (.sup) và VobSub (.idx/.sub) là phụ đề dạng ảnh: chỉ trích xuất dữ liệu ảnh, "
                  "chưa chuyển thành văn bản (không OCR)."],
    }


def track_lines(tracks: list[Track]) -> str:
    return "\n".join(t.describe() for t in tracks)


def render_summary(ctx: dict) -> str:
    out = [f"## 🎬 MKV Subtitle Extractor — {STATUS_TEXT.get(ctx['status'], ctx['status'])}", ""]
    if ctx.get("error"):
        out += [f"> **Lỗi:** {md(ctx['error'])}", ""]
    video = ctx.get("video") or {}
    if video:
        out += [f"- **Video:** `{md(video.get('name', ''))}`",
                f"- **Thời lượng:** {format_duration(video.get('duration_seconds'))}"]
        if ctx.get("source_size") is not None:
            out.append(f"- **Dung lượng đầu vào:** {human_size(ctx['source_size'])}")
        out.append(f"- **Nguồn:** {md(ctx.get('source_ref', ''))}")
        out.append("")
    results: list[TrackResult] = ctx.get("results") or []
    tracks: list[Track] = ctx.get("tracks") or []
    if results:
        out += ["### Subtitle track", "",
                "| Track | Ngôn ngữ | Codec | Tên | Cờ | Trạng thái |", "|---|---|---|---|---|---|"]
        for r in results:
            t = r.track
            flags = ", ".join(n for n, v in (("default", t.default), ("forced", t.forced)) if v) or "—"
            st = TRACK_STATUS.get(r.status, r.status)
            if r.error:
                st += f": {md(r.error)[:200]}"
            out.append(f"| {t.number} | {md(lang_name(t.language))} | {t.label} | {md(t.title) or '—'} | {flags} | {st} |")
        out.append("")
        done = [(r, f) for r in results if r.status == "ok" for f in r.files]
        if done:
            out += ["### File đã trích xuất", "", "| File | Kích thước | Backend |", "|---|---|---|"]
            for r, f in done:
                out.append(f"| `{md(f['name'])}` | {human_size(f['size_bytes'])} | {r.backend} |")
            out.append("")
        if ctx.get("zip_name"):
            out += [f"📦 **ZIP:** `{md(ctx['zip_name'])}` — {human_size(ctx['zip_size'])} "
                    f"(tải từ mục **Artifacts** ở cuối trang này)", ""]
    elif tracks:
        out += ["### Subtitle track tìm thấy", "",
                "| Track | Ngôn ngữ | Codec | Tên | Cờ |", "|---|---|---|---|---|"]
        for t in tracks:
            flags = ", ".join(n for n, v in (("default", t.default), ("forced", t.forced)) if v) or "—"
            out.append(f"| {t.number} | {md(lang_name(t.language))} | {t.label}"
                       f"{' (ảnh)' if t.kind == 'bitmap' else ''} | {md(t.title) or '—'} | {flags} |")
        out += ["", "👉 Chạy lại workflow với `mode = extract` và điền `tracks` (vd `0,2` hoặc `all`).", ""]
    if ctx.get("warnings") or any(r.warnings for r in results):
        out += ["### Cảnh báo", ""]
        out += [f"- {md(w)}" for w in ctx.get("warnings", [])]
        for r in results:
            out += [f"- Track {r.track.number}: {md(w)}" for w in r.warnings]
        out.append("")
    out += [f"_Thời gian xử lý: {ctx.get('elapsed', 0):.1f}s_", "", LIMITS_NOTE, ""]
    return "\n".join(out)


def append_job_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(markdown + "\n")


def set_outputs(values: dict) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        for k, v in values.items():
            f.write(f"{k}={str(v).replace(chr(10), ' ')}\n")
