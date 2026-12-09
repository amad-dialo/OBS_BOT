from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

from obs_r1.schemas import (
    DocumentType,
    LineItemNormalized,
    ParsedCaption,
    PhieuExtractionRaw,
    R1ExtractionResult,
    SealExtraction,
    SealStatus,
    TriageAction,
    ValidationIssue,
)

# Matches captions like "8412-10/12", "8412 10/12/2026", "8412 - 10.12"
_CAPTION_RE = re.compile(
    r"(?P<store>\d{3,6})\s*[-_/\s]\s*(?P<day>\d{1,2})[./-](?P<month>\d{1,2})(?:[./-](?P<year>\d{2,4}))?"
)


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
    """Parse FreshMart+ Vietnamese/SAP quantities like '8,450', '12,000', or '1.250,500'."""
    if not raw_qty:
        return None
    cleaned = raw_qty.strip().replace(" ", "")
    if not cleaned:
        return None

    # Both '.' and ',' present: '.' is thousands separator, ',' is decimal separator (e.g. '1.250,500')
    if "." in cleaned and "," in cleaned:
        normalized = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        # FreshMart+ ERP prints 3 decimal places with comma: '8,450' -> 8.450, '12,000' -> 12.000
        normalized = cleaned.replace(",", ".")
    else:
        normalized = cleaned

    try:
        val = Decimal(normalized)
        return val if val >= 0 else None
    except InvalidOperation:
        return None


def _normalize_po(po: Optional[str]) -> Optional[str]:
    if not po:
        return None
    digits = re.sub(r"\D", "", po)
    # Strip leading zeros from delivery-note style POs like '0000004204008914' -> '4204008914'
    return digits.lstrip("0") or digits or None


def evaluate_seal(
    seal: Optional[SealExtraction],
    expected_po: Optional[str],
    seal_confidence_threshold: float,
    issues: list[ValidationIssue],
) -> SealStatus:
    if seal is None or not seal.has_seal:
        issues.append(
            ValidationIssue(
                code="SEAL_MISSING",
                severity="ERROR",
                message="No FreshMart+ 'ĐÃ NHẬN HÀNG' receiving seal detected on phiếu.",
            )
        )
        return SealStatus.MISSING_SEAL

    if not seal.stamp_text_matched:
        issues.append(
            ValidationIssue(
                code="SEAL_TEXT_MISMATCH",
                severity="ERROR",
                message="Stamp detected, but 'ĐÃ NHẬN HÀNG' text was not confirmed.",
            )
        )
        return SealStatus.INCOMPLETE_SEAL

    if not seal.has_handwritten_signature:
        issues.append(
            ValidationIssue(
                code="SEAL_NO_SIGNATURE",
                severity="ERROR",
                message="Receiving stamp is present, but handwritten receiver signature is missing.",
            )
        )
        return SealStatus.INCOMPLETE_SEAL

    norm_expected_po = _normalize_po(expected_po)
    norm_stamp_po = _normalize_po(seal.stamp_po_number)
    if norm_expected_po and norm_stamp_po and norm_expected_po != norm_stamp_po:
        issues.append(
            ValidationIssue(
                code="SEAL_PO_MISMATCH",
                severity="WARNING",
                message=f"Stamp PO ({norm_stamp_po}) does not match printed PO ({norm_expected_po}).",
            )
        )
        return SealStatus.NEEDS_REVIEW

    if seal.seal_confidence < seal_confidence_threshold:
        issues.append(
            ValidationIssue(
                code="SEAL_LOW_CONFIDENCE",
                severity="WARNING",
                message=f"Seal confidence ({seal.seal_confidence:.2f}) is below threshold ({seal_confidence_threshold:.2f}).",
            )
        )
        return SealStatus.NEEDS_REVIEW

    return SealStatus.VERIFIED


def validate_and_triage(
    raw: PhieuExtractionRaw,
    source_file: str,
    provider: str,
    model: str,
    zalo_caption: Optional[str] = None,
    extraction_confidence_threshold: float = 0.80,
    seal_confidence_threshold: float = 0.80,
) -> R1ExtractionResult:
    issues: list[ValidationIssue] = []
    ref_year = raw.ngay_thuc_hien.year if raw.ngay_thuc_hien else None
    parsed_caption = parse_zalo_caption(zalo_caption, reference_year=ref_year)

    # Edge case #3: Non-phiếu chatter/images in the Zalo group -> ignore cleanly
    if raw.document_type in (DocumentType.NON_DOCUMENT, DocumentType.OTHER_DOCUMENT):
        issues.append(
            ValidationIssue(
                code="NON_PHIEU_IGNORED",
                severity="INFO",
                message=f"Image classified as {raw.document_type.value}; ignored by R1.",
            )
        )
        return R1ExtractionResult(
            source_file=source_file,
            provider=provider,
            model=model,
            caption=parsed_caption,
            raw=raw,
            line_items=[],
            seal_status=SealStatus.MISSING_SEAL,
            triage_action=TriageAction.IGNORE,
            issues=issues,
        )

    # Unreadable photo -> hold for review / ask driver to retake
    if raw.document_type == DocumentType.UNREADABLE or raw.is_blurry_or_cropped:
        issues.append(
            ValidationIssue(
                code="IMAGE_UNREADABLE",
                severity="ERROR",
                message="Phiếu photo is too blurry, dark, or cropped for reliable extraction.",
            )
        )
        return R1ExtractionResult(
            source_file=source_file,
            provider=provider,
            model=model,
            caption=parsed_caption,
            raw=raw,
            line_items=[],
            seal_status=SealStatus.NEEDS_REVIEW,
            triage_action=TriageAction.HOLD_REVIEW,
            issues=issues,
        )

    # Normalize line items & quantities
    normalized_items: list[LineItemNormalized] = []
    for idx, item in enumerate(raw.line_items, start=1):
        qty = parse_vn_quantity(item.raw_quantity)
        if qty is None:
            issues.append(
                ValidationIssue(
                    code="INVALID_QUANTITY",
                    severity="ERROR",
                    message=f"Row {idx} ({item.ma_hang}): could not parse quantity {item.raw_quantity!r}.",
                )
            )
        normalized_items.append(LineItemNormalized(**item.model_dump(), quantity=qty))

    if not normalized_items:
        issues.append(
            ValidationIssue(
                code="NO_LINE_ITEMS",
                severity="ERROR",
                message="No line items were extracted from the Phiếu Nhập Kho.",
            )
        )

    # Required header fields
    if not raw.so_phieu:
        issues.append(ValidationIssue(code="MISSING_SO_PHIEU", severity="ERROR", message="Missing Số Phiếu."))
    if not raw.so_don_hang:
        issues.append(ValidationIssue(code="MISSING_PO", severity="ERROR", message="Missing Số đơn hàng (PO)."))

    # Confidence gate
    if raw.overall_confidence < extraction_confidence_threshold:
        issues.append(
            ValidationIssue(
                code="LOW_EXTRACTION_CONFIDENCE",
                severity="WARNING",
                message=(
                    f"Extraction confidence ({raw.overall_confidence:.2f}) is below "
                    f"threshold ({extraction_confidence_threshold:.2f})."
                ),
            )
        )

    # Cross-check Zalo caption vs printed phiếu (Edge case #2: missing caption is INFO only)
    if not parsed_caption.parse_success:
        issues.append(
            ValidationIssue(
                code="CAPTION_MISSING_OR_UNPARSED",
                severity="INFO",
                message="No valid 'store-dd/mm' Zalo caption attached; relying on printed phiếu fields.",
            )
        )
    else:
        if raw.store_code and parsed_caption.store_code and raw.store_code != parsed_caption.store_code:
            issues.append(
                ValidationIssue(
                    code="CAPTION_STORE_MISMATCH",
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
                    code="CAPTION_DATE_MISMATCH",
                    severity="WARNING",
                    message=(
                        f"Caption date ({parsed_caption.delivery_date}) differs from "
                        f"printed Ngày thực hiện ({raw.ngay_thuc_hien})."
                    ),
                )
            )

    # Multi-page notice (Edge case #1)
    if raw.total_pages and raw.total_pages > 1:
        issues.append(
            ValidationIssue(
                code="MULTIPAGE_PHIEU",
                severity="INFO",
                message=f"Page {raw.page_number or '?'} of {raw.total_pages} — wait for all pages before R2 handoff.",
            )
        )

    # Seal evaluation
    seal_status = evaluate_seal(
        seal=raw.seal,
        expected_po=raw.so_don_hang,
        seal_confidence_threshold=seal_confidence_threshold,
        issues=issues,
    )

    # Build dedup key (Edge case #4) & PO list (many-to-many ready)
    dedup_key = f"{raw.so_phieu}:p{raw.page_number or 1}" if raw.so_phieu else None
    po_numbers: list[str] = []
    for candidate in (raw.so_don_hang, raw.delivery_note):
        norm = _normalize_po(candidate)
        if norm and norm not in po_numbers:
            po_numbers.append(norm)

    # Final triage decision
    has_blocking_extraction_error = any(
        i.code in {"INVALID_QUANTITY", "NO_LINE_ITEMS", "MISSING_SO_PHIEU", "MISSING_PO", "LOW_EXTRACTION_CONFIDENCE"}
        for i in issues
    )
    if has_blocking_extraction_error or seal_status == SealStatus.NEEDS_REVIEW:
        triage_action = TriageAction.HOLD_REVIEW
    elif seal_status in (SealStatus.MISSING_SEAL, SealStatus.INCOMPLETE_SEAL):
        triage_action = TriageAction.FLAG_NO_SEAL
    else:
        triage_action = TriageAction.ACCEPT

    return R1ExtractionResult(
        source_file=source_file,
        provider=provider,
        model=model,
        caption=parsed_caption,
        raw=raw,
        line_items=normalized_items,
        seal_status=seal_status,
        triage_action=triage_action,
        dedup_key=dedup_key,
        po_numbers=po_numbers,
        issues=issues,
    )
