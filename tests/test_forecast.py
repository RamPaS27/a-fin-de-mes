"""Previsión a partir de los gastos fijos (`afm.analytics.forecast`)."""
import pytest

from afm.analytics import forecast
from afm.db import fixed, services
from afm.db.connection import connect
from afm.db.models import NewTransaction
from afm.db.transactions import insert_transaction


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


def _tx(conn, acc, imp, d, cents, k):
    return insert_transaction(conn, NewTransaction(acc.id, imp.id, d, cents, "X", "{}", k))


def test_forecast_basico(conn):
    a = services.create_account(conn, "A")
    b = services.create_account(conn, "B")
    imp = services.create_import(conn, account_id=a.id, filename="a.csv", file_sha256="x")
    for i, m in enumerate(("2026-10", "2026-11")):
        _tx(conn, a, imp, f"{m}-05", 100000, f"i{i}")
        _tx(conn, a, imp, f"{m}-06", -30000, f"g{i}")
    fixed.create_fixed_item(conn, "Seguro", -120000, [1, 12], day=10, account_id=b.id)
    fixed.create_fixed_item(conn, "Nómina", 50000, range(1, 13), day=1)
    f = forecast(conn, 3, hoy="2026-12-20")
    assert [m.month for m in f.months] == ["2026-12", "2027-01", "2027-02"]
    assert f.history_months == ("2026-10", "2026-11")
    m0 = f.months[0]
    assert (m0.fixed_expenses_cents, m0.fixed_income_cents) == (120000, 50000)
    assert (m0.variable_income_cents, m0.variable_expenses_cents) == (100000, 30000)
    assert m0.savings_cents == 0 and f.months[1].cumulative_cents == f.months[1].savings_cents
    assert f.annual_fixed_expenses_cents == 240000 and f.monthly_provision_cents == 20000
    assert f.unlinked_past == 15  # 13 nóminas (dic-25…dic-26) y 2 seguros, sin vincular
    g = forecast(conn, 1, [a.id], hoy="2026-12-20")
    assert g.months[0].fixed_expenses_cents == 0 and g.annual_fixed_expenses_cents == 0
