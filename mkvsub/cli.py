"""CLI: python -m mkvsub run ... (mọi tham số có thể truyền qua biến môi trường MKVSUB_*)."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

from . import report
from .extract import run_extraction
from .fetch import resolve_source
from .package import make_zip, verify_zip, write_metadata
from .probe import (collect_tracks, ffprobe_json, mkvmerge_json, validate_input_file,
                    video_info)
from .util import (EXIT_BAD_INPUT, EXIT_FAILED, EXIT_NO_SUBS, EXIT_OK, VERSION,
                   ExtractorError, human_size, parse_track_selection, sanitize_name)


def _env(name: str, default: str) -> str:
    v = os.environ.get(f"MKVSUB_{name}")
    return v if v not in (None, "") else default


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="mkvsub", description="MKV Subtitle Extractor")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="Phân tích / trích xuất subtitle")
    r.add_argument("--source", default=_env("SOURCE", ""), help="đường dẫn repo | release:TAG/FILE | https://...")
    r.add_argument("--mode", choices=["extract", "list"], default=_env("MODE", "extract"))
    r.add_argument("--tracks", default=_env("TRACKS", "all"))
    r.add_argument("--format", dest="out_format", choices=["original", "srt", "ass", "vtt"],
                   default=_env("FORMAT", "original"))
    r.add_argument("--backend", choices=["auto", "mkvextract", "ffmpeg"], default=_env("BACKEND", "auto"))
    r.add_argument("--max-size-mb", type=int, default=int(_env("MAX_SIZE_MB", "4096")))
    r.add_argument("--timeout", type=int, default=int(_env("TIMEOUT", "1500")),
                   help="timeout (giây) cho mỗi lệnh ngoài / lần tải")
    r.add_argument("--workdir", default=_env("WORKDIR", "work"))
    r.add_argument("--outdir", default=_env("OUTDIR", "output"))
    r.add_argument("--allow-http", action="store_true", help=argparse.SUPPRESS)  # chỉ để test
    return ap


def _unique_folder(outdir: Path, stem: str) -> str:
    base = f"{stem}_subtitles"
    for i in range(1, 100):
        name = base if i == 1 else f"{base}_{i}"
        if not (outdir / name).exists() and not (outdir / f"{name}.zip").exists():
            return name
    raise ExtractorError("Thư mục output đã có quá nhiều kết quả trùng tên.")


def _pipeline(a, ctx: dict, workdir: Path, outdir: Path) -> int:
    max_bytes = a.max_size_mb * 1024 * 1024
    need_local = a.mode == "extract"

    print("::group::Lấy video đầu vào")
    src = resolve_source(a.source, workdir, max_bytes, a.timeout, need_local=need_local,
                         allow_http=a.allow_http)
    ctx["source_ref"] = src.log_ref
    if src.path is not None:
        ctx["source_size"] = validate_input_file(src.path, max_bytes)
        print(f"Đầu vào: {src.log_ref} ({human_size(ctx['source_size'])}) - hợp lệ (Matroska).")
    else:
        print(f"Chế độ list: ffprobe đọc trực tiếp qua HTTP (chỉ phần header): {src.log_ref}")
    print("::endgroup::")

    print("::group::Phân tích bằng ffprobe / mkvmerge")
    target = str(src.path) if src.path else src.url
    ff = ffprobe_json(target, a.timeout)
    mkv = None
    if src.path is not None:
        try:
            mkv = mkvmerge_json(str(src.path), a.timeout)
        except ExtractorError as e:
            ctx["warnings"].append(f"Không dùng được mkvmerge: {e}")
    tracks, warns = collect_tracks(ff, mkv)
    ctx["warnings"].extend(warns)
    ctx["video"] = video_info(ff, src.display_name)
    ctx["tracks"] = tracks
    print(f"Video: {src.display_name}")
    print(f"Thời lượng: {report.format_duration(ctx['video']['duration_seconds'])}")
    print(f"Số subtitle track: {len(tracks)}")
    for t in tracks:
        print(t.describe())
    print("::endgroup::")

    if not tracks:
        raise ExtractorError("Video không có subtitle track nào để trích xuất.", EXIT_NO_SUBS)
    if a.mode == "list":
        ctx["status"] = "listed"
        return EXIT_OK

    selected = parse_track_selection(a.tracks, [t.number for t in tracks])
    print(f"Track được chọn: {', '.join(map(str, selected))} | định dạng: {a.out_format} | backend: {a.backend}")

    stem = sanitize_name(Path(src.display_name).stem)
    folder = _unique_folder(outdir, f"{stem}")
    folder_path = outdir / folder
    print("::group::Trích xuất (một lượt đọc video, không encode lại)")
    t0 = time.time()
    results = run_extraction(src.path, tracks, selected, workdir / "raw", folder_path,
                             a.backend, a.out_format, a.timeout, ctx["warnings"])
    print(f"Xong trích xuất sau {time.time() - t0:.1f}s")
    print("::endgroup::")
    ctx["results"] = results

    ok = [r for r in results if r.status == "ok"]
    for r in results:
        for w in r.warnings:
            print(f"::warning::Track {r.track.number}: {w}")
        if r.status in ("failed", "skipped"):
            print(f"::error::Track {r.track.number} ({r.track.label}): {r.error}")
    if not ok:
        shutil.rmtree(folder_path, ignore_errors=True)
        ctx["status"] = "failed"
        raise ExtractorError("Không trích xuất được track nào. Xem bảng trạng thái bên trên.", EXIT_FAILED)

    metadata = report.build_metadata(
        ctx["video"],
        {"origin": src.origin, "reference": src.log_ref, "size_bytes": ctx.get("source_size")},
        {"tracks": a.tracks, "selected": selected, "output_format": a.out_format, "backend": a.backend},
        results, ctx["warnings"])
    write_metadata(folder_path, metadata)

    zip_path = outdir / f"{folder}.zip"
    entries = make_zip(folder_path, zip_path)
    expected = {f["name"]: f["size_bytes"] for r in ok for f in r.files}
    problems = verify_zip(zip_path, folder, expected)
    if problems:
        zip_path.unlink(missing_ok=True)
        raise ExtractorError("ZIP không đạt kiểm tra: " + "; ".join(problems))
    ctx.update(zip_name=zip_path.name, zip_size=zip_path.stat().st_size, zip_path=str(zip_path),
               folder_path=str(folder_path))
    print("Cấu trúc ZIP:")
    for e in entries:
        print(f"  {e}")
    print("File đã trích xuất:")
    for r in ok:
        for f in r.files:
            print(f"  Track {r.track.number}: {f['name']} - {human_size(f['size_bytes'])}")
    print(f"ZIP: {zip_path.name} - {human_size(ctx['zip_size'])}")
    ctx["status"] = "success" if len(ok) == len([r for r in results if r.selected]) else "partial"
    return EXIT_OK


def run(a) -> int:
    started = time.time()
    workdir, outdir = Path(a.workdir).resolve(), Path(a.outdir).resolve()
    cwd = Path.cwd().resolve()
    if workdir == Path(workdir.anchor) or workdir == cwd or cwd.is_relative_to(workdir) \
            or outdir.is_relative_to(workdir) or workdir.is_relative_to(outdir):
        print("::error::workdir không an toàn (trùng/chứa thư mục hiện tại hoặc outdir); dừng để tránh xoá nhầm.")
        return EXIT_BAD_INPUT
    outdir.mkdir(parents=True, exist_ok=True)
    ctx: dict = {"mode": a.mode, "status": "failed", "warnings": [], "error": None}
    rc = EXIT_FAILED
    try:
        rc = _pipeline(a, ctx, workdir, outdir)
    except ExtractorError as e:
        ctx["error"] = str(e)
        ctx["status"] = "no_subtitles" if e.code == EXIT_NO_SUBS else "failed"
        print(f"::error::{e}")
        rc = e.code
    except Exception as e:  # lỗi bất ngờ: vẫn dọn dẹp + báo cáo
        ctx["error"] = f"Lỗi không mong đợi: {type(e).__name__}: {e}"
        print(f"::error::{ctx['error']}")
        traceback.print_exc()
        rc = EXIT_FAILED
    finally:
        shutil.rmtree(workdir, ignore_errors=True)  # dọn file tạm (video tải về, file thô)
    ctx["elapsed"] = time.time() - started
    report.append_job_summary(report.render_summary(ctx))
    report.set_outputs({"status": ctx["status"], "zip_path": ctx.get("zip_path", ""),
                        "extracted": sum(1 for r in ctx.get("results", []) if r.status == "ok")})
    print(f"Trạng thái: {report.STATUS_TEXT.get(ctx['status'], ctx['status'])} (exit {rc})")
    return rc


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "run":
        return run(a)
    return EXIT_BAD_INPUT


if __name__ == "__main__":
    sys.exit(main())
