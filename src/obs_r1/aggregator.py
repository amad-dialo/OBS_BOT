from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from obs_r1.schemas import (
    DocumentType,
    R1ErrorCode,
    R1PageResult,
    R1Status,
    R1ToR2Handoff,
    R2LineItem,
    SealExtraction,
    SealStatus,
    ValidationIssue,
)
from obs_r1.state_store import SQLiteStateStore
from obs_r1.validator import normalize_po_single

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
        and R1ErrorCode.IMAGE_UNREADABLE not in {i.code for i in page.issues}
    )


_DEFAULT_TZ = timezone(timedelta(hours=7))


def _as_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=_DEFAULT_TZ)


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

    if incoming_seal >= existing_seal and (incoming_usable or not existing_usable):
        if existing.received_at is None or incoming.received_at is None:
            return True
        return _as_aware(incoming.received_at) >= _as_aware(existing.received_at)

    return False


def _pick_best_seal_page(pages: list[R1PageResult]) -> Optional[R1PageResult]:
    """Return the page holding the strongest seal (VERIFIED > NEEDS_REVIEW > INCOMPLETE > any)."""
    sealed = [p for p in pages if p.raw.seal and p.raw.seal.has_seal]
    if not sealed:
        return None
    return max(sealed, key=lambda p: _SEAL_STRENGTH_RANK[p.seal_status])


def _extract_seal_fields(seal: Optional[SealExtraction]) -> tuple[bool, Optional[str], Any, Optional[str], bool]:
    if seal is None or not seal.has_seal:
        return False, None, None, None, False
    seal_po_no = normalize_po_single(seal.stamp_po_number) or seal.stamp_po_number
    return (
        True,
        seal_po_no,
        seal.stamp_date,
        seal.stamp_store,
        bool(seal.has_handwritten_signature),
    )


def _single_item_handoff(page: R1PageResult) -> R1ToR2Handoff:
    """Build a standalone handoff for REJECTED, OTHER_DOCUMENT, or unkeyed NEEDS_REVIEW pages."""
    lines = [
        R2LineItem(
            stt=item.stt,
            item_code=item.ma_hang,
            item_text=item.ten_hang,
            unit=item.uom,
            qty_raw=item.raw_quantity,
            qty_received=item.quantity,
        )
        for item in page.line_items
    ]
    review_reasons = list(
        dict.fromkeys(
            issue.code for issue in page.issues if issue.severity in ("WARNING", "ERROR")
        )
    )
    has_seal, seal_po_no, seal_date, seal_store, seal_sig = _extract_seal_fields(page.raw.seal)
    extraction = page.raw_model_response or page.raw.model_dump(mode="json")

    return R1ToR2Handoff(
        phieu_no=page.raw.so_phieu,
        po_numbers=list(page.po_numbers),
        delivery_note=page.delivery_note,
        supplier=page.raw.supplier_name,
        store_code=page.raw.store_code or page.caption.store_code,
        store_name=page.raw.store_name,
        store_email=page.raw.store_email,
        delivery_date=page.raw.ngay_thuc_hien or page.caption.delivery_date,
        caption_store_code=page.caption.store_code,
        caption_date=page.caption.delivery_date,
        has_seal=has_seal,
        seal_po_no=seal_po_no,
        seal_date=seal_date,
        seal_store=seal_store,
        seal_has_signature=seal_sig,
        seal_status=page.seal_status,
        status=page.status,
        review_reasons=review_reasons,
        extraction=extraction,
        model=page.model,
        image_path=page.source_file,
        page_files=[page.source_file],
        total_pages=page.raw.total_pages or 1,
        received_pages=[page.raw.page_number or 1] if page.raw.so_phieu else [],
        missing_pages=[],
        zalo_message_ids=[page.zalo_message_id] if page.zalo_message_id else [],
        revision=1,
        lines=lines,
        issues=list(page.issues),
    )


class PhieuAggregator:
    """Groups multi-page Phiếu Nhập Kho by Số Phiếu, persists state to SQLite, and emits R2 handoffs."""

    def __init__(self, state_store: Optional[SQLiteStateStore] = None) -> None:
        self._state_store = state_store
        self._buckets: dict[str, _PhieuBucket] = {}
        if self._state_store is not None:
            for phieu_no, (revision, pages) in self._state_store.load_all_pages().items():
                self._buckets[phieu_no] = _PhieuBucket(pages=pages, revision=revision)

    def add_page(self, page: R1PageResult) -> R1ToR2Handoff:
        """Add an extracted page, persist if configured, and return updated R1ToR2Handoff."""
        if (
            page.status == R1Status.REJECTED
            or page.raw.document_type == DocumentType.OTHER_DOCUMENT
            or not page.raw.so_phieu
        ):
            return _single_item_handoff(page)

        phieu_no = page.raw.so_phieu
        page_num = page.raw.page_number or 1
        bucket = self._buckets.get(phieu_no)
        persisted_change = False

        if bucket is None:
            bucket = _PhieuBucket()
            bucket.pages[page_num] = page
            self._buckets[phieu_no] = bucket
            persisted_change = True
        elif page_num not in bucket.pages:
            bucket.pages[page_num] = page
            persisted_change = True
        elif _should_replace(bucket.pages[page_num], page):
            bucket.pages[page_num] = page
            bucket.revision += 1
            persisted_change = True

        if persisted_change and self._state_store is not None:
            self._state_store.save_page(
                phieu_no=phieu_no,
                page_number=page_num,
                revision=bucket.revision,
                page=bucket.pages[page_num],
            )

        return self.assemble(phieu_no)

    def get(self, phieu_no: str) -> Optional[R1ToR2Handoff]:
        if phieu_no not in self._buckets:
            return None
        return self.assemble(phieu_no)

    def assemble(self, phieu_no: str) -> R1ToR2Handoff:
        bucket = self._buckets[phieu_no]
        ordered_page_nums = sorted(bucket.pages.keys())
        pages = [bucket.pages[n] for n in ordered_page_nums]

        total_pages = max(max((p.raw.total_pages or 1) for p in pages), max(ordered_page_nums))
        missing_pages = [n for n in range(1, total_pages + 1) if n not in bucket.pages]

        merged_lines: list[R2LineItem] = []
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
                merged_lines.append(
                    R2LineItem(
                        stt=item.stt,
                        item_code=item.ma_hang,
                        item_text=item.ten_hang,
                        unit=item.uom,
                        qty_raw=item.raw_quantity,
                        qty_received=item.quantity,
                    )
                )
            for issue in p.issues:
                if not missing_pages and issue.code == R1ErrorCode.MULTIPAGE_PENDING:
                    continue
                collected_issues.append(issue)

        # Document-level seal resolution across all pages
        page_seal_statuses = [p.seal_status for p in pages]
        if SealStatus.VERIFIED in page_seal_statuses:
            doc_seal_status = SealStatus.VERIFIED
        elif missing_pages:
            doc_seal_status = SealStatus.PENDING_ALL_PAGES
        elif SealStatus.NEEDS_REVIEW in page_seal_statuses:
            doc_seal_status = SealStatus.NEEDS_REVIEW
        elif SealStatus.INCOMPLETE_SEAL in page_seal_statuses:
            doc_seal_status = SealStatus.INCOMPLETE_SEAL
        else:
            doc_seal_status = SealStatus.MISSING_SEAL
            if not any(i.code == R1ErrorCode.FLAG_NO_SEAL for i in collected_issues):
                collected_issues.append(
                    ValidationIssue(
                        code=R1ErrorCode.FLAG_NO_SEAL,
                        severity="ERROR",
                        message=(
                            f"All {total_pages} page(s) of Phiếu {phieu_no} received, "
                            "but no FreshMart+ 'ĐÃ NHẬN HÀNG' seal was found on any page."
                        ),
                    )
                )

        best_seal_page = _pick_best_seal_page(pages)
        has_seal, seal_po_no, seal_date, seal_store, seal_sig = _extract_seal_fields(
            best_seal_page.raw.seal if best_seal_page else None
        )

        # Deduplicate issues
        dedup_issues: list[ValidationIssue] = []
        seen_issue_keys: set[tuple[R1ErrorCode, str]] = set()
        for issue in collected_issues:
            key = (issue.code, issue.message)
            if key not in seen_issue_keys:
                seen_issue_keys.add(key)
                dedup_issues.append(issue)

        review_reasons: list[R1ErrorCode] = []
        for issue in dedup_issues:
            is_review_worthy = issue.severity in ("WARNING", "ERROR") or (
                missing_pages and issue.code == R1ErrorCode.MULTIPAGE_PENDING
            )
            if is_review_worthy and issue.code not in review_reasons:
                review_reasons.append(issue.code)

        if missing_pages or review_reasons or doc_seal_status != SealStatus.VERIFIED:
            doc_status = R1Status.NEEDS_REVIEW
        else:
            doc_status = R1Status.EXTRACTED

        # Pick header metadata across pages (usually page 1)
        delivery_note = next((p.delivery_note for p in pages if p.delivery_note), None)
        supplier = next((p.raw.supplier_name for p in pages if p.raw.supplier_name), None)
        store_code = next((p.raw.store_code for p in pages if p.raw.store_code), None)
        store_name = next((p.raw.store_name for p in pages if p.raw.store_name), None)
        store_email = next((p.raw.store_email for p in pages if p.raw.store_email), None)
        delivery_date = next((p.raw.ngay_thuc_hien for p in pages if p.raw.ngay_thuc_hien), None)
        caption_store_code = next((p.caption.store_code for p in pages if p.caption.store_code), None)
        caption_date = next((p.caption.delivery_date for p in pages if p.caption.delivery_date), None)

        if total_pages == 1 and len(pages) == 1:
            extraction: dict[str, Any] = pages[0].raw_model_response or pages[0].raw.model_dump(mode="json")
        else:
            extraction = {
                "pages": {
                    str(n): (bucket.pages[n].raw_model_response or bucket.pages[n].raw.model_dump(mode="json"))
                    for n in ordered_page_nums
                }
            }

        return R1ToR2Handoff(
            phieu_no=phieu_no,
            po_numbers=po_numbers,
            delivery_note=delivery_note,
            supplier=supplier,
            store_code=store_code,
            store_name=store_name,
            store_email=store_email,
            delivery_date=delivery_date,
            caption_store_code=caption_store_code,
            caption_date=caption_date,
            has_seal=has_seal,
            seal_po_no=seal_po_no,
            seal_date=seal_date,
            seal_store=seal_store,
            seal_has_signature=seal_sig,
            seal_status=doc_seal_status,
            status=doc_status,
            review_reasons=review_reasons,
            extraction=extraction,
            model=pages[-1].model,
            image_path=page_files[0] if page_files else None,
            page_files=page_files,
            total_pages=total_pages,
            received_pages=ordered_page_nums,
            missing_pages=missing_pages,
            zalo_message_ids=zalo_message_ids,
            revision=bucket.revision,
            lines=merged_lines,
            issues=dedup_issues,
        )
