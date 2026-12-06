"""GET /accounts/{id}/ledger/{entry_id}: one posting with everything that
explains it, in a single read."""
from __future__ import annotations

from sqlalchemy import select

from cms.models import LedgerVoucher
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.ledger import LedgerService
from cms.services.loans import LoanService

API = "/api/cms/v1"
H = {"X-Actor": "admin"}


def _purchase(session, account_id, amount=1_200_000):
    auth = AuthorisationService(session).authorise(
        account_id=account_id, amount_paise=amount, merchant_name="Store")
    stl = SettlementService(session).settle(auth.authorisation_id)
    entry = next(e for e in LedgerService(session).entries(account_id, ledger_code="PRINCIPAL")
                 if e.entry_direction == "D" and e.voucher_id == stl.voucher_id)
    return auth, stl, entry


def test_a_purchase_comes_with_its_voucher_settlement_and_authorisation(client, account, session):
    acc = account["account"].account_id
    auth, stl, entry = _purchase(session, acc)
    session.commit()

    r = client.get(f"{API}/accounts/{acc}/ledger/{entry.entry_id}", headers=H)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["entry"]["entry_id"] == entry.entry_id
    assert d["entry"]["customer_side"] is True
    legs = {e["ledger_code"]: e for e in d["voucher"]["entries"]}
    assert legs["MERCHANT_PAYABLE"]["customer_side"] is False
    assert d["voucher"]["total_debit_paise"] == d["voucher"]["total_credit_paise"]
    assert d["settlement"]["settlement_id"] == stl.settlement_id
    assert d["authorisation"]["authorisation_id"] == auth.authorisation_id
    assert d["source"] == {"type": "SETTLEMENT", "id": stl.settlement_id,
                           "kind": "settlement", "target_id": stl.settlement_id}


def test_another_accounts_transaction_is_not_found(client, account, session):
    acc = account["account"].account_id
    _, _, entry = _purchase(session, acc)
    session.commit()

    r = client.get(f"{API}/accounts/acc_someone_else/ledger/{entry.entry_id}", headers=H)
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
    r = client.get(f"{API}/accounts/{acc}/ledger/ent_missing", headers=H)
    assert r.status_code == 404


def test_instalment_and_foreclosure_postings_link_to_their_loan(client, account, session):
    acc = account["account"].account_id
    _, _, entry = _purchase(session, acc)
    loans = LoanService(session)
    quote = loans.quote_conversion(acc, entry_ids=[entry.entry_id], tenure_months=6)
    loan = loans.convert(acc, quote_id=quote.quote_id, consent_ref="C1")
    loans.post_installment(loan.loan_id, 2)  # the first posts at conversion
    fc = loans.quote_foreclosure(loan.loan_id)
    loans.execute_foreclosure(fc.loan_foreclosure_id, consent_ref="C2")
    session.commit()

    for source_type in ("LOAN_INSTALLMENT", "LOAN_FORECLOSURE"):
        voucher = session.scalars(select(LedgerVoucher).where(
            LedgerVoucher.account_id == acc, LedgerVoucher.source_type == source_type)).first()
        assert voucher is not None, source_type
        line = LedgerService(session).entries_of(voucher.voucher_id)[0]
        d = client.get(f"{API}/accounts/{acc}/ledger/{line.entry_id}", headers=H).json()
        # The voucher carries the instalment / foreclosure id; the link must be the loan.
        assert d["source"]["kind"] == "loan", source_type
        assert d["source"]["target_id"] == loan.loan_id, source_type


def test_surplus_is_the_customers_side_of_the_books():
    from cms.domain.chart import MAIN_LEDGER_CODES

    assert "SURPLUS" in MAIN_LEDGER_CODES
    assert LedgerService.MAIN_LEDGER_CODES is MAIN_LEDGER_CODES
