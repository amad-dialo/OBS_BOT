from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from obs_r1.schemas import (
    DocumentType,
    R1ErrorCode,
    R1PageResult,
    R1Status,
    R1ToR2Handoff,
    R2LineItem,
    SealStatus,
    ValidationIssue,
)

_BLOCKING_EXTRACTION_CODES = {
    R1ErrorCode.IMAGE_UNREADABLE,
    R1ErrorCode.INVALID_QUANTITY,
    R1ErrorCode.NO_LINE_ITEMS,
    R1ErrorCode.MISSING_SO_PHIEU,
    R1ErrorCode.MISSING_PO,
    R1ErrorCode.LOW_EXTRACTION_CONFIDENCE,
}

_SEAL_STRENGTH_RANK = {
    SealStatus.MISSING_SEAL: 0,
    SealStatus.PENDING_ALL_PAGES: 1,
    SealStatus.INCOMPLETE_SEAL: 2,
    SealStatus.NEEDS_REVIEW: 3,
    SealStatus.VERIFIED: 4,
}


@dataclass
class _PhieuBucket:
    pages: dict[int, R1PageResult] = field(default_factory=dict)
    revision: int = 1


def _is_usable(page: R1PageResult) -> bool:
    return (
        page.raw.document_type == DocumentType.PHIEU_NHAP_KHO
        and not page.raw.is_blurry_or_cropped
        and page.status != R1Status.HOLD_REVIEW
    )


def _should_replace(existing: R1PageResult, incoming: R1PageResult) -> bool:
    """Decide if an incoming retake / late re-send should replace an existing page."""
    existing_seal = _SEAL_STRENGTH_RANK[existing.seal_status]
    incoming_seal = _SEAL_STRENGTH_RANK[incoming.seal_status]
    if incoming_seal > existing_seal:
        return True

    existing_usable = _is_usable(existing)
    incoming_usable = _is_usable(incoming)
    if incoming_usable and not existing_usable and incoming_seal >= existing_seal:
        return True

    # If quality & seal are at least as good, prefer the newer (or equal-time) arrival
    if incoming_seal >= existing_seal and (incoming_usable or not existing_usable):
        if existing.received_at is None or incoming.received_at is None:
            return True
        return incoming.received_at >= existing.received_at

    return False


def _single_item_handoff(page: R1PageResult) -> R1ToR2Handoff:
    """Build a standalone handoff for IGNORED, NEEDS_HUMAN_TRIAGE, or unkeyed HOLD_REVIEW pages."""
    items = [
        R2LineItem(
            stt=item.stt,
            sku=item.ma_hang,
            name=item.ten_hang,
            quantity=item.quantity,
            raw_quantity=item.raw_quantity,
            uom=item.uom,
        )
        for item in page.line_items
    ]
    error_codes = list(dict.fromkeys(issue.code for issue in page.issues))
    return R1ToR2Handoff(
        so_phieu=page.raw.so_phieu,
        po_numbers=list(page.po_numbers),
        delivery_note=page.delivery_note,
        store_code=page.raw.store_code or page.caption.store_code,
        store_name=page.raw.store_name,
        store_email=page.raw.store_email,
        delivery_date=page.raw.ngay_thuc_hien or page.caption.delivery_date,
        supplier_name=page.raw.supplier_name,
        total_pages=page.raw.total_pages or 1,
        received_pages=[page.raw.page_number or 1] if page.raw.so_phieu else [],
        missing_pages=[],
        page_files=[page.source_file],
        zalo_message_ids=[page.zalo_message_id] if page.zalo_message_id else [],
        line_items=items,
        seal_status=page.seal_status,
        status=page.status,
        error_codes=error_codes,
        issues=list(page.issues),
        revision=1,
    )


class PhieuAggregator:
    """Groups multi-page Phiếu Nhập Kho by Số Phiếu, handles retakes/re-sends, and verifies seals at document level."""

    def __init__(self) -> None:
        self._buckets: dict[str, _PhieuBucket] = {}

    def add_page(self, page: R1PageResult) -> R1ToR2Handoff:
        """Add an extracted page and return the updated document-level R1ToR2Handoff."""
        if page.status in (R1Status.IGNORED, R1Status.NEEDS_HUMAN_TRIAGE) or not page.raw.so_phieu:
            return _single_item_handoff(page)

        so_phieu = page.raw.so_phieu
        page_num = page.raw.page_number or 1
        bucket = self._buckets.get(so_phieu)

        if bucket is None:
            bucket = _PhieuBucket()
            bucket.pages[page_num] = page
            self._buckets[so_phieu] = bucket
        elif page_num not in bucket.pages:
            bucket.pages[page_num] = page
        else:
            if _should_replace(bucket.pages[page_num], page):
                bucket.pages[page_num] = page
                bucket.revision += 1

        return self.assemble(so_phieu)

    def get(self, so_phieu: str) -> Optional[R1ToR2Handoff]:
        if so_phieu not in self._buckets:
            return None
        return self.assemble(so_phieu)

    def assemble(self, so_phieu: str) -> R1ToR2Handoff:
        bucket = self._buckets[so_phieu]
        ordered_page_nums = sorted(bucket.pages.keys())
        pages = [bucket.pages[n] for n in ordered_page_nums]

        total_pages = max(max((p.raw.total_pages or 1) for p in pages), max(ordered_page_nums))
        missing_pages = [n for n in range(1, total_pages + 1) if n not in bucket.pages]

        # Merge line items strictly in page order
        merged_items: list[R2LineItem] = []
        po_numbers: list[str] = []
        page_files: list[str] = []
        zalo_message_ids: list[str] = []
        collected_issues: list[ValidationIssue] = []

        for p in pages:
            page_files.append(p.source_file)
            if p.zalo_message_id:
                zalo_message_ids.append(p.zalo_message_id)
            for po in p.po_numbers:
                if po not in po_numbers:
                    po_numbers.append(po)
            for item in p.line_items:
                merged_items.append(
                    R2LineItem(
                        stt=item.stt,
                        sku=item.ma_hang,
                        name=item.ten_hang,
                        quantity=item.quantity,
                        raw_quantity=item.raw_quantity,
                        uom=item.uom,
                    )
                )
            for issue in p.issues:
                # Strip per-page MULTIPAGE_PENDING once all pages have arrived
                if not missing_pages and issue.code == R1ErrorCode.MULTIPAGE_PENDING:
                    continue
                collected_issues.append(issue)

        # Document-level seal resolution across all pages
        page_seal_statuses = [p.seal_status for p in pages]
        if SealStatus.VERIFIED in page_seal_statuses:
            doc_seal_status = SealStatus.VERIFIED
        elif missing_pages:
            doc_seal_status = SealStatus.PENDING_ALL_PAGES
        else:
            # All pages are present, none VERIFIED -> pick worst explicit seal status
            if SealStatus.NEEDS_REVIEW in page_seal_statuses:
                doc_seal_status = SealStatus.NEEDS_REVIEW
            elif SealStatus.INCOMPLETE_SEAL in page_seal_statuses:
                doc_seal_status = SealStatus.INCOMPLETE_SEAL
            else:
                doc_seal_status = SealStatus.MISSING_SEAL
                if not any(i.code == R1ErrorCode.SEAL_MISSING for i in collected_issues):
                    collected_issues.append(
                        ValidationIssue(
                            code=R1ErrorCode.SEAL_MISSING,
                            severity="ERROR",
                            message=(
                                f"All {total_pages} page(s) of Phiếu {so_phieu} received, "
                                "but no FreshMart+ 'ĐÃ NHẬN HÀNG' seal was found on any page."
                            ),
                        )
                    )

        has_blocking_extraction_error = any(
            i.code in _BLOCKING_EXTRACTION_CODES for i in collected_issues
        )

        if has_blocking_extraction_error or doc_seal_status == SealStatus.NEEDS_REVIEW:
            doc_status = R1Status.HOLD_REVIEW
        elif missing_pages:
            doc_status = R1Status.PENDING_PAGES
        elif doc_seal_status in (SealStatus.MISSING_SEAL, SealStatus.INCOMPLETE_SEAL):
            doc_status = R1Status.FLAG_NO_SEAL
        else:
            doc_status = R1Status.READY_FOR_R2

        # Pick best non-null header metadata across pages (usually page 1)
        delivery_note = next((p.delivery_note for p in pages if p.delivery_note), None)
        store_code = next((p.raw.store_code or p.caption.store_code for p in pages if p.raw.store_code or p.caption.store_code), None)
        store_name = next((p.raw.store_name for p in pages if p.raw.store_name), None)
        store_email = next((p.raw.store_email for p in pages if p.raw.store_email), None)
        delivery_date = next((p.raw.ngay_thuc_hien or p.caption.delivery_date for p in pages if p.raw.ngay_thuc_hien or p.caption.delivery_date), None)
        supplier_name = next((p.raw.supplier_name for p in pages if p.raw.supplier_name), None)

        dedup_issues: list[ValidationIssue] = []
        seen_issue_keys: set[tuple[R1ErrorCode, str]] = set()
        for issue in collected_issues:
            key = (issue.code, issue.message)
            if key not in seen_issue_keys:
                seen_issue_keys.add(key)
                dedup_issues.append(issue)

        error_codes = list(dict.fromkeys(issue.code for issue in dedup_issues))

        return R1ToR2Handoff(
            so_phieu=so_phieu,
            po_numbers=po_numbers,
            delivery_note=delivery_note,
            store_code=store_code,
            store_name=store_name,
            store_email=store_email,
            delivery_date=delivery_date,
            supplier_name=supplier_name,
            total_pages=total_pages,
            received_pages=ordered_page_nums,
            missing_pages=missing_pages,
            page_files=page_files,
            zalo_message_ids=zalo_message_ids,
            line_items=merged_items,
            seal_status=doc_seal_status,
            status=doc_status,
            error_codes=error_codes,
            issues=dedup_issues,
            revision=bucket.revision,
        )
