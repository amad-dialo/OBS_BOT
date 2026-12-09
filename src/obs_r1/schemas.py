from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class DocumentType(str, Enum):
    PHIEU_NHAP_KHO = "PHIEU_NHAP_KHO"
    OTHER_DOCUMENT = "OTHER_DOCUMENT"  # e.g. phiếu trả hàng, hoá đơn -> route to human review
    NON_DOCUMENT = "NON_DOCUMENT"      # chatter, trucks, seafood boxes -> ignore
    UNREADABLE = "UNREADABLE"


class SealStatus(str, Enum):
    VERIFIED = "VERIFIED"
    MISSING_SEAL = "MISSING_SEAL"
    INCOMPLETE_SEAL = "INCOMPLETE_SEAL"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    PENDING_ALL_PAGES = "PENDING_ALL_PAGES"  # Multi-page phiếu waiting for remaining pages


class R1Status(str, Enum):
    """Canonical R1 status shared with R2 and the OBS review queue."""
    READY_FOR_R2 = "READY_FOR_R2"              # All pages present, valid extraction, seal verified
    PENDING_PAGES = "PENDING_PAGES"            # Multi-page phiếu; waiting for remaining page(s)
    FLAG_NO_SEAL = "FLAG_NO_SEAL"              # Complete phiếu, but seal missing/incomplete -> notify OBS
    HOLD_REVIEW = "HOLD_REVIEW"                # Unreadable, low confidence, or field mismatch -> Minh reviews
    NEEDS_HUMAN_TRIAGE = "NEEDS_HUMAN_TRIAGE"  # OTHER_DOCUMENT (phiếu trả hàng, hoá đơn, etc.) -> human reviews
    IGNORED = "IGNORED"                        # NON_DOCUMENT chatter/photos


class R1ErrorCode(str, Enum):
    """Canonical error/warning codes for R1 -> R2 handoff and UI badges."""
    NON_PHIEU_IGNORED = "R1_NON_PHIEU_IGNORED"
    OTHER_DOCUMENT_FOR_REVIEW = "R1_OTHER_DOCUMENT_FOR_REVIEW"
    IMAGE_UNREADABLE = "R1_IMAGE_UNREADABLE"
    INVALID_QUANTITY = "R1_INVALID_QUANTITY"
    NO_LINE_ITEMS = "R1_NO_LINE_ITEMS"
    MISSING_SO_PHIEU = "R1_MISSING_SO_PHIEU"
    MISSING_PO = "R1_MISSING_PO"
    LOW_EXTRACTION_CONFIDENCE = "R1_LOW_EXTRACTION_CONFIDENCE"
    CAPTION_MISSING_OR_UNPARSED = "R1_CAPTION_MISSING_OR_UNPARSED"
    CAPTION_STORE_MISMATCH = "R1_CAPTION_STORE_MISMATCH"
    CAPTION_DATE_MISMATCH = "R1_CAPTION_DATE_MISMATCH"
    MULTIPAGE_PENDING = "R1_MULTIPAGE_PENDING"
    SEAL_MISSING = "R1_SEAL_MISSING"
    SEAL_TEXT_MISMATCH = "R1_SEAL_TEXT_MISMATCH"
    SEAL_NO_SIGNATURE = "R1_SEAL_NO_SIGNATURE"
    SEAL_PO_MISMATCH = "R1_SEAL_PO_MISMATCH"
    SEAL_LOW_CONFIDENCE = "R1_SEAL_LOW_CONFIDENCE"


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
    """Canonical line-item contract expected by R2 Three-Way Match."""
    stt: Optional[int] = None
    sku: str = Field(description="FreshMart+ item code (Mã hàng)")
    name: str = Field(description="Item description (Tên hàng)")
    quantity: Optional[Decimal] = Field(default=None, description="Normalized numeric quantity")
    raw_quantity: str = Field(description="Original printed quantity string")
    uom: str = Field(description="Unit of measure (ĐVT)")


class R1ToR2Handoff(BaseModel):
    """Canonical document-level output contract from R1 -> R2 (after multi-page assembly)."""
    so_phieu: Optional[str] = None
    po_numbers: list[str] = Field(
        default_factory=list,
        description="Strictly PO number(s) from Số đơn hàng for N:M phiếu ↔ PO linking",
    )
    delivery_note: Optional[str] = None
    store_code: Optional[str] = None
    store_name: Optional[str] = None
    store_email: Optional[str] = None
    delivery_date: Optional[date] = None
    supplier_name: Optional[str] = None

    total_pages: int = 1
    received_pages: list[int] = Field(default_factory=list)
    missing_pages: list[int] = Field(default_factory=list)
    page_files: list[str] = Field(default_factory=list)
    zalo_message_ids: list[str] = Field(default_factory=list)

    line_items: list[R2LineItem] = Field(default_factory=list)
    seal_status: SealStatus
    status: R1Status
    error_codes: list[R1ErrorCode] = Field(default_factory=list)
    issues: list[ValidationIssue] = Field(default_factory=list)
    revision: int = Field(default=1, description="Increments when a photo is retaken or a phiếu is re-sent later")


# Backward-compatible alias
R1ExtractionResult = R1PageResult
