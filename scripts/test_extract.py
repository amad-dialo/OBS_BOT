"""CLI runner to test R1 VLM extraction, multi-page aggregation, & seal check on sample photos/PDFs.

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

from obs_r1.aggregator import PhieuAggregator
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
    aggregator = PhieuAggregator()
    files = collect_files(args.target)
    if not files:
        print(f"No supported files found in {args.target}", file=sys.stderr)
        return 1

    page_results = []
    handoffs_by_key: dict[str, dict] = {}
    standalone_handoffs: list[dict] = []

    for file_path in files:
        print(f"\n=== Processing Page: {file_path.name} ({extractor.provider}/{extractor.model}) ===")
        page_result = extractor.process(file_path, zalo_caption=args.caption)
        page_results.append(page_result.model_dump(mode="json"))

        handoff = aggregator.add_page(page_result)
        handoff_dict = handoff.model_dump(mode="json")
        if handoff.phieu_no:
            handoffs_by_key[handoff.phieu_no] = handoff_dict
        else:
            standalone_handoffs.append(handoff_dict)

        print(f"  Document Type : {page_result.raw.document_type.value}")
        print(f"  Page Status   : {page_result.status.value}")
        print(f"  Seal Status   : {page_result.seal_status.value}")
        print(f"  Dedup Key     : {page_result.dedup_key}")
        print(f"  PO Numbers    : {page_result.po_numbers} (Delivery Note: {page_result.delivery_note})")
        print(f"  Line Items    : {len(page_result.line_items)}")
        for item in page_result.line_items:
            print(f"    - [{item.ma_hang}] {item.ten_hang}: {item.quantity} {item.uom} (raw: {item.raw_quantity!r})")
        if page_result.issues:
            print("  Page Issues:")
            for issue in page_result.issues:
                print(f"    [{issue.severity}] {issue.code.value}: {issue.message}")

    all_handoffs = list(handoffs_by_key.values()) + standalone_handoffs
    print("\n=== Assembled R1 -> R2 Handoffs (phieu / phieu_lines) ===")
    for h in all_handoffs:
        print(
            f"  phieu_no={h['phieu_no']} | status={h['status']} | has_seal={h['has_seal']} "
            f"(seal_po_no={h['seal_po_no']}, seal_date={h['seal_date']}, sig={h['seal_has_signature']}) | "
            f"po_numbers={h['po_numbers']} | review_reasons={h['review_reasons']} | lines={len(h['lines'])}"
        )
        for line in h["lines"]:
            print(
                f"    - item_code={line['item_code']} | {line['item_text']} | "
                f"qty_received={line['qty_received']} {line['unit']} (qty_raw={line['qty_raw']!r})"
            )

    if args.out:
        payload = {"pages": page_results, "handoffs": all_handoffs}
        args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nSaved full JSON results to {args.out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
