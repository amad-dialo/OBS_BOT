"""R2 — three-way match: đơn AMIS  vs  PO portal FreshMart+  vs  phiếu nhập kho (từ R1).

File này là LOGIC THUẦN: không đọc web, không đọc DB, không gửi gì. Nhận dữ liệu -> trả kết quả.
Nhờ vậy test được bằng dữ liệu giả và kế toán đọc luật được. (Đọc/ghi DB nằm ở run_r2.py.)

Kết quả cho mỗi PO:
  MATCH         3 nguồn khớp                      -> đề xuất xuất hoá đơn + gửi email
  AUTO_CORRECT  lệch nhưng giá trị đúng đã rõ    -> đề xuất sửa đơn AMIS, rồi xuất hoá đơn
  HOLD          lệch và không rõ đúng/sai          -> hỏi Minh / kế toán
  WAITING       chưa đủ dữ liệu (chưa có phiếu)   -> chờ lần chạy sau, không ghi kết quả
"""
from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

# ---------------- Dữ liệu vào ----------------
# item_code = MÃ HÀNG FRESHMART+ (in trên phiếu và PO). Dòng AMIS phải được map sang mã này
# qua bảng items (sku AMIS <-> fm_code); dòng chưa map có item_code=None -> HOLD.


@dataclass
class Line:
    item_code: str | None
    item_text: str
    qty: float | None
    unit_price: float | None = None
    unclear: bool = False       # chỉ dùng cho phiếu: R1 báo số khó đọc


@dataclass
class AmisOrder:
    order_no: str
    store_code: str | None
    order_date: date | None
    lines: list[Line]


@dataclass
class PortalPO:
    po_no: str
    store_code: str | None
    po_date: date | None
    lines: list[Line]


@dataclass
class Phieu:
    phieu_no: str
    store_code: str | None
    delivery_date: date | None
    review_reasons: list[str]   # mã lý do từ R1
    has_seal: bool
    seal_has_signature: bool
    lines: list[Line]
    image_path: str | None = None


# ---------------- Kết quả ----------------

@dataclass
class Correction:
    item_code: str
    field: str                  # 'qty' | 'unit_price'
    old: float | None
    new: float
    reason: str


@dataclass
class LineResult:
    item_code: str | None
    item_text: str
    amis: float | None
    portal: float | None
    phieu: float | None
    bill_qty: float | None      # số sẽ lên hoá đơn
    unit_price: float | None
    status: str                 # OK | CORRECTED | HOLD
    note: str = ""


@dataclass
class MatchResult:
    po_no: str
    outcome: str
    reasons: list[str] = field(default_factory=list)
    lines: list[LineResult] = field(default_factory=list)
    corrections: list[Correction] = field(default_factory=list)
    amis_order_no: str | None = None
    invoice_total: float | None = None
    amount_change: float = 0.0

    def to_json(self) -> dict:
        return asdict(self)


def load_rules(path: str | Path | None = None) -> dict:
    path = Path(path) if path else Path(__file__).with_name("rules.toml")
    return tomllib.loads(path.read_text(encoding="utf-8"))


# Lý do từ R1 KHÔNG chặn việc đối chiếu (dấu được xử lý riêng ở bước gửi phiếu)
SEAL_ONLY_REASONS = ("FLAG_NO_SEAL", "SEAL_NO_SIGNATURE")


def _sum(lines: list[Line], code: str) -> tuple[float | None, bool, float | None]:
    """Cộng số lượng theo mã hàng. Trả (qty, có_dòng_khó_đọc, đơn_giá đầu tiên)."""
    rows = [l for l in lines if l.item_code == code]
    if not rows:
        return None, False, None
    unclear = any(l.unclear or l.qty is None for l in rows)
    qty = sum(l.qty or 0 for l in rows)
    price = next((l.unit_price for l in rows if l.unit_price is not None), None)
    return qty, unclear, price


def _close(x: float, y: float, tol: float) -> bool:
    return abs(x - y) <= tol + 1e-9


# ---------------- Đối chiếu ----------------

def match_po(po: PortalPO, amis_orders: list[AmisOrder], phieus: list[Phieu], rules: dict) -> MatchResult:
    q, pr, hd, ac = rules["quantity"], rules["price"], rules["header"], rules["auto_correct"]
    res = MatchResult(po_no=po.po_no, outcome="MATCH")

    # --- 0. Đủ dữ liệu chưa ---
    if not phieus:
        res.outcome = "WAITING"
        res.reasons.append("NO_PHIEU_YET")
        return res
    if not amis_orders:
        return _hold(res, "NO_AMIS_ORDER")
    if len(amis_orders) > 1:
        return _hold(res, f"MULTIPLE_AMIS_ORDERS {[o.order_no for o in amis_orders]}")
    amis = amis_orders[0]
    res.amis_order_no = amis.order_no

    # --- 1. Kiểm tra đầu phiếu ---
    for ph in phieus:
        blocking = [r for r in ph.review_reasons if not r.startswith(SEAL_ONLY_REASONS)]
        if blocking:
            res.reasons.append(f"PHIEU_NEEDS_REVIEW {ph.phieu_no}: {blocking}")
        if hd.get("block_invoice_without_seal") and not ph.has_seal:
            res.reasons.append(f"PHIEU_NO_SEAL {ph.phieu_no}")
    stores = {s for s in [po.store_code, amis.store_code, *[p.store_code for p in phieus]] if s}
    if len(stores) > 1:
        res.reasons.append(f"STORE_MISMATCH {sorted(stores)}")
    if po.po_date:
        for ph in phieus:
            if ph.delivery_date:
                d = (ph.delivery_date - po.po_date).days
                if d < 0 or d > hd["max_days_po_to_delivery"]:
                    res.reasons.append(f"DELIVERY_DATE_OUT_OF_RANGE {ph.phieu_no}: {d} ngày sau PO")

    # --- 2. Từng mã hàng ---
    phieu_lines = [l for ph in phieus for l in ph.lines]
    if any(l.item_code is None for l in amis.lines):
        res.reasons.append("AMIS_ITEM_NOT_MAPPED " + str([l.item_text for l in amis.lines if l.item_code is None]))
    if any(l.item_code is None for l in phieu_lines):
        res.reasons.append("PHIEU_LINE_NO_CODE " + str([l.item_text for l in phieu_lines if l.item_code is None]))

    codes = sorted({l.item_code for l in [*po.lines, *amis.lines, *phieu_lines] if l.item_code})
    total = 0.0
    for code in codes:
        p, _, p_price = _sum(po.lines, code)
        a, _, a_price = _sum(amis.lines, code)
        r, r_unclear, _ = _sum(phieu_lines, code)
        text = next(l.item_text for l in [*po.lines, *amis.lines, *phieu_lines] if l.item_code == code)
        lr = LineResult(code, text, a, p, r, None, a_price, "OK")
        res.lines.append(lr)

        if p is None:
            _line_hold(res, lr, "ITEM_NOT_ON_PO")
            continue
        if a is None:
            _line_hold(res, lr, "ITEM_MISSING_IN_AMIS")
            continue
        if r is None:
            if q["missing_on_phieu_means_zero"]:
                r = lr.phieu = 0.0
            else:
                _line_hold(res, lr, "ITEM_NOT_ON_PHIEU")
                continue
        if r_unclear:
            _line_hold(res, lr, "PHIEU_QTY_UNCLEAR")
            continue

        tol = max(p * q["tolerance_pct"] / 100, q["tolerance_abs"])

        # Số lượng
        if q["truth"] == "hold":
            # Không tự sửa: 3 nguồn phải khớp (trong dung sai), lệch là báo ops
            if not (_close(a, p, tol) and _close(p, r, tol)):
                kind = "SHORT_DELIVERY" if r < p - tol else "OVER_DELIVERY" if r > p + tol else "QTY_MISMATCH"
                _line_hold(res, lr, f"{kind} amis={a} po={p} phieu={r}")
                continue
            truth = a
        elif q["truth"] == "phieu":
            if r > p + tol and q["hold_if_received_gt_ordered"]:
                _line_hold(res, lr, f"OVER_DELIVERY nhận {r} > PO {p}")
                continue
            if p > 0 and (p - r) / p * 100 > q["hold_if_short_pct"]:
                _line_hold(res, lr, f"SHORT_DELIVERY nhận {r} / PO {p}")
                continue
            truth = r
        else:  # majority
            if _close(a, p, tol) and _close(p, r, tol):
                truth = a
            elif _close(p, r, tol):
                truth = r                       # AMIS lệch, PO + phiếu khớp -> sửa AMIS
            elif _close(a, r, tol):
                truth = a                       # PO lệch nhưng AMIS = thực nhận -> giữ AMIS
            elif _close(a, p, tol):
                _line_hold(res, lr, f"PHIEU_DIFFERS amis=po={a} phieu={r}")  # đọc sai hay giao thiếu? người quyết
                continue
            else:
                _line_hold(res, lr, f"NO_TWO_SOURCES_AGREE amis={a} po={p} phieu={r}")
                continue
        lr.bill_qty = a if _close(a, truth, tol) else truth
        if not _close(a, truth, tol):
            res.corrections.append(Correction(code, "qty", a, truth, f"theo {q['truth']}"))
            lr.status, lr.note = "CORRECTED", f"AMIS {a} -> {truth}"

        # Đơn giá
        price = a_price
        if a_price is not None and p_price is not None and not _close(a_price, p_price, pr["tolerance_abs"]):
            if pr["truth"] == "hold":
                _line_hold(res, lr, f"PRICE_MISMATCH amis={a_price} po={p_price}")
                continue
            if pr["truth"] == "portal":
                res.corrections.append(Correction(code, "unit_price", a_price, p_price, "theo giá PO"))
                price = p_price
                lr.status = "CORRECTED"
        lr.unit_price = price
        if price is None:
            _line_hold(res, lr, "NO_UNIT_PRICE")
            continue
        total += lr.bill_qty * price
        res.amount_change += lr.bill_qty * price - a * (a_price if a_price is not None else price)

    # --- 3. Kết luận ---
    if res.reasons:
        res.outcome = "HOLD"
        return res
    if res.corrections:
        if not ac["enabled"]:
            return _hold(res, "AUTO_CORRECT_DISABLED")
        if abs(res.amount_change) > ac["max_amount_change_vnd"]:
            return _hold(res, f"AUTO_CORRECT_TOO_LARGE {res.amount_change:,.0f} VND")
        res.outcome = "AUTO_CORRECT"
    res.invoice_total = round(total, 2)
    return res


def _hold(res: MatchResult, reason: str) -> MatchResult:
    res.reasons.append(reason)
    res.outcome = "HOLD"
    return res


def _line_hold(res: MatchResult, lr: LineResult, reason: str) -> None:
    lr.status, lr.note = "HOLD", reason
    res.reasons.append(f"{reason} [{lr.item_code} {lr.item_text}]")


# ---------------- Hành động đề xuất ----------------

@dataclass
class Action:
    kind: str                   # khớp approvals.kind trong schema
    idempotency_key: str        # cùng key = cùng hành động -> DB chặn tạo lần 2
    payload: dict


def _h(obj) -> str:
    return hashlib.sha1(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:10]


def plan_actions(res: MatchResult, phieus: list[Phieu], *, client_email: str | None,
                 store_email: str | None, rules: dict) -> list[Action]:
    acts: list[Action] = []
    ok = res.outcome in ("MATCH", "AUTO_CORRECT")
    if res.outcome == "WAITING":
        return acts

    if res.outcome == "HOLD":
        acts.append(Action("hold_decision", f"hold:{res.po_no}:{_h(res.reasons)}",
                           {"po_no": res.po_no, "amis_order_no": res.amis_order_no, "reasons": res.reasons,
                            "lines": [asdict(l) for l in res.lines]}))
    if res.corrections:
        if res.outcome == "AUTO_CORRECT":
            corr = [asdict(c) for c in res.corrections]
            acts.append(Action("correct_amis_order", f"correct_amis:{res.amis_order_no}:{_h(corr)}",
                               {"amis_order_no": res.amis_order_no, "po_no": res.po_no, "corrections": corr}))
    if ok:
        inv = {"po_no": res.po_no, "amis_order_no": res.amis_order_no, "total": res.invoice_total,
               "lines": [{"item_code": l.item_code, "item_text": l.item_text, "qty": l.bill_qty,
                          "unit_price": l.unit_price} for l in res.lines]}
        acts.append(Action("issue_invoice", f"issue_invoice:{res.po_no}", inv))
        acts.append(Action("send_invoice_email", f"invoice_email:{res.po_no}",
                           {"po_no": res.po_no, "to": client_email, "missing_to": not client_email}))

    # Seal check: từng phiếu
    if ok or not rules["actions"]["phieu_email_requires_match"]:
        for ph in phieus:
            if ph.has_seal and ph.seal_has_signature:
                acts.append(Action("send_phieu_email", f"phieu_email:{ph.phieu_no}",
                                   {"phieu_no": ph.phieu_no, "po_no": res.po_no, "to": store_email,
                                    "missing_to": not store_email, "image_path": ph.image_path}))
    for ph in phieus:  # FLAG thiếu dấu: báo OBS bất kể kết quả match
        if not (ph.has_seal and ph.seal_has_signature):
            acts.append(Action("alert_obs", f"flag_no_seal:{ph.phieu_no}",
                               {"phieu_no": ph.phieu_no, "po_no": res.po_no,
                                "reason": "FLAG_NO_SEAL" if not ph.has_seal else "SEAL_NO_SIGNATURE",
                                "to": rules["actions"].get("obs_alert_email") or None}))
    return acts
