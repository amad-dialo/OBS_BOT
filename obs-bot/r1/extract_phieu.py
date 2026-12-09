"""R1 prototype: đọc 1 ảnh phiếu nhập kho -> JSON có cấu trúc + danh sách lý do cần người xem.

Chạy:
    python r1/extract_phieu.py path/to/anh.jpg --caption "8412-10/12"
    python r1/extract_phieu.py thu_muc_anh/            # chạy cả thư mục, in kết quả từng ảnh

Chỉ dùng LLM cho việc LLM giỏi (đọc ảnh). Các kiểm tra sau đó (caption khớp ảnh,
có dấu chưa, số lượng hợp lệ) là code thường, để kết quả dễ đoán và dễ test.
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import re
import sys
from datetime import date
from pathlib import Path

import anthropic
from pydantic import BaseModel

MODEL = "claude-opus-5-5"


# ---------- 1. Kiểu dữ liệu mong muốn ----------

class PhieuLine(BaseModel):
    item_code: str | None       # "Mã hàng" của FreshMart+ (khóa so khớp tốt nhất với PO)
    item_text: str
    unit: str | None
    qty_raw: str                # số lượng đúng như in trên phiếu, vd "8,450"
    qty_ordered: float | None
    qty_received: float | None
    unclear: bool               # model tự báo chữ khó đọc


class PhieuExtraction(BaseModel):
    is_phieu_nhap_kho: bool     # ảnh có đúng là phiếu nhập kho không
    phieu_no: str | None        # "Số Phiếu"
    delivery_note: str | None
    supplier: str | None        # "Nhà cung cấp" (phải là OBS / Đại Dương Xanh)
    store_code: str | None
    delivery_date: str | None   # YYYY-MM-DD
    po_numbers: list[str]
    lines: list[PhieuLine]
    has_seal_da_nhan_hang: bool
    seal_store_code: str | None
    seal_store_text: str | None # tên cửa hàng trên dấu, vd "FM+ HBT 142 NGUYỄN DU"
    seal_po_no: str | None      # "SỐ PO/TO" trên dấu
    seal_date: str | None       # YYYY-MM-DD
    seal_has_signature: bool
    notes: str                  # ghi chú: chỗ mờ, gạch xoá, viết tay sửa số...


# Schema JSON viết tay (structured outputs cần additionalProperties=false + required đủ)
def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}

_S, _N, _B = {"type": ["string", "null"]}, {"type": ["number", "null"]}, {"type": "boolean"}
SCHEMA = _obj({
    "is_phieu_nhap_kho": _B,
    "phieu_no": _S, "delivery_note": _S, "supplier": _S,
    "store_code": _S,
    "delivery_date": _S,
    "po_numbers": {"type": "array", "items": {"type": "string"}},
    "lines": {"type": "array", "items": _obj({
        "item_code": _S, "item_text": {"type": "string"}, "unit": _S, "qty_raw": {"type": "string"},
        "qty_ordered": _N, "qty_received": _N, "unclear": _B,
    })},
    "has_seal_da_nhan_hang": _B,
    "seal_store_code": _S, "seal_store_text": _S, "seal_po_no": _S,
    "seal_date": _S,
    "seal_has_signature": _B,
    "notes": {"type": "string"},
})

PROMPT = """Đây là ảnh phiếu nhập kho của chuỗi FreshMart+ khi nhận hàng hải sản từ OceanBlue Seafood (OBS).
Hãy đọc và trả về đúng các trường theo schema:
- store_code: mã cửa hàng FreshMart+ (thường 4 chữ số) in/ghi trên phiếu.
- delivery_date: ngày nhận hàng, định dạng YYYY-MM-DD (năm hiện tại là {year} nếu phiếu không ghi năm).
- phieu_no = "Số Phiếu"; delivery_note = "Delivery Note"; supplier = dòng "Nhà cung cấp" (giữ nguyên mã + tên).
- po_numbers: mọi số PO / "Số đơn hàng" thấy trên phiếu (không tính Delivery Note).
- lines: từng dòng hàng; item_code = "Mã hàng". qty_raw = số lượng đúng từng ký tự như in.
  Số lượng trên phiếu FreshMart+ dùng DẤU PHẨY LÀ DẤU NGHÌN (OBS xác nhận 2026-12-09):
  "8,450" = 8450; "12,000" = 12000; "1,250.5" = 1250.5. Chuyển sang số theo quy ước đó.
  Nếu phiếu chỉ có 1 cột số lượng thì đó là qty_received, qty_ordered = null.
  Ghi đúng số thấy được, KHÔNG đoán. Nếu số bị sửa tay, lấy số sau khi sửa, đặt unclear=true và mô tả trong notes.
- has_seal_da_nhan_hang: true chỉ khi thấy con dấu có chữ "ĐÃ NHẬN HÀNG". Đọc tên/mã cửa hàng, "SỐ PO/TO", ngày trên dấu,
  và seal_has_signature = có nét chữ ký tay trong dấu hay không.
- Trường nào không đọc được thì để null. notes: liệt kê ngắn mọi chỗ mờ, bị che, hoặc nghi ngờ."""


# ---------- 2. Gọi model ----------

def extract(image_path: Path, client: anthropic.Anthropic) -> tuple[PhieuExtraction, str]:
    media_type = mimetypes.guess_type(image_path)[0] or "image/jpeg"
    data = base64.standard_b64encode(image_path.read_bytes()).decode()
    resp = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",                       # nếu model từ chối, API tự chạy lại trên model dự phòng
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}},
            {"type": "text", "text": PROMPT.format(year=date.today().year)},
        ]}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Model từ chối đọc ảnh {image_path}")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError(f"Hết max_tokens khi đọc {image_path}")
    text = next(b.text for b in resp.content if b.type == "text")
    return PhieuExtraction.model_validate_json(text), resp.model


# ---------- 3. Kiểm tra bằng code (quyết định HOLD/FLAG) ----------

CAPTION_RE = re.compile(r"(?P<store>\d{3,5})\s*[-_ ]\s*(?P<d>\d{1,2})[/.-](?P<m>\d{1,2})(?:[/.-](?P<y>\d{2,4}))?")


def parse_caption(caption: str | None, year: int | None = None) -> tuple[str | None, str | None]:
    """'8412-10/12' -> ('8412', '2026-12-10')"""
    if not caption:
        return None, None
    m = CAPTION_RE.search(caption)
    if not m:
        return None, None
    y = int(m["y"]) if m["y"] else (year or date.today().year)
    if y < 100:
        y += 2000
    try:
        return m["store"], date(y, int(m["m"]), int(m["d"])).isoformat()
    except ValueError:
        return m["store"], None


def review_reasons(x: PhieuExtraction, caption: str | None) -> list[str]:
    reasons = []
    if not x.is_phieu_nhap_kho:
        return ["NOT_A_PHIEU"]
    cap_store, cap_date = parse_caption(caption)
    if caption and cap_store is None:
        reasons.append("CAPTION_UNPARSEABLE")
    if cap_store and x.store_code and cap_store != x.store_code:
        reasons.append(f"STORE_MISMATCH caption={cap_store} phieu={x.store_code}")
    if cap_date and x.delivery_date and cap_date != x.delivery_date:
        reasons.append(f"DATE_MISMATCH caption={cap_date} phieu={x.delivery_date}")
    if not x.store_code and not cap_store:
        reasons.append("NO_STORE_CODE")
    if not x.po_numbers:
        reasons.append("NO_PO_NUMBER")          # R2 sẽ phải đoán PO theo cửa hàng + ngày -> cần người xác nhận
    if not x.lines:
        reasons.append("NO_LINES")
    for ln in x.lines:
        if ln.unclear or ln.qty_received is None:
            reasons.append(f"UNCLEAR_LINE {ln.item_text!r}")
        elif ln.qty_ordered is not None and ln.qty_received > ln.qty_ordered:
            reasons.append(f"RECEIVED_GT_ORDERED {ln.item_text!r}")
    if x.seal_po_no and x.po_numbers and x.seal_po_no not in x.po_numbers:
        reasons.append(f"SEAL_PO_MISMATCH seal={x.seal_po_no} phieu={x.po_numbers}")
    if x.seal_date and x.delivery_date and x.seal_date != x.delivery_date:
        reasons.append(f"SEAL_DATE_MISMATCH seal={x.seal_date} phieu={x.delivery_date}")
    if x.supplier and not re.search(r"ĐẠI DƯƠNG XANH|OCEAN\s*BLUE|OBS", x.supplier.upper()):
        reasons.append(f"SUPPLIER_NOT_OBS {x.supplier!r}")
    if not x.has_seal_da_nhan_hang:
        reasons.append("FLAG_NO_SEAL")          # theo quy trình: không gửi phiếu, báo OBS
    elif not x.seal_has_signature:
        reasons.append("SEAL_NO_SIGNATURE")
    return reasons


# ---------- 4. CLI ----------

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", type=Path, help="1 ảnh hoặc 1 thư mục ảnh")
    ap.add_argument("--caption", help="caption Zalo, vd '8412-10/12' (chỉ dùng khi path là 1 ảnh)")
    ap.add_argument("--out", type=Path, help="thư mục ghi file JSON kết quả")
    args = ap.parse_args()

    images = sorted(p for p in args.path.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}) \
        if args.path.is_dir() else [args.path]
    client = anthropic.Anthropic()   # đọc ANTHROPIC_API_KEY hoặc profile từ `ant auth login`
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)

    for img in images:
        # Khi chạy cả thư mục: đặt tên file theo caption, vd '8412-10_12.jpg'
        caption = args.caption if len(images) == 1 else img.stem.replace("_", "/")
        try:
            x, model = extract(img, client)
        except Exception as e:  # prototype: in lỗi và chạy tiếp ảnh khác
            print(f"[LỖI] {img.name}: {e}", file=sys.stderr)
            continue
        result = {"image": img.name, "caption": caption, "model": model,
                  "status": "needs_review" if (r := review_reasons(x, caption)) else "extracted",
                  "review_reasons": r, "extraction": x.model_dump()}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.out:
            (args.out / f"{img.stem}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
