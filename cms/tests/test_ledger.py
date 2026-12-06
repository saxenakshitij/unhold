import pytest

from cms.core.errors import Conflict
from cms.domain.chart import CHART, signed_balance
from cms.models import LedgerEntry, LedgerVoucher
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.ledger import LedgerService, Line


def _auth(session, account_id, amount):
    return AuthorisationService(session).authorise(
        account_id=account_id, amount_paise=amount, merchant_name="Store")


def test_chart_is_balanced_by_construction():
    codes = [d.code.value for d in CHART]
    assert len(codes) == len(set(codes)) == 20  # 18 + rewards liability and expense
    assert "PRINCIPAL" in codes and "GST_CGST" in codes and "SURPLUS" in codes
    assert "REWARDS_LIABILITY" in codes and "REWARDS_EXPENSE" in codes
    # assets debit-first, income and liabilities credit-first
    from cms.domain.chart import BY_CODE

    assert BY_CODE["PRINCIPAL"].normal_side == "D"
    assert BY_CODE["FEE"].normal_side == "C"
    assert BY_CODE["REPAYMENT"].normal_side == "C"
    assert BY_CODE["SURPLUS"].normal_side == "C"
    assert BY_CODE["REWARDS_LIABILITY"].normal_side == "C"
    assert BY_CODE["REWARDS_EXPENSE"].normal_side == "D"


def test_authorisation_posts_nothing(account, session):
    acc = account["account"].account_id
    auth = _auth(session, acc, 2_000_000)

    assert auth.authorisation_status == "AUTHORISED"
    assert session.query(LedgerVoucher).count() == 0
    assert session.query(LedgerEntry).count() == 0
    # a hold exists, but nothing is owed
    assert LedgerService(session).balance(acc).total_outstanding_paise == 0
    assert LedgerService(session).balance(acc).authorised_paise == 2_000_000


def test_settlement_posts_a_balanced_principal_voucher(account, session):
    acc = account["account"].account_id
    auth = _auth(session, acc, 2_000_000)
    settlement = SettlementService(session).settle(auth.authorisation_id)

    voucher = session.get(LedgerVoucher, settlement.voucher_id)
    assert voucher.total_debit_paise == voucher.total_credit_paise == 2_000_000
    assert voucher.event_type == "PURCHASE_SETTLEMENT"

    entries = LedgerService(session).entries_of(voucher.voucher_id)
    by_code = {e.ledger_code: e for e in entries}
    assert by_code["PRINCIPAL"].entry_direction == "D"
    assert by_code["MERCHANT_PAYABLE"].entry_direction == "C"
    assert LedgerService(session).balance(acc).total_outstanding_paise == 2_000_000


def test_settlement_consumes_the_hold(account, session):
    acc = account["account"].account_id
    auth = _auth(session, acc, 1_000_000)
    SettlementService(session).settle(auth.authorisation_id)

    limits = LedgerService(session).limits.get(acc)
    # settlement: the hold comes down and used goes up
    assert limits.account_hold_authorisation == 0
    assert limits.account_used_limit == 1_000_000
    assert limits.open_to_buy == 9_000_000


def test_settlement_amount_may_differ_from_authorisation(account, session):
    acc = account["account"].account_id
    auth = _auth(session, acc, 1_000_000)
    settlement = SettlementService(session).settle(
        auth.authorisation_id, settled_amount_paise=1_050_000)
    assert settlement.variance_paise == 50_000
    assert LedgerService(session).balance(acc).total_outstanding_paise == 1_050_000


def test_cannot_settle_twice(account, session):
    auth = _auth(session, account["account"].account_id, 500_000)
    SettlementService(session).settle(auth.authorisation_id)
    with pytest.raises(Conflict) as exc:
        SettlementService(session).settle(auth.authorisation_id)
    assert exc.value.code == "ALREADY_SETTLED"


def test_unbalanced_voucher_is_refused(account, session):
    account_row = account["account"]
    with pytest.raises(Conflict) as exc:
        LedgerService(session).post_voucher(
            account=account_row, event_type="ADJUSTMENT",
            lines=[Line("PRINCIPAL", "D", 1000, "ADJUSTMENT")],
            narrative="one sided")
    assert exc.value.code == "UNBALANCED_VOUCHER"


def test_sub_ledgers_report_debits_credits_and_balance(account, session):
    acc = account["account"].account_id
    auth = _auth(session, acc, 1_500_000)
    SettlementService(session).settle(auth.authorisation_id)

    books = {b["ledger_code"]: b for b in LedgerService(session).books(acc)}
    assert books["PRINCIPAL"]["debit_total_paise"] == 1_500_000
    assert books["PRINCIPAL"]["balance_paise"] == 1_500_000
    assert books["MERCHANT_PAYABLE"]["credit_total_paise"] == 1_500_000
    # every customer-facing code is present even when it has no movement
    for code in ("FEE", "CHARGE", "EMI_PRINCIPAL", "EMI_INTEREST",
                 "GST_CGST", "GST_SGST", "GST_IGST", "REPAYMENT"):
        assert code in books


def test_reversal_is_a_contra_voucher(account, session):
    acc = account["account"].account_id
    auth = _auth(session, acc, 800_000)
    settlement = SettlementService(session).settle(auth.authorisation_id)

    result = SettlementService(session).reverse(settlement.settlement_id,
                                                reason="merchant cancelled")
    assert result["reversal_voucher_id"]
    assert LedgerService(session).balance(acc).total_outstanding_paise == 0

    original = LedgerService(session).entries_of(settlement.voucher_id)
    assert all(e.transaction_amount_paise == 800_000 for e in original)  # never edited


def test_signed_balance_follows_normal_side():
    assert signed_balance("PRINCIPAL", 1000, 400) == 600
    assert signed_balance("FEE", 400, 1000) == 600  # credit-first
