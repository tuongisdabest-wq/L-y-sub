# MKV Subtitle Extractor (GitHub Actions)

Trích xuất phụ đề từ file **MKV** ngay trên GitHub Actions – bạn chỉ cần trình duyệt/điện thoại, **không cần cài FFmpeg hay MKVToolNix**.

- Không encode lại video, chỉ đụng vào subtitle stream; video chỉ được đọc **một lượt** cho mọi track.
- Giữ nguyên định dạng gốc (ASS giữ nguyên style, PGS/VobSub giữ nguyên dữ liệu ảnh).
- Kết quả là một file **ZIP** trong mục *Artifacts* của lần chạy, kèm bảng tóm tắt (track, codec, kích thước từng file) ngay trên trang run.

> ⚠️ GitHub Actions **không** nhận file đính kèm trực tiếp trong form "Run workflow". Bạn phải đưa video lên một nơi mà workflow đọc được (3 cách bên dưới).

## 1. Chuẩn bị (một lần)

1. Tạo repository trên GitHub (nên để **Private** nếu video có bản quyền – xem mục *Quyền riêng tư*).
2. Đưa toàn bộ nội dung repo này lên (thư mục `mkvsub/`, `.github/workflows/`…). Trên điện thoại: dùng trình duyệt → *Add file → Upload files*, hoặc import repo/fork.
3. Vào tab **Actions** và bật workflow nếu GitHub hỏi.

## 2. Đưa video lên – chọn 1 trong 3 cách

| Cách | Giá trị ô `source` | Giới hạn | Khi nào dùng |
|---|---|---|---|
| **Release asset** (khuyên dùng) | `release:v1/phim.mkv` | ≤ 2 GiB/file | Video lớn. Repo → *Releases → Draft a new release* → đặt tag `v1` → đính kèm `phim.mkv` → **Publish** (có thể để *pre-release*). |
| **File trong repo** | `videos/phim.mkv` | ≤ 100 MB (đẩy bằng git) / ≤ 25 MB (upload qua web); lớn hơn cần **Git LFS** | Video nhỏ, clip thử. |
| **Link HTTPS trực tiếp** | `https://host/duong-dan/phim.mkv` | theo `max_size_mb` | Link tải *trực tiếp* (S3, server riêng…). Link chia sẻ Google Drive/Dropbox dạng trang web thường **không** dùng được. Chỉ HTTPS. |

Token/query trong link không bị in ra log.

## 3. Cách dùng trên điện thoại

1. Mở repo bằng trình duyệt (nếu thấy thiếu nút, bật *Desktop site*) → tab **Actions** → **MKV Subtitle Extractor** → **Run workflow**.
2. **Lần 1 – xem danh sách track:** `source` = nguồn video, `mode` = `list` → Run.
   Mở lần chạy → xem phần *Summary* hoặc log, ví dụ:
   ```
   Track 0: Japanese — ASS [default]
   Track 1: English — SRT
   Track 2: Vietnamese — PGS (ảnh)
   ```
   Với link HTTPS, chế độ `list` chỉ đọc phần header qua mạng nên rất nhanh. Với repo/release, file vẫn được lấy về runner.
3. **Lần 2 – trích xuất:** `mode` = `extract`, `tracks` = `all` hoặc `0,2` hoặc `0-1`, chọn `output_format` nếu muốn đổi định dạng → Run.
   (Mỗi lần chạy là một job riêng nên video được lấy lại; nếu đã biết số track, chạy `extract` thẳng.)
4. Khi xong, mở lần chạy → kéo xuống cuối trang → mục **Artifacts** → chạm `subtitles-<id>` để tải.
   GitHub luôn bọc artifact trong một lớp ZIP nữa. Muốn tải từng file dễ hơn, bật **`raw_artifact`** để có thêm artifact chứa thư mục chưa nén.

### Các tham số

| Tham số | Giá trị | Ý nghĩa |
|---|---|---|
| `source` | xem mục 2 | Nguồn video |
| `mode` | `extract` / `list` | Trích xuất hoặc chỉ liệt kê |
| `tracks` | `all`, `0,2`, `0-2` | Số track = thứ tự trong **các subtitle track** (0, 1, 2…) |
| `output_format` | `original` / `srt` / `ass` / `vtt` | Chỉ áp dụng cho phụ đề văn bản; ảnh (PGS/VobSub) luôn giữ nguyên |
| `backend` | `auto` / `mkvextract` / `ffmpeg` | `auto`: mkvextract, tự chuyển sang ffmpeg nếu lỗi |
| `max_size_mb` | số | Từ chối video lớn hơn (mặc định 4096) |
| `retention_days` | 1 / 3 / 7 | Số ngày giữ artifact |
| `raw_artifact` | bool | Upload thêm thư mục chưa nén |

## 4. Kết quả

```
movie_subtitles.zip
└── movie_subtitles/
    ├── track_0_jpn.ass
    ├── track_1_eng.srt
    ├── track_2_vie.sup
    └── metadata.json
```

`metadata.json` ghi: video (tên, thời lượng), từng track (ngôn ngữ, codec, tên track, cờ default/forced/SDH, trạng thái, backend, file + kích thước, cảnh báo).
Tên thư mục lấy từ tên video (đã làm sạch ký tự lạ). Chạy lại với cùng video **không ghi đè**: kết quả mới là `movie_subtitles_2.zip`, v.v.

## 5. Codec subtitle được hỗ trợ

| Codec trong MKV | Đầu ra gốc | Công cụ | Đổi sang SRT/ASS/VTT? |
|---|---|---|---|
| SubRip (`S_TEXT/UTF8`) | `.srt` | mkvextract / ffmpeg | Có |
| ASS (`S_TEXT/ASS`) | `.ass` | mkvextract / ffmpeg | Có – sang SRT/VTT **mất styling** (có cảnh báo, bản gốc không nằm trong ZIP) |
| SSA (`S_TEXT/SSA`) | `.ssa` | mkvextract / ffmpeg* | Có |
| WebVTT (`S_TEXT/WEBVTT`) | `.vtt` | mkvextract / ffmpeg | Có |
| PGS (`S_HDMV/PGS`) | `.sup` | mkvextract / ffmpeg | **Không** – chỉ dữ liệu ảnh, *không OCR* |
| VobSub (`S_VOBSUB`) | `.idx` + `.sub` | **chỉ mkvextract** | **Không** – chỉ dữ liệu ảnh, *không OCR* |
| Khác (DVB, USF…) | – | – | Bỏ qua kèm lý do |

\* ffmpeg không phân biệt SSA với ASS, nên khi không có mkvmerge, SSA được lưu với đuôi `.ass`.

PGS/VobSub không bao giờ được tuyên bố là đã thành văn bản. Muốn có văn bản, cần OCR bằng công cụ riêng (vd. SubtitleEdit, pgsrip) – ngoài phạm vi workflow này.

## 6. Giới hạn thực tế của GitHub Actions

- **Không có upload trực tiếp** vào workflow – bắt buộc đi qua repo / Release / URL.
- Runner miễn phí: khoảng **14 GB ổ đĩa**, nên video cực lớn sẽ không đủ chỗ. Job tối đa 6 giờ (workflow đặt **45 phút**, mỗi lệnh 25 phút).
- Release asset ≤ **2 GiB/file**; file trong repo ≤ **100 MB** (git) và upload qua web ≤ **25 MB**; Git LFS có hạn mức riêng.
- **Artifact tự xoá** sau 1/3/7 ngày (repo có thể giới hạn thêm) và tính vào hạn mức Actions Storage (đáng chú ý với repo private gói Free). Tải về máy sớm.
- Tải/upload qua mạng của runner là phần chậm nhất; MKV vài GB có thể mất vài phút chỉ để lấy file.
- Actions **không phải kho lưu video lâu dài**: xoá video khỏi Release/repo khi xong.
- Hạn mức phút Actions cho repo private là hữu hạn; repo public thì miễn phí.

### Quyền riêng tư
Artifact và Release của repo **public** đọc được bởi người khác. Với video có bản quyền/riêng tư hãy dùng repo **private**.

## 7. Kiểm thử

```bash
python3 -m unittest discover -s tests -t . -v      # cần ffmpeg + ffprobe; PyYAML tùy chọn
```

Bao gồm: MKV 1 track, nhiều track, không subtitle, ASS (kiểm tra style còn nguyên), SRT, PGS (file `.sup` tự dựng), WebVTT, file hỏng/rỗng/sai header/bị cắt, chọn track & khoảng, chuyển đổi, không ghi đè, giới hạn dung lượng, chống path traversal, tải URL, cấu trúc & CRC của ZIP, và kiểm tra YAML.
Workflow **Self-test** (`.github/workflows/selftest.yml`) chạy cùng bộ test trên runner có **MKVToolNix thật**, kèm test đối chiếu mkvextract thật.

## 8. Cấu trúc mã

```
.github/workflows/mkv-subtitle-extractor.yml   workflow chính (chạy thủ công)
.github/workflows/selftest.yml                 chạy test với công cụ thật
mkvsub/fetch.py     lấy video (repo / release / URL), giới hạn dung lượng, timeout
mkvsub/probe.py     kiểm tra file, ffprobe + mkvmerge → danh sách track
mkvsub/extract.py   mkvextract (1 lượt) → ffmpeg dự phòng → chuyển đổi text
mkvsub/package.py   metadata.json, ZIP, kiểm tra ZIP
mkvsub/report.py    Job Summary, outputs
mkvsub/cli.py       điều phối + dọn dẹp
tests/              unittest (stdlib)
```

## 9. Bảo mật

Dữ liệu nhập chỉ đi qua biến môi trường (không nội suy `${{ inputs.* }}` vào shell), lệnh ngoài chạy không qua shell, tên file được làm sạch, đường dẫn trong repo bị chặn `..`/tuyệt đối, chỉ HTTPS, quyền workflow `contents: read`.
