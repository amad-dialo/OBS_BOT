"""CLI runner to test R1 VLM extraction & seal check on sample Phiếu Nhập Kho photos/PDFs.

Usage:
    python scripts/test_extract.py path/to/phieu.pdf --caption "8412-10/12"
    python scripts/test_extract.py path/to/folder_of_photos/ --provider gemini
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Allow running directly without editable install
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from obs_r1.extractor import PhieuVLMExtractor

SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}


def collect_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    if target.is_dir():
        return sorted(p for p in target.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS)
    raise FileNotFoundError(f"Path not found: {target}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Test OBS R1 Phiếu Nhập Kho VLM extraction & seal check.")
    parser.add_argument("target", type=Path, help="Path to an image/PDF file or a directory of sample photos")
    parser.add_argument("--caption", type=str, default=None, help="Simulated Zalo caption, e.g. '8412-10/12'")
    parser.add_argument("--provider", choices=["gemini", "openai"], default=None, help="Override VLM_PROVIDER")
    parser.add_argument("--model", type=str, default=None, help="Override VLM model name")
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON output file path")
    args = parser.parse_args()

    extractor = PhieuVLMExtractor(provider=args.provider, model=args.model)
    files = collect_files(args.target)
    if not files:
        print(f"No supported files found in {args.target}", file=sys.stderr)
        return 1

    results = []
    for file_path in files:
        print(f"\n=== Processing: {file_path.name} ({extractor.provider}/{extractor.model}) ===")
        result = extractor.process(file_path, zalo_caption=args.caption)
        results.append(result.model_dump(mode="json"))

        print(f"  Document Type : {result.raw.document_type.value}")
        print(f"  Triage Action : {result.triage_action.value}")
        print(f"  Seal Status   : {result.seal_status.value}")
        print(f"  Dedup Key     : {result.dedup_key}")
        print(f"  PO Numbers    : {result.po_numbers}")
        print(f"  Line Items    : {len(result.line_items)}")
        for item in result.line_items:
            print(f"    - [{item.ma_hang}] {item.ten_hang}: {item.quantity} {item.uom} (raw: {item.raw_quantity!r})")
        if result.issues:
            print("  Issues:")
            for issue in result.issues:
                print(f"    [{issue.severity}] {issue.code}: {issue.message}")

    if args.out:
        args.out.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nSaved full JSON results to {args.out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
