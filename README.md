# OBS Accounting Automation — R1 VLM Extraction & Seal Check

Prototype module for **Routine R1** (OceanBlue Seafood → FreshMart+):
- Classifies Zalo group photos (`PHIEU_NHAP_KHO`, `OTHER_DOCUMENT`, `NON_DOCUMENT`, `UNREADABLE`)
- Extracts structured header, pagination (`Trang X / Y`), and line items with Vietnamese decimal normalization (`8,450` → `8.450`)
- Verifies the FreshMart+ red receiving seal (`ĐÃ NHẬN HÀNG`, store, PO/TO, date, and handwritten signature)
- Parses Zalo captions (`8412-10/12`), cross-checks fields, generates dedup keys (`so_phieu:pX`), and outputs a deterministic `TriageAction` (`ACCEPT`, `IGNORE`, `FLAG_NO_SEAL`, `HOLD_REVIEW`)

## Quick Start

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env
# Add your GEMINI_API_KEY (or OPENAI_API_KEY) to .env
```

### Run Unit Tests
```powershell
pytest
```

### Test on Sample Photos or PDFs
```powershell
python scripts/test_extract.py path/to/phieu_nhap_kho.pdf --caption "8412-10/12" --out result.json
```
