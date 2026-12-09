# OBS Accounting Automation — R1 Zalo Intake, VLM Extraction & Seal Check

Module **Routine R1** for OceanBlue Seafood (OBS) → FreshMart+, aligned 1:1 with the R2 `phieu` and `phieu_lines` schema:

```
ZaloWebPoller (Playwright, persistent profile, SQLite dedup, full-res download, resilient backoff)
   └─► group_zalo_messages (albums + detached captions ±120s same-sender)
         └─► PhieuVLMExtractor (Gemini / OpenAI with timeout, retry, & verbatim JSON capture)
               └─► validate_and_triage (',' & '.' thousands parsing, seal date/store/PO, OBS supplier check)
                     └─► PhieuAggregator + SQLiteStateStore (durable multi-page assembly & retakes)
                           └─► R1ToR2Handoff (exact R2 `phieu` + `phieu_lines` contract)
```

## R1 → R2 Contract Alignment (`phieu` / `phieu_lines`)
- **`phieu` (`R1ToR2Handoff`)**: `phieu_no`, `po_numbers` (never Delivery Note), `delivery_note`, `supplier`, `store_code`, `delivery_date`, `caption_store_code`, `caption_date`, `has_seal`, `seal_po_no`, `seal_date`, `seal_has_signature`, `status` (`extracted` / `needs_review` / `confirmed` / `rejected`), `review_reasons` (`FLAG_NO_SEAL`, `STORE_MISMATCH`, `NO_PO_NUMBER`, `SEAL_PO_MISMATCH`, `SEAL_DATE_MISMATCH`, `SEAL_STORE_MISMATCH`, `SUPPLIER_NOT_OBS`, ...), `extraction` (raw model JSON), `model`, `image_path`.
- **`phieu_lines` (`R2LineItem`)**: `item_code`, `item_text`, `unit`, `qty_raw`, `qty_received`.

## Zalo Poller Notes
- Message timestamps are parsed from Zalo DOM attributes / time labels (`parse_zalo_timestamp`), not wall-clock polling time.
- Images are fetched via full-res URL / lightbox viewer (`_download_original_image`) rather than thumbnail screenshots.
- Dedup state and multi-page buckets are persisted in SQLite (`SQLiteStateStore`).
- **Important:** Zalo Web DOM selectors change periodically — run once with `headless=False` against your live Zalo session to verify selectors before unattended deployment.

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
