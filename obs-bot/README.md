# OBS accounting bot — bản học, chạy trên hệ thống GIẢ LẬP

## Chạy trên macOS (zsh) — không cần Docker
```bash
cd ~/obs/obs-bot
brew install postgresql@16 && brew services start postgresql@16
export PATH="/opt/homebrew/opt/postgresql@16/bin:$PATH"
createuser -s obs ; psql -d postgres -c "ALTER USER obs PASSWORD 'obs'" ; createdb -O obs obs

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt && playwright install chromium
git clone https://github.com/amad-dialo/OBS_BOT ../OBS_BOT        # code R1 của bên kia

export DATABASE_URL="postgresql://obs:obs@localhost:5432/obs"
python run_demo.py          # chạy hết tự động (~30s). XOÁ SẠCH database 'obs'!
python run_demo.py --ui     # chạy tới bước duyệt rồi mở dashboard: http://127.0.0.1:5050
```
Trong VS Code: chạy bằng Terminal như trên. Đừng bôi đen code rồi bấm ▶ Code Runner (nó chạy bản copy tạm → lỗi `No module named 'bot'`).
Muốn THẤY trình duyệt bot điều khiển: `export HEADLESS=0`. Web giả: http://127.0.0.1:5001 (demo/demo).

## Windows (PowerShell)
```powershell
docker compose up -d
python -m venv .venv ; .\.venv\Scripts\Activate.ps1 ; pip install -r requirements.txt ; playwright install chromium
git clone https://github.com/amad-dialo/OBS_BOT ..\OBS_BOT
$env:DATABASE_URL="postgresql://obs:obs@localhost:5432/obs" ; python run_demo.py --ui
```

## Tạo đơn test bằng tay
Khi `python run_demo.py --ui` đang chạy, mở http://127.0.0.1:5001/mock/new (hoặc bấm "＋ Tạo đơn test" trên dashboard).
Chọn cửa hàng, nhập số lượng / đơn giá cho PO, AMIS và phiếu (cố ý cho lệch để thử), chọn có dấu hay không, cách gửi
caption, ảnh mờ, số trang. Bấm Tạo: form vẽ ảnh phiếu và thả vào inbox. Rồi trên dashboard bấm ▶ R1 → ▶ Đọc AMIS + portal → ▶ R2.

## Ảnh phiếu vào bằng THƯ MỤC (không giả lập Zalo)
Bot không mở Zalo. Ảnh phiếu nằm trong thư mục **inbox** (mặc định `mock/data/inbox/`, đổi bằng biến `INBOX`).
Mỗi lần tài xế "gửi" = 1 file `.json` + các ảnh nó nhắc tới, cùng thư mục:
```json
{"id": "m001", "sender_id": "u1", "sender_name": "Tài xế Hùng", "ts": "2026-12-10T08:00:00",
 "text": "8412-10/12", "images": ["S1_0_p1.png"]}
```
- `images` nhiều ảnh = album (cả album dùng chung caption). `images` rỗng + `text` = caption gửi riêng (ghép trong ±2 phút, cùng người gửi).
- Muốn thử ảnh của mình: chép ảnh vào inbox, viết 1 file .json như trên, đặt `EXTRACTOR=r1` (gọi LLM thật của repo R1).
- Chạy lại R1 bao nhiêu lần cũng được: ảnh đã đọc (theo id tin hoặc hash ảnh) bị bỏ qua.
- **Gửi ảnh test vào Zalo thật** (chỉ để test; sau này người thật gửi): ở form `/mock/new` chọn "Zalo Web thật, nhóm test",
  hoặc chạy `python -m bot.zalo_send --group "OBS Test" --caption "8412-10/12" anh1.png anh2.png`.
  Bot nối vào Chrome đang mở qua CDP (`--remote-debugging-port=9222`), không có thì tự mở Chromium với profile `../.zalo_profile`
  (lần đầu quét QR). Chỉ gửi vào nhóm có tên ĐÚNG như đã nhập; không thấy thì dừng, không đoán. Caption gửi thành tin chữ ngay sau ảnh.
  Lỗi -> `data/zalo_send_error.png` + `data/zalo_send_dom.html`.
- Playwright vẫn dùng cho AMIS (đọc đơn, sửa số lượng, xuất hoá đơn) và portal FreshMart+ (đọc PO).

## R3 · Kiểm tra bảng kê thanh toán
- FreshMart+ gửi email "Danh sách bảng kê thanh toán" (file Excel). Bản học: email là file `.eml` trong `mock/data/mailbox/`
  (đổi bằng biến `BANG_KE_MAILBOX`; bản thật thay bằng IMAP).
- Tạo bảng kê giả: http://127.0.0.1:5001/mock/bang-ke (có lỗi / đúng hết) hoặc `python mock/make_bang_ke.py [--clean]`.
  Cần có hoá đơn trước (duyệt + Executor).
- `python r3/run_r3.py` (hoặc nút ▶ R3 trên dashboard): đọc Excel (tự tìm dòng tiêu đề Số HĐ / Ngày HĐ / Số tiền),
  so với hoá đơn OBS đang nợ → báo **lệch tiền / thiếu / thừa / trùng / không đọc được** (lệch 0đ là báo).
- Báo cáo: email nội bộ cho kế toán OBS (gửi luôn, không cần duyệt) + tab **Bảng kê** trên dashboard.
- Mỗi email chỉ xử lý 1 lần (Message-ID), chạy lại không gửi báo cáo trùng.

## Dashboard (`dashboard/app.py`, cổng 5050)
- **Chờ duyệt**: từng PO với bảng so AMIS / PO / phiếu, nút Duyệt / Từ chối / Duyệt cả PO.
- **HOLD**: lý do + dòng lệch tô đỏ; "Sửa AMIS theo phiếu" (khi chỉ AMIS sai) hoặc "Đã xử lý ngoài hệ thống".
- **Phiếu** (có ảnh), **PO** (trạng thái + hoá đơn), **Hoá đơn & công nợ** (hạn trả), **Email**, **Nhật ký**.
- Nút ▶ trên thanh: R1 đọc ảnh phiếu (inbox), đọc AMIS + portal, R2, Executor. Dashboard chỉ đổi trạng thái duyệt; executor mới bấm AMIS / gửi mail.

## Luồng
```
mock/generate.py  -> AMIS / portal giả (SQLite) + 12 ảnh phiếu vẽ bằng Pillow vào mock/data/inbox (10 tình huống)
bot/r1_pipeline   -> đọc inbox -> gom album/caption (code repo R1) -> đọc phiếu -> gom trang -> bảng phieu
bot/scrape_*      -> Playwright đọc PO portal + đơn AMIS -> Postgres
r2/run_r2.py      -> đối chiếu 3 nguồn -> MATCH / HOLD -> bảng approvals (chờ duyệt)
bot/approve       -> Minh duyệt bằng lệnh (list / ok / no / ok-all / fix)
bot/executor      -> sửa AMIS -> xuất HĐ -> email HĐ -> email phiếu PDF (file .eml trong data/outbox)
```
| Tình huống | Kết quả mong đợi |
|---|---|
| S1 khớp | MATCH → HĐ + email |
| S2 giao thiếu 40kg | HOLD SHORT_DELIVERY |
| S3 lệch đơn giá | HOLD PRICE_MISMATCH |
| S4 thiếu dấu | MATCH, xuất HĐ, KHÔNG gửi phiếu, email cảnh báo kế toán |
| S5 phiếu 2 trang, album 1 caption | MATCH |
| S6 ảnh mờ rồi chụp lại | lấy ảnh chụp lại → MATCH |
| S7 ảnh xe | bỏ qua |
| S8 caption gửi riêng 40s sau | ghép đúng → MATCH |
| S9 AMIS gõ nhầm 9,000 | HOLD → Minh `fix` → sửa AMIS → MATCH |
| S10 phiếu trả hàng | đưa người xem |

Bài học chính: **chạy lại bao nhiêu lần cũng không xuất HĐ / gửi email trùng** (bước 10 của demo kiểm tra điều này).

# Chi tiết thiết kế (v0.1 → v0.4)

## 1. Kiến trúc (1 câu)
Bot là **các script chạy theo lịch**, mỗi script = 1 routine (R1–R5). Script dùng **Playwright** để đọc web
(AMIS, portal FreshMart+), đọc ảnh phiếu từ thư mục inbox, ghi hết vào **Postgres**, rồi **code thường + SQL** đối chiếu.
LLM chỉ dùng ở 2 chỗ: đọc ảnh phiếu (R1) và so khớp mờ tên hàng / tên người chuyển khoản.

```
Inbox ảnh ┐                    ┌─> R2 three-way match ─> approvals (chờ duyệt) ─> AMIS xuất HĐ / gửi email
AMIS web ─┼─ Playwright ─> Postgres ─┼─> R3 bảng kê, R4 công nợ, R5 sao kê
Portal ───┘     (+ LLM đọc ảnh) └─> Dashboard obscongno.gorevdev.com (đọc cùng DB)
```

Vì sao **không** làm multi-agent / agent tự quyết?
- Quy trình đã cố định từng bước → viết code rõ ràng dễ test, dễ debug, rẻ hơn.
- Việc không rút lại được (xuất hoá đơn, gửi email, sửa AMIS) phải **qua bảng `approvals`** để người duyệt.
- LLM có thể đọc sai → mọi kết quả LLM đều qua kiểm tra bằng code (`review_reasons`) trước khi dùng.

## 2. Thứ tự làm
| Bước | Việc | Cần gì |
|---|---|---|
| 1 | Schema Postgres (`db/schema.sql`) | ✅ xong, đã chạy thử trên Postgres 16 |
| 2 | R1a: đọc ảnh phiếu (`r1/extract_phieu.py`) | **ảnh phiếu thật** để test |
| 3 | R1b: đọc ảnh + caption từ thư mục inbox, lưu `zalo_messages` (tên bảng giữ nguyên) | ✅ (bỏ Zalo Web từ v0.8) |
| 4 | Scraper AMIS (đơn hàng) + portal (PO) | tài khoản AMIS, portal |
| 5 | R2 đối chiếu + màn hình duyệt trên dashboard | luật sai lệch từ kế toán |
| 6 | R4 công nợ → R5 sao kê → R3 bảng kê | quy tắc hạn nợ, file sao kê mẫu, email bảng kê mẫu |

## 3. Quy tắc an toàn (áp dụng cho mọi routine)
- **Idempotent**: khoá UNIQUE (`image_sha256`, `invoices.po_no`, `approvals.idempotency_key`...) → chạy lại không tạo trùng.
- **Draft trước**: giai đoạn đầu bot chỉ tạo `approvals` / `outbound_emails` trạng thái `draft`; người bấm duyệt mới chạy.
- **HOLD/FLAG rõ ràng**: mỗi lý do là 1 mã (`FLAG_NO_SEAL`, `STORE_MISMATCH`...) để dashboard lọc được.
- **audit_log**: ghi mọi hành động của bot và người.

## 4. Chạy thử R1
```bash
pip install -r requirements.txt
ant auth login            # hoặc export ANTHROPIC_API_KEY=...
python r1/extract_phieu.py anh/8412-10_12.jpg --caption "8412-10/12"
python r1/extract_phieu.py anh/ --out ket_qua/   # cả thư mục; tên file = caption, '/' thay bằng '_'
```
Kết quả: JSON gồm `extraction` (dữ liệu đọc được), `status` và `review_reasons` (vì sao cần người xem).

## 5. Về API của AMIS
AMIS Kế toán có Open API, nhưng tài liệu công khai chỉ nói chiều **đẩy dữ liệu vào AMIS** (chứng từ bán hàng, danh mục),
không nói chiều đọc ra. Chi tiết ở developer.misa.vn (cần đăng ký đối tác với MISA). Kế hoạch: làm Playwright trước,
song song hỏi MISA/kế toán xem có được cấp API không; nếu có thì thay phần xuất hoá đơn bằng API (an toàn hơn click).

## 6. R2 — three-way match (`r2/`)
- `rules.toml`: **mọi luật đối chiếu** (nguồn nào đúng, dung sai, ngưỡng tự sửa). Đây là chỗ kế toán quyết; đổi file, không đổi code.
- `match.py`: logic thuần (không DB, không web) → `MATCH` / `AUTO_CORRECT` / `HOLD` / `WAITING` + danh sách hành động.
- `run_r2.py`: đọc Postgres → chạy match → ghi `match_results`, tạo `approvals` (pending), `audit_log`. Chạy lại bao nhiêu lần cũng không tạo trùng.
- `test_match.py`: 16 tình huống (cân lệch, giao thiếu/thừa, lệch giá, 2 phiếu/1 PO, thiếu dấu...). `python r2/test_match.py`
- `demo_seed.sql`: dữ liệu mẫu dựng từ phiếu thật để chạy thử `run_r2.py`.

Executor (chưa làm) sẽ chạy approvals đã duyệt **theo thứ tự**: `correct_amis_order` → `issue_invoice` → `send_invoice_email` → `send_phieu_email`.

## 7. Nối R1 (repo OBS_BOT) → R2 (`adapter/`)
- `r1_adapter.py`: nhận JSON kết quả R1 (mỗi ảnh 1 kết quả) → `zalo_messages` + `r1_pages` → gom trang theo Số Phiếu → `phieu` / `phieu_lines` / `phieu_po_links`.
  - Chụp lại 1 trang: giữ ảnh tốt nhất, ảnh kia `superseded`. Thiếu trang: chờ.
  - Dấu xét trên cả phiếu (thường chỉ trang cuối có dấu). Mã lỗi đổi sang chuẩn R2.
  - Tự đọc lại số lượng từ `raw_quantity` (dấu phẩy = nghìn); nếu R1 đọc khác → `QTY_PARSE_DISAGREE` (chặn).
  - Chỉ "Số đơn hàng" là PO; Delivery Note không phải PO.
  - Gửi lại giống hệt → bỏ qua; gửi lại có thay đổi → cập nhật + `RESENT_WITH_CHANGES` (người phải xem).
- `test_adapter.py`: 11 test, dùng chính code R1 để sinh dữ liệu. `R1_SRC=../OBS_BOT/src python adapter/test_adapter.py`
- R2 khi dữ liệu đổi: đề xuất cũ còn `pending` mà không còn đúng → `superseded`; đề xuất đã `approved/executed` không bao giờ bị mở lại.
