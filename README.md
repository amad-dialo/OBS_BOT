# OBS Accounting Automation — R1 Zalo Intake, VLM Extraction & Seal Check

Module **Routine R1** for OceanBlue Seafood (OBS) → FreshMart+:

```
ZaloWebPoller (Playwright, persistent profile, QR expiry alert)
   └─► group_zalo_messages (albums + detached captions ±120s same-sender)
         └─► PhieuVLMExtractor (Gemini / OpenAI structured JSON + seal check)
               └─► validate_and_triage (8,450 -> 8450, strict PO vs Delivery Note, OTHER_DOCUMENT -> human review)
                     └─► PhieuAggregator (group multi-page by Số Phiếu, check seal at document level, handle retakes)
                           └─► R1ToR2Handoff (canonical R2 contract & R1ErrorCode enums)
```

## Key Capabilities
- **Zalo Web Poller (`zalo_poller.py`)**: Persistent Playwright session polling every 30 min during working hours (06:00–20:00 ICT) with QR-login expiry screenshot & alert hook.
- **Zalo Intake Grouping (`zalo_intake.py`)**: Expands multi-photo albums and pairs detached text-only captions (`8412-10/12`) sent shortly before/after by the same sender.
- **VLM Extraction & Validation (`extractor.py`, `validator.py`)**:
  - Parses FreshMart+ thousands-comma quantities (`"8,450"` → `8450`, `"12,000"` → `12000`).
  - Separates `po_numbers` (strictly `Số đơn hàng`) from `delivery_note` so R2 never waits on a non-existent PO.
  - Routes `OTHER_DOCUMENT` (return slips, invoices) to `NEEDS_HUMAN_TRIAGE` instead of ignoring; ignores only `NON_DOCUMENT` chatter.
- **Multi-Page Assembly & Retakes (`aggregator.py`)**: Groups pages by `Số Phiếu`, verifies the `"ĐÃ NHẬN HÀNG"` seal across the whole document (typically stamped on the last page), and replaces retaken or late re-sent photos cleanly with a `revision` counter.

## Quick Start

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
# Optional for Zalo Web browser automation:
# pip install -e ".[zalo]" ; playwright install chromium

copy .env.example .env
# Add your GEMINI_API_KEY (or OPENAI_API_KEY) to .env
```

### Run Unit Tests
```powershell
pytest -v
```

### Test on Sample Photos or PDFs
```powershell
python scripts/test_extract.py path/to/phieu_nhap_kho.pdf --caption "8412-10/12" --out result.json
```
