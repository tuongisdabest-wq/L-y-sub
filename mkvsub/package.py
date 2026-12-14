"""Ghi metadata.json, đóng gói ZIP và kiểm tra cấu trúc ZIP."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path, PurePosixPath

from .util import ExtractorError

METADATA_NAME = "metadata.json"


def write_metadata(folder: Path, metadata: dict) -> Path:
    path = folder / METADATA_NAME
    if path.exists():
        raise ExtractorError("Từ chối ghi đè metadata.json có sẵn.")
    path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def make_zip(folder: Path, zip_path: Path) -> list[str]:
    """ZIP có đúng một thư mục gốc <folder>/ chứa các track + metadata.json. Không ghi đè ZIP có sẵn."""
    if zip_path.exists():
        raise ExtractorError(f"Từ chối ghi đè file ZIP có sẵn: {zip_path.name}")
    files = sorted((p for p in folder.iterdir() if p.is_file()),
                   key=lambda p: (p.name == METADATA_NAME, p.name))  # metadata.json cuối cùng
    tmp = zip_path.with_suffix(".zip.part")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for p in files:
                z.write(p, arcname=f"{folder.name}/{p.name}")
        tmp.replace(zip_path)
    finally:
        tmp.unlink(missing_ok=True)
    return [f"{folder.name}/{p.name}" for p in files]


def verify_zip(zip_path: Path, folder_name: str, expected_sizes: dict[str, int]) -> list[str]:
    """Trả về danh sách vấn đề (rỗng = ZIP đạt chuẩn).

    expected_sizes: {tên file: kích thước} của các track (metadata.json được kiểm tra riêng).
    """
    problems: list[str] = []
    try:
        z = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as e:
        return [f"Không mở được ZIP: {e}"]
    with z:
        bad = z.testzip()
        if bad:
            problems.append(f"Entry hỏng CRC: {bad}")
        infos = {i.filename: i for i in z.infolist()}
        for name in infos:
            pp = PurePosixPath(name)
            if pp.is_absolute() or ".." in pp.parts:
                problems.append(f"Đường dẫn không an toàn trong ZIP: {name}")
            if pp.parts[0] != folder_name or len(pp.parts) != 2:
                problems.append(f"Sai cấu trúc (cần '{folder_name}/<file>'): {name}")
        want = {f"{folder_name}/{n}": s for n, s in expected_sizes.items()}
        want[f"{folder_name}/{METADATA_NAME}"] = None
        for name, size in want.items():
            if name not in infos:
                problems.append(f"Thiếu trong ZIP: {name}")
            elif size is not None and infos[name].file_size != size:
                problems.append(f"Sai kích thước {name}: {infos[name].file_size} ≠ {size}")
        extra = set(infos) - set(want)
        if extra:
            problems.append(f"File thừa trong ZIP: {', '.join(sorted(extra))}")
        meta_name = f"{folder_name}/{METADATA_NAME}"
        if meta_name in infos:
            try:
                json.loads(z.read(meta_name).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                problems.append("metadata.json không phải JSON hợp lệ.")
    return problems
