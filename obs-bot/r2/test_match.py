"""Test R2 bằng dữ liệu dựng từ phiếu thật (samples/sample1.png, PO 4204008914).
Chạy:  python -m pytest r2/ -q      (hoặc: python r2/test_match.py)
Mỗi test là 1 tình huống kế toán gặp thật -> đọc tên test là hiểu luật.
"""
import copy
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from match import AmisOrder, Line, Phieu, PortalPO, load_rules, match_po, plan_actions  # noqa: E402

RULES = load_rules()
PRICES = {"10824109": 520_000, "10824115": 45_000, "10824204": 310_000}
NAMES = {"10824109": "Cá Hồi Nauy Fillet", "10824115": "Cá Thu Phấn Khay 500g", "10824204": "Tôm Sú 25-30"}


def po(qty=None):
    qty = qty or {"10824109": 8450, "10824115": 12000, "10824204": 6200}
    return PortalPO("4204008914", "8412", date(2026, 12, 9),
                    [Line(c, NAMES[c], q, PRICES[c]) for c, q in qty.items()])


def amis(qty=None, prices=None):
    qty = qty or {"10824109": 8450, "10824115": 12000, "10824204": 6200}
    prices = {**PRICES, **(prices or {})}
    return AmisOrder("DH-000123", "8412", date(2026, 12, 9),
                     [Line(c, NAMES[c], q, prices[c]) for c, q in qty.items()])


def phieu(qty=None, seal=True, reasons=None, unclear=()):
    qty = qty or {"10824109": 8450, "10824115": 12000, "10824204": 6200}
    return Phieu("5209841720", "8412", date(2026, 12, 10), reasons or [], seal, seal,
                 [Line(c, NAMES[c], q, unclear=c in unclear) for c, q in qty.items()], "samples/sample1.png")


def kinds(res, phs, rules=RULES):
    return [a.kind for a in plan_actions(res, phs, client_email="ketoan@fm.vn", store_email="kho.8412@fm.vn", rules=rules)]


def test_all_match_issues_invoice_and_sends_phieu():
    r = match_po(po(), [amis()], [phieu()], RULES)
    assert r.outcome == "MATCH", r.reasons
    assert r.invoice_total == round(8450 * 520_000 + 12000 * 45_000 + 6200 * 310_000, 2)
    assert kinds(r, [phieu()]) == ["issue_invoice", "send_invoice_email", "send_phieu_email"]


def test_catch_weight_short_is_hold_not_auto_correct():
    # Minh chốt: lệch số lượng KHÔNG tự sửa, báo ops. PO 8500kg, nhận 8450kg -> HOLD
    q = {"10824109": 8500, "10824115": 12000, "10824204": 6200}
    r = match_po(po(q), [amis(q)], [phieu()], RULES)
    assert r.outcome == "HOLD" and any("SHORT_DELIVERY" in x for x in r.reasons)
    assert r.corrections == [] and kinds(r, [phieu()]) == ["hold_decision"]


def test_phieu_mode_still_available_via_config():
    rules = copy.deepcopy(RULES)
    rules["quantity"].update(truth="phieu", hold_if_short_pct=20.0)
    rules["auto_correct"]["max_amount_change_vnd"] = 10**9
    q = {"10824109": 8460, "10824115": 12000, "10824204": 6200}
    r = match_po(po(q), [amis(q)], [phieu()], rules)
    assert r.outcome == "AUTO_CORRECT" and [(c.old, c.new) for c in r.corrections] == [(8460, 8450)]


def test_amis_typo_is_hold():
    r = match_po(po(), [amis({"10824109": 84500, "10824115": 12000, "10824204": 6200})], [phieu()], RULES)
    assert r.outcome == "HOLD" and any("QTY_MISMATCH" in x for x in r.reasons)


def test_over_delivery_is_hold():
    r = match_po(po(), [amis()], [phieu({"10824109": 9000, "10824115": 12000, "10824204": 6200})], RULES)
    assert r.outcome == "HOLD" and any("OVER_DELIVERY" in x for x in r.reasons)


def test_big_short_delivery_is_hold():
    r = match_po(po(), [amis()], [phieu({"10824109": 8450, "10824115": 6000, "10824204": 6200})], RULES)
    assert r.outcome == "HOLD" and any("SHORT_DELIVERY" in x for x in r.reasons)


def test_unclear_qty_on_phieu_is_hold():
    r = match_po(po(), [amis()], [phieu(unclear={"10824204"})], RULES)
    assert r.outcome == "HOLD" and any("PHIEU_QTY_UNCLEAR" in x for x in r.reasons)


def test_price_mismatch_is_hold_by_default():
    r = match_po(po(), [amis(prices={"10824204": 300_000})], [phieu()], RULES)
    assert r.outcome == "HOLD" and any("PRICE_MISMATCH" in x for x in r.reasons)


def test_price_mismatch_can_trust_portal_via_config():
    rules = copy.deepcopy(RULES)
    rules["price"]["truth"] = "portal"
    rules["auto_correct"]["max_amount_change_vnd"] = 10**9
    r = match_po(po(), [amis(prices={"10824204": 300_000})], [phieu()], rules)
    assert r.outcome == "AUTO_CORRECT" and round(r.amount_change) == 62_000_000


def test_two_phieu_for_one_po_are_summed():
    a = phieu({"10824109": 8450, "10824115": 6000})
    b = phieu({"10824115": 6000, "10824204": 6200})
    b.phieu_no = "5209841799"
    r = match_po(po(), [amis()], [a, b], RULES)
    assert r.outcome == "MATCH", r.reasons
    assert kinds(r, [a, b]).count("send_phieu_email") == 2


def test_no_seal_still_invoices_but_flags_and_does_not_send_phieu():
    ph = phieu(seal=False, reasons=["FLAG_NO_SEAL"])
    r = match_po(po(), [amis()], [ph], RULES)
    assert r.outcome == "MATCH"
    k = kinds(r, [ph])
    assert "send_phieu_email" not in k and "alert_obs" in k and "issue_invoice" in k


def test_r1_review_reason_blocks_match():
    r = match_po(po(), [amis()], [phieu(reasons=["STORE_MISMATCH caption=8413 phieu=8412"])], RULES)
    assert r.outcome == "HOLD"


def test_no_phieu_yet_is_waiting_not_hold():
    r = match_po(po(), [amis()], [], RULES)
    assert r.outcome == "WAITING" and kinds(r, []) == []


def test_unmapped_amis_item_is_hold():
    a = amis()
    a.lines[0].item_code = None
    r = match_po(po(), [a], [phieu()], RULES)
    assert r.outcome == "HOLD" and any("AMIS_ITEM_NOT_MAPPED" in x for x in r.reasons)


def test_majority_mode_holds_when_only_phieu_differs():
    rules = copy.deepcopy(RULES)
    rules["quantity"]["truth"] = "majority"
    r = match_po(po(), [amis()], [phieu({"10824109": 8000, "10824115": 12000, "10824204": 6200})], rules)
    assert r.outcome == "HOLD" and any("PHIEU_DIFFERS" in x for x in r.reasons)


def test_idempotency_keys_are_stable():
    r1 = match_po(po(), [amis()], [phieu()], RULES)
    r2 = match_po(po(), [amis()], [phieu()], RULES)
    k = lambda r: [a.idempotency_key for a in plan_actions(r, [phieu()], client_email="x", store_email="y", rules=RULES)]
    assert k(r1) == k(r2) == ["issue_invoice:4204008914", "invoice_email:4204008914", "phieu_email:5209841720"]


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn(); print("ok  ", name)
            except AssertionError as e:
                fails += 1; print("FAIL", name, e)
    sys.exit(1 if fails else 0)
