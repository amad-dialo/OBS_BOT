from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class DocumentType(str, Enum):
    PHIEU_NHAP_KHO = "PHIEU_NHAP_KHO"
    OTHER_DOCUMENT = "OTHER_DOCUMENT"  # e.g. phiếu trả hàng, hoá đơn -> route to human review
    NON_DOCUMENT = "NON_DOCUMENT"      # chatter, trucks, seafood boxes -> rejected/ignored
    UNREADABLE = "UNREADABLE"


class SealStatus(str, Enum):
    VERIFIED = "VERIFIED"
    MISSING_SEAL = "MISSING_SEAL"
    INCOMPLETE_SEAL = "INCOMPLETE_SEAL"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    PENDING_ALL_PAGES = "PENDING_ALL_PAGES"  # Multi-page phiếu waiting for remaining pages


class R1Status(str, Enum):
    """Canonical R1 status aligned 1:1 with R2 `phieu.status`."""
    EXTRACTED = "extracted"          # Complete, valid, seal & supplier verified -> ready for R2
    NEEDS_REVIEW = "needs_review"    # Missing seal, mismatches, low confidence, pending pages, or other doc
    CONFIRMED = "confirmed"          # Reserved for human confirmation on dashboard
    REJECTED = "rejected"            # NON_DOCUMENT chatter/photos


class R1ErrorCode(str, Enum):
    """Canonical `review_reasons` codes shared between R1 and R2."""
    FLAG_NO_SEAL = "FLAG_NO_SEAL"
    STORE_MISMATCH = "STORE_MISMATCH"
    NO_PO_NUMBER = "NO_PO_NUMBER"
    SEAL_PO_MISMATCH = "SEAL_PO_MISMATCH"
    SEAL_DATE_MISMATCH = "SEAL_DATE_MISMATCH"
    SEAL_STORE_MISMATCH = "SEAL_STORE_MISMATCH"
    SUPPLIER_NOT_OBS = "SUPPLIER_NOT_OBS"

    # Supporting R1 diagnostic codes
    SEAL_NO_SIGNATURE = "SEAL_NO_SIGNATURE"
    SEAL_TEXT_MISMATCH = "SEAL_TEXT_MISMATCH"
    SEAL_LOW_CONFIDENCE = "SEAL_LOW_CONFIDENCE"
    CAPTION_DATE_MISMATCH = "CAPTION_DATE_MISMATCH"
    CAPTION_MISSING_OR_UNPARSED = "CAPTION_MISSING_OR_UNPARSED"
    LOW_EXTRACTION_CONFIDENCE = "LOW_EXTRACTION_CONFIDENCE"
    IMAGE_UNREADABLE = "IMAGE_UNREADABLE"
    INVALID_QUANTITY = "INVALID_QUANTITY"
    NO_LINE_ITEMS = "NO_LINE_ITEMS"
    MISSING_PHIEU_NO = "MISSING_PHIEU_NO"
    MULTIPAGE_PENDING = "MULTIPAGE_PENDING"
    OTHER_DOCUMENT_FOR_REVIEW = "OTHER_DOCUMENT_FOR_REVIEW"
    NON_PHIEU_IGNORED = "NON_PHIEU_IGNORED"


class LineItemRaw(BaseModel):
    stt: Optional[int] = Field(default=None, description="Line sequence number (STT), e.g., 10, 20, 30")
    ma_hang: str = Field(description="FreshMart+ item code (Mã hàng), e.g., 10824109")
    ten_hang: str = Field(description="Item description (Tên hàng)")
    raw_quantity: str = Field(description="Exact quantity text as printed on document, e.g., '8,450'")
    uom: str = Field(description="Unit of measure (ĐVT), e.g., KILOGRAM, KHAY")


class LineItemNormalized(LineItemRaw):
    quantity: Optional[Decimal] = Field(default=None, description="Parsed numeric quantity")


class SealExtraction(BaseModel):
    has_seal: bool = Field(description="True if the red/ink receiving stamp is visibly present on the page")
    stamp_text_matched: bool = Field(description="True if the stamp reads 'ĐÃ NHẬN HÀNG'")
    stamp_store: Optional[str] = Field(default=None, description="Store name inside the stamp, e.g., 'FM+ HBT 142 NGUYỄN DU'")
    stamp_po_number: Optional[str] = Field(default=None, description="PO/TO number written/stamped inside the seal")
    stamp_date: Optional[date] = Field(default=None, description="Date inside the stamp in YYYY-MM-DD format")
    has_handwritten_signature: bool = Field(description="True if a handwritten receiver signature is visible inside/near the stamp")
    seal_confidence: float = Field(ge=0.0, le=1.0, description="Confidence in seal verification (0.0-1.0)")
    seal_notes: Optional[str] = Field(default=None, description="Any issues: faded stamp, cropped signature, smeared ink, etc.")


class PhieuExtractionRaw(BaseModel):
    """Schema returned directly by the Vision LLM for a single photo/page."""
    document_type: DocumentType = Field(description="Classification of the image")
    is_blurry_or_cropped: bool = Field(description="True if critical fields are illegible or cut off")
    overall_confidence: float = Field(ge=0.0, le=1.0, description="Overall extraction confidence (0.0-1.0)")

    # Header fields (null when document_type != PHIEU_NHAP_KHO)
    so_phieu: Optional[str] = Field(default=None, description="Số Phiếu, e.g., '5209841720'")
    ngay_thuc_hien: Optional[date] = Field(default=None, description="Ngày thực hiện in YYYY-MM-DD format")
    so_don_hang: Optional[str] = Field(default=None, description="Số đơn hàng (PO number), e.g., '4204008914'")
    delivery_note: Optional[str] = Field(default=None, description="Delivery Note number, kept separate from PO")
    store_code: Optional[str] = Field(default=None, description="4-digit store code from Cửa hàng / kho, e.g., '8412'")
    store_name: Optional[str] = Field(default=None, description="Full Cửa hàng / kho string")
    store_email: Optional[str] = Field(default=None, description="Store email on the phiếu, e.g., 'kho.8412@freshmart.vn'")
    nhom_mua_hang: Optional[str] = Field(default=None, description="Nhóm mua hàng")
    supplier_name: Optional[str] = Field(default=None, description="Nhà cung cấp")

    # Pagination (crucial for multi-photo phiếu in Zalo)
    page_number: Optional[int] = Field(default=None, description="Current page from 'Trang X / Y'")
    total_pages: Optional[int] = Field(default=None, description="Total pages from 'Trang X / Y'")

    # Line items & seal
    line_items: list[LineItemRaw] = Field(default_factory=list)
    seal: Optional[SealExtraction] = Field(default=None)
    notes: Optional[str] = Field(default=None, description="Any extraction warnings or anomalies")


class ParsedCaption(BaseModel):
    raw_caption: Optional[str] = None
    store_code: Optional[str] = None
    delivery_date: Optional[date] = None
    parse_success: bool = False


class ValidationIssue(BaseModel):
    code: R1ErrorCode
    severity: str  # "INFO" | "WARNING" | "ERROR"
    message: str


class R1PageResult(BaseModel):
    """Validated result for a SINGLE extracted photo/page before multi-page assembly."""
    source_file: str
    zalo_message_id: Optional[str] = None
    received_at: Optional[datetime] = None
    provider: str
    model: str
    caption: ParsedCaption
    raw: PhieuExtractionRaw
    raw_model_response: Optional[dict[str, Any]] = Field(
        default=None,
        description="Verbatim JSON payload returned by the Vision LLM",
    )
    line_items: list[LineItemNormalized] = Field(default_factory=list)
    seal_status: SealStatus
    status: R1Status
    dedup_key: Optional[str] = Field(
        default=None,
        description="Deterministic key (so_phieu:p{page_number}) for deduplicating retaken photos",
    )
    po_numbers: list[str] = Field(
        default_factory=list,
        description="PO number(s) strictly from Số đơn hàng (never Delivery Note)",
    )
    delivery_note: Optional[str] = Field(
        default=None,
        description="Delivery Note kept strictly separate from po_numbers",
    )
    issues: list[ValidationIssue] = Field(default_factory=list)


class R2LineItem(BaseModel):
    """Canonical line-item contract aligned 1:1 with R2 `phieu_lines` table."""
    stt: Optional[int] = None
    item_code: str = Field(description="FreshMart+ item code (Mã hàng)")
    item_text: str = Field(description="Item description (Tên hàng)")
    unit: str = Field(description="Unit of measure (ĐVT)")
    qty_raw: str = Field(description="Original printed quantity string, e.g., '8,450'")
    qty_received: Optional[Decimal] = Field(default=None, description="Normalized numeric quantity, e.g., 8450")


class R1ToR2Handoff(BaseModel):
    """Canonical document-level output contract aligned 1:1 with R2 `phieu` + `phieu_lines`."""
    phieu_no: Optional[str] = Field(default=None, description="Unique Số Phiếu key")
    po_numbers: list[str] = Field(
        default_factory=list,
        description="Strictly PO number(s) from Số đơn hàng (never Delivery Note)",
    )
    delivery_note: Optional[str] = None
    supplier: Optional[str] = None
    store_code: Optional[str] = None
    store_name: Optional[str] = None
    store_email: Optional[str] = None
    delivery_date: Optional[date] = None
    caption_store_code: Optional[str] = None
    caption_date: Optional[date] = None

    has_seal: bool = False
    seal_po_no: Optional[str] = None
    seal_date: Optional[date] = None
    seal_store: Optional[str] = None
    seal_has_signature: bool = False
    seal_status: SealStatus

    status: R1Status
    review_reasons: list[R1ErrorCode] = Field(default_factory=list)
    extraction: Optional[dict[str, Any]] = Field(
        default=None,
        description="Raw JSON returned by the model (single dict for 1-page, or {'pages': ...} for multi-page)",
    )
    model: str
    image_path: Optional[str] = Field(default=None, description="Primary/first page image path")

    page_files: list[str] = Field(default_factory=list)
    total_pages: int = 1
    received_pages: list[int] = Field(default_factory=list)
    missing_pages: list[int] = Field(default_factory=list)
    zalo_message_ids: list[str] = Field(default_factory=list)
    revision: int = Field(default=1, description="Increments when a photo is retaken or a phiếu is re-sent later")

    lines: list[R2LineItem] = Field(default_factory=list)
    issues: list[ValidationIssue] = Field(default_factory=list)


# Backward-compatible alias
R1ExtractionResult = R1PageResult
