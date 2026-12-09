from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from obs_r1.schemas import (
    DocumentType,
    LineItemNormalized,
    ParsedCaption,
    PhieuExtractionRaw,
    R1ErrorCode,
    R1PageResult,
    R1Status,
    SealExtraction,
    SealStatus,
    ValidationIssue,
)

# Matches captions like "8412-10/12", "8412 10/12/2026", "8412 - 10.12"
_CAPTION_RE = re.compile(
    r"(?P<store>\d{3,6})\s*[-_/\s]\s*(?P<day>\d{1,2})[./-](?P<month>\d{1,2})(?:[./-](?P<year>\d{2,4}))?"
)

# Comma as thousands separator: "8,450", "12,000", "1,250,000", "1,250.50"
_THOUSANDS_COMMA_RE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?$")
# Dot as thousands separator: "1.250", "1.250.000", "1.250,50", "8.450"
_THOUSANDS_DOT_RE = re.compile(r"^\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?$")
# Simple decimal comma with 1-2 decimal digits: "8,5", "8,45"
_SHORT_DECIMAL_COMMA_RE = re.compile(r"^\d+,\d{1,2}$")
# Simple decimal dot with 1-2 decimal digits: "6.2", "8.45"
_SHORT_DECIMAL_DOT_RE = re.compile(r"^\d+\.\d{1,2}$")

_OBS_SUPPLIER_MARKERS = (
    "hai san dai duong xanh",
    "oceanblue",
    "ocean blue",
    "2004819",
)

_STOPWORD_STORE_TOKENS = {"fm", "fm+", "freshmart", "freshmart+", "cua", "hang", "kho", "chi", "nhanh"}


def _normalize_text(text: Optional[str]) -> str:
    """Lowercase, map Vietnamese đ->d, strip combining diacritics, collapse whitespace."""
    if not text:
        return ""
    replaced = text.replace("đ", "d").replace("Đ", "d")
    decomposed = unicodedata.normalize("NFKD", replaced)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def is_obs_supplier(supplier_name: Optional[str]) -> bool:
    """Verify the printed supplier matches OceanBlue Seafood (Hải Sản Đại Dương Xanh)."""
    norm = _normalize_text(supplier_name)
    if not norm:
        return False
    return any(marker in norm for marker in _OBS_SUPPLIER_MARKERS)


def _seal_store_matches(
    stamp_store: Optional[str],
    store_code: Optional[str],
    store_name: Optional[str],
) -> bool:
    """Return True if stamp_store is consistent with printed store_code / store_name."""
    norm_stamp = _normalize_text(stamp_store)
    if not norm_stamp:
        return True  # Nothing printed in stamp_store to contradict

    if store_code and store_code.strip() in norm_stamp:
        return True

    norm_name = _normalize_text(store_name)
    if not norm_name:
        return True

    raw_tokens = re.findall(r"[a-z0-9]+", norm_name)
    meaningful = [
        tok for tok in raw_tokens if tok not in _STOPWORD_STORE_TOKENS and tok != (store_code or "").strip()
    ]
    if not meaningful:
        return True

    stamp_tokens = set(re.findall(r"[a-z0-9]+", norm_stamp))
    matched = sum(1 for tok in meaningful if tok in stamp_tokens or tok in norm_stamp)
    return (matched / len(meaningful)) >= 0.5


def parse_zalo_caption(caption: Optional[str], reference_year: Optional[int] = None) -> ParsedCaption:
    """Parse OBS Zalo group captions such as '8412-10/12' (store code + date)."""
    if not caption or not caption.strip():
        return ParsedCaption(raw_caption=caption, parse_success=False)

    match = _CAPTION_RE.search(caption.strip())
    if not match:
        return ParsedCaption(raw_caption=caption, parse_success=False)

    store_code = match.group("store")
    day = int(match.group("day"))
    month = int(match.group("month"))
    year_str = match.group("year")

    if year_str:
        year = int(year_str)
        if year < 100:
            year += 2000
    else:
        year = reference_year or date.today().year

    try:
        parsed_date = date(year, month, day)
    except ValueError:
        return ParsedCaption(raw_caption=caption, store_code=store_code, parse_success=False)

    return ParsedCaption(
        raw_caption=caption,
        store_code=store_code,
        delivery_date=parsed_date,
        parse_success=True,
    )


def parse_vn_quantity(raw_qty: str) -> Optional[Decimal]:
    """Parse FreshMart+ quantities where both ',' and '.' with 3-digit groups are thousands separators.

    Examples:
    - '8,450'     -> Decimal('8450')
    - '12,000'    -> Decimal('12000')
    - '1.250'     -> Decimal('1250')
    - '1.250.000' -> Decimal('1250000')
    - '1,250.50'  -> Decimal('1250.50')
    - '1.250,50'  -> Decimal('1250.50')
    - '8,5'       -> Decimal('8.5')
    - '6.2'       -> Decimal('6.2')
    """
    if not raw_qty:
        return None
    cleaned = raw_qty.strip().replace(" ", "")
    if not cleaned:
        return None

    if _THOUSANDS_COMMA_RE.match(cleaned):
        normalized = cleaned.replace(",", "")
    elif _THOUSANDS_DOT_RE.match(cleaned):
        normalized = cleaned.replace(".", "").replace(",", ".")
    elif _SHORT_DECIMAL_COMMA_RE.match(cleaned):
        normalized = cleaned.replace(",", ".")
    elif _SHORT_DECIMAL_DOT_RE.match(cleaned) or cleaned.isdigit():
        normalized = cleaned
    else:
        return None

    try:
        val = Decimal(normalized)
        return val if val >= 0 else None
    except InvalidOperation:
        return None


def extract_po_numbers(so_don_hang: Optional[str]) -> list[str]:
    """Extract normalized PO number(s) strictly from Số đơn hàng (never Delivery Note)."""
    if not so_don_hang:
        return []
    result: list[str] = []
    for token in re.split(r"[,;/\s]+", so_don_hang.strip()):
        digits = re.sub(r"\D", "", token)
        if not digits:
            continue
        norm = digits.lstrip("0") or digits
        if norm not in result:
            result.append(norm)
    return result


def normalize_po_single(po: Optional[str]) -> Optional[str]:
    nums = extract_po_numbers(po)
    return nums[0] if nums else None


def evaluate_seal(
    seal: Optional[SealExtraction],
    expected_pos: list[str],
    expected_date: Optional[date],
    expected_store_code: Optional[str],
    expected_store_name: Optional[str],
    seal_confidence_threshold: float,
    issues: list[ValidationIssue],
) -> SealStatus:
    if seal is None or not seal.has_seal:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.FLAG_NO_SEAL,
                severity="ERROR",
                message="No FreshMart+ 'ĐÃ NHẬN HÀNG' receiving seal detected on phiếu.",
            )
        )
        return SealStatus.MISSING_SEAL

    if not seal.stamp_text_matched:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.SEAL_TEXT_MISMATCH,
                severity="ERROR",
                message="Stamp detected, but 'ĐÃ NHẬN HÀNG' text was not confirmed.",
            )
        )
        return SealStatus.INCOMPLETE_SEAL

    if not seal.has_handwritten_signature:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.SEAL_NO_SIGNATURE,
                severity="ERROR",
                message="Receiving stamp is present, but handwritten receiver signature is missing.",
            )
        )
        return SealStatus.INCOMPLETE_SEAL

    needs_review = False

    norm_stamp_po = normalize_po_single(seal.stamp_po_number)
    if expected_pos and norm_stamp_po and norm_stamp_po not in expected_pos:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.SEAL_PO_MISMATCH,
                severity="WARNING",
                message=f"Stamp PO ({norm_stamp_po}) does not match printed PO(s) ({', '.join(expected_pos)}).",
            )
        )
        needs_review = True

    if expected_date and seal.stamp_date and seal.stamp_date != expected_date:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.SEAL_DATE_MISMATCH,
                severity="WARNING",
                message=f"Stamp date ({seal.stamp_date}) does not match printed Ngày thực hiện ({expected_date}).",
            )
        )
        needs_review = True

    if seal.stamp_store and not _seal_store_matches(seal.stamp_store, expected_store_code, expected_store_name):
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.SEAL_STORE_MISMATCH,
                severity="WARNING",
                message=(
                    f"Stamp store ({seal.stamp_store!r}) does not match printed store "
                    f"({expected_store_code or ''} {expected_store_name or ''})."
                ),
            )
        )
        needs_review = True

    if seal.seal_confidence < seal_confidence_threshold:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.SEAL_LOW_CONFIDENCE,
                severity="WARNING",
                message=f"Seal confidence ({seal.seal_confidence:.2f}) is below threshold ({seal_confidence_threshold:.2f}).",
            )
        )
        needs_review = True

    return SealStatus.NEEDS_REVIEW if needs_review else SealStatus.VERIFIED


def validate_and_triage(
    raw: PhieuExtractionRaw,
    source_file: str,
    provider: str,
    model: str,
    zalo_caption: Optional[str] = None,
    zalo_message_id: Optional[str] = None,
    received_at: Optional[datetime] = None,
    raw_model_response: Optional[dict[str, Any]] = None,
    extraction_confidence_threshold: float = 0.80,
    seal_confidence_threshold: float = 0.80,
) -> R1PageResult:
    """Validate a single extracted page and emit R2-aligned status & error codes."""
    issues: list[ValidationIssue] = []
    ref_year = raw.ngay_thuc_hien.year if raw.ngay_thuc_hien else None
    parsed_caption = parse_zalo_caption(zalo_caption, reference_year=ref_year)

    # Non-document chatter/photos -> rejected
    if raw.document_type == DocumentType.NON_DOCUMENT:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.NON_PHIEU_IGNORED,
                severity="INFO",
                message="Image classified as NON_DOCUMENT; ignored by R1.",
            )
        )
        return R1PageResult(
            source_file=source_file,
            zalo_message_id=zalo_message_id,
            received_at=received_at,
            provider=provider,
            model=model,
            caption=parsed_caption,
            raw=raw,
            raw_model_response=raw_model_response,
            line_items=[],
            seal_status=SealStatus.MISSING_SEAL,
            status=R1Status.REJECTED,
            issues=issues,
        )

    # Other business documents (phiếu trả hàng, hoá đơn, etc.) -> route to human review
    if raw.document_type == DocumentType.OTHER_DOCUMENT:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.OTHER_DOCUMENT_FOR_REVIEW,
                severity="WARNING",
                message="Non-PNK business document (e.g., return slip or invoice) routed for human review.",
            )
        )
        return R1PageResult(
            source_file=source_file,
            zalo_message_id=zalo_message_id,
            received_at=received_at,
            provider=provider,
            model=model,
            caption=parsed_caption,
            raw=raw,
            raw_model_response=raw_model_response,
            line_items=[],
            seal_status=SealStatus.NEEDS_REVIEW,
            status=R1Status.NEEDS_REVIEW,
            issues=issues,
        )

    # Unreadable photo -> needs_review
    if raw.document_type == DocumentType.UNREADABLE or raw.is_blurry_or_cropped:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.IMAGE_UNREADABLE,
                severity="ERROR",
                message="Phiếu photo is too blurry, dark, or cropped for reliable extraction.",
            )
        )
        return R1PageResult(
            source_file=source_file,
            zalo_message_id=zalo_message_id,
            received_at=received_at,
            provider=provider,
            model=model,
            caption=parsed_caption,
            raw=raw,
            raw_model_response=raw_model_response,
            line_items=[],
            seal_status=SealStatus.NEEDS_REVIEW,
            status=R1Status.NEEDS_REVIEW,
            issues=issues,
        )

    # Normalize line items & quantities
    normalized_items: list[LineItemNormalized] = []
    for idx, item in enumerate(raw.line_items, start=1):
        qty = parse_vn_quantity(item.raw_quantity)
        if qty is None:
            issues.append(
                ValidationIssue(
                    code=R1ErrorCode.INVALID_QUANTITY,
                    severity="ERROR",
                    message=f"Row {idx} ({item.ma_hang}): could not parse quantity {item.raw_quantity!r}.",
                )
            )
        normalized_items.append(LineItemNormalized(**item.model_dump(), quantity=qty))

    if not normalized_items:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.NO_LINE_ITEMS,
                severity="ERROR",
                message="No line items were extracted from the Phiếu Nhập Kho.",
            )
        )

    # Required header fields
    if not raw.so_phieu:
        issues.append(
            ValidationIssue(code=R1ErrorCode.MISSING_PHIEU_NO, severity="ERROR", message="Missing Số Phiếu.")
        )

    # Strictly extract PO numbers from Số đơn hàng ONLY (never Delivery Note)
    po_numbers = extract_po_numbers(raw.so_don_hang)
    if not po_numbers:
        issues.append(
            ValidationIssue(code=R1ErrorCode.NO_PO_NUMBER, severity="ERROR", message="Missing Số đơn hàng (PO).")
        )

    # Verify OBS supplier when supplier_name is printed
    if raw.supplier_name and not is_obs_supplier(raw.supplier_name):
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.SUPPLIER_NOT_OBS,
                severity="ERROR",
                message=f"Printed supplier {raw.supplier_name!r} does not match OBS (Hải Sản Đại Dương Xanh / 2004819).",
            )
        )

    # Confidence gate
    if raw.overall_confidence < extraction_confidence_threshold:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.LOW_EXTRACTION_CONFIDENCE,
                severity="WARNING",
                message=(
                    f"Extraction confidence ({raw.overall_confidence:.2f}) is below "
                    f"threshold ({extraction_confidence_threshold:.2f})."
                ),
            )
        )

    # Cross-check Zalo caption vs printed phiếu
    if not parsed_caption.parse_success:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.CAPTION_MISSING_OR_UNPARSED,
                severity="INFO",
                message="No valid 'store-dd/mm' Zalo caption attached; relying on printed phiếu fields.",
            )
        )
    else:
        if raw.store_code and parsed_caption.store_code and raw.store_code != parsed_caption.store_code:
            issues.append(
                ValidationIssue(
                    code=R1ErrorCode.STORE_MISMATCH,
                    severity="WARNING",
                    message=(
                        f"Caption store ({parsed_caption.store_code}) differs from "
                        f"printed store ({raw.store_code})."
                    ),
                )
            )
        if raw.ngay_thuc_hien and parsed_caption.delivery_date and raw.ngay_thuc_hien != parsed_caption.delivery_date:
            issues.append(
                ValidationIssue(
                    code=R1ErrorCode.CAPTION_DATE_MISMATCH,
                    severity="WARNING",
                    message=(
                        f"Caption date ({parsed_caption.delivery_date}) differs from "
                        f"printed Ngày thực hiện ({raw.ngay_thuc_hien})."
                    ),
                )
            )

    dedup_key = f"{raw.so_phieu}:p{raw.page_number or 1}" if raw.so_phieu else None
    is_multipage = bool(raw.total_pages and raw.total_pages > 1)

    if is_multipage:
        issues.append(
            ValidationIssue(
                code=R1ErrorCode.MULTIPAGE_PENDING,
                severity="INFO",
                message=(
                    f"Page {raw.page_number or '?'} of {raw.total_pages} — "
                    "awaiting remaining pages before final seal check."
                ),
            )
        )
        if raw.seal and raw.seal.has_seal:
            seal_status = evaluate_seal(
                seal=raw.seal,
                expected_pos=po_numbers,
                expected_date=raw.ngay_thuc_hien,
                expected_store_code=raw.store_code,
                expected_store_name=raw.store_name,
                seal_confidence_threshold=seal_confidence_threshold,
                issues=issues,
            )
        else:
            seal_status = SealStatus.PENDING_ALL_PAGES
    else:
        seal_status = evaluate_seal(
            seal=raw.seal,
            expected_pos=po_numbers,
            expected_date=raw.ngay_thuc_hien,
            expected_store_code=raw.store_code,
            expected_store_name=raw.store_name,
            seal_confidence_threshold=seal_confidence_threshold,
            issues=issues,
        )

    has_review_issue = any(i.severity in ("WARNING", "ERROR") for i in issues)
    if is_multipage or has_review_issue or seal_status != SealStatus.VERIFIED:
        status = R1Status.NEEDS_REVIEW
    else:
        status = R1Status.EXTRACTED

    return R1PageResult(
        source_file=source_file,
        zalo_message_id=zalo_message_id,
        received_at=received_at,
        provider=provider,
        model=model,
        caption=parsed_caption,
        raw=raw,
        raw_model_response=raw_model_response,
        line_items=normalized_items,
        seal_status=seal_status,
        status=status,
        dedup_key=dedup_key,
        po_numbers=po_numbers,
        delivery_note=raw.delivery_note,
        issues=issues,
    )
