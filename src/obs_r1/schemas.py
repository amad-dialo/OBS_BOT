from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class DocumentType(str, Enum):
    PHIEU_NHAP_KHO = "PHIEU_NHAP_KHO"
    OTHER_DOCUMENT = "OTHER_DOCUMENT"
    NON_DOCUMENT = "NON_DOCUMENT"
    UNREADABLE = "UNREADABLE"


class SealStatus(str, Enum):
    VERIFIED = "VERIFIED"
    MISSING_SEAL = "MISSING_SEAL"
    INCOMPLETE_SEAL = "INCOMPLETE_SEAL"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class TriageAction(str, Enum):
    ACCEPT = "ACCEPT"                  # Ready for R2 (or waiting for remaining pages)
    IGNORE = "IGNORE"                  # Non-phiếu chatter/image in Zalo group
    FLAG_NO_SEAL = "FLAG_NO_SEAL"      # Extracted OK, but seal missing/incomplete -> flag OBS
    HOLD_REVIEW = "HOLD_REVIEW"        # Low confidence, unreadable, or cross-check mismatch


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
    """Schema returned directly by the Vision LLM."""
    document_type: DocumentType = Field(description="Classification of the image")
    is_blurry_or_cropped: bool = Field(description="True if critical fields are illegible or cut off")
    overall_confidence: float = Field(ge=0.0, le=1.0, description="Overall extraction confidence (0.0-1.0)")

    # Header fields (null when document_type != PHIEU_NHAP_KHO)
    so_phieu: Optional[str] = Field(default=None, description="Số Phiếu, e.g., '5209841720'")
    ngay_thuc_hien: Optional[date] = Field(default=None, description="Ngày thực hiện in YYYY-MM-DD format")
    so_don_hang: Optional[str] = Field(default=None, description="Số đơn hàng (PO number), e.g., '4204008914'")
    delivery_note: Optional[str] = Field(default=None, description="Delivery Note number, e.g., '0000004204008914'")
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
    code: str
    severity: str  # "INFO" | "WARNING" | "ERROR"
    message: str


class R1ExtractionResult(BaseModel):
    """Final validated output of the R1 extraction + seal-check module."""
    source_file: str
    provider: str
    model: str
    caption: ParsedCaption
    raw: PhieuExtractionRaw
    line_items: list[LineItemNormalized] = Field(default_factory=list)
    seal_status: SealStatus
    triage_action: TriageAction
    dedup_key: Optional[str] = Field(
        default=None,
        description="Deterministic key (so_phieu:page_number) for deduplicating retaken photos",
    )
    po_numbers: list[str] = Field(
        default_factory=list,
        description="Normalized PO number(s) for many-to-many phiếu ↔ PO linking",
    )
    issues: list[ValidationIssue] = Field(default_factory=list)
