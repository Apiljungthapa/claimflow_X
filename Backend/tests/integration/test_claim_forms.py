"""
The two prototype forms that need table file / dropdown columns and a calculated claim amount:

  Outstation Advance Settlement   claim amount = total of the expense table; balance = advance - total
  Expense Claim                   claim amount = bills - advance (must be positive)
"""
from types import SimpleNamespace

import pytest

from tests.forms_data import field, form_with

EXPENSE_HEADS = [{"value": v.lower().replace(" ", "_"), "label": v}
                 for v in ("Travel", "Accommodation", "Food", "Local conveyance", "Other")]

OUTSTATION_FORM = form_with(
    field("employeeDetails", "section", label="Employee Details"),
    field("employeeName", "text", label="Name of Employee", required=True),
    field("settlementDate", "date", label="Date", required=True),
    field("advanceAmount", "amount", label="Advance Amount", required=True, min_value=0),
    field("clientName", "text", label="Client / Company Name", required=True),
    field("timePeriod", "text", label="Time period", required=True),
    field("outstationExpenses", "expense_table", label="Expenses", required=True, max_rows=50, columns=[
        {"key": "date", "label": "Date", "type": "date", "required": True},
        {"key": "billNumber", "label": "Bill / invoice no."},
        {"key": "particulars", "label": "Particulars", "required": True},
        {"key": "expenseHead", "label": "Expense Head", "type": "dropdown", "required": True, "options": EXPENSE_HEADS},
        {"key": "location", "label": "Location", "required": True},
        {"key": "amount", "label": "Amount", "type": "amount", "required": True},
        {"key": "remarks", "label": "Remarks"},
        {"key": "supportingDocuments", "label": "Supporting Documents", "type": "file", "required": True,
         "accept": ["image/*", "application/pdf"], "max_files": 3},
    ]),
    field("advanceTaken", "calculated", label="Advance Taken", formula="advanceAmount", result_type="amount"),
    field("outstationTotal", "calculated", label="Total", formula="outstationExpenses_total", result_type="amount",
          is_claim_amount=True),
    field("refundBalance", "calculated", label="To be refunded by employee (Receivable/Payable)",
          formula="advanceAmount - outstationExpenses_total", result_type="amount"),
    title="Outstation Advance Settlement Form",
)

EXPENSE_CLAIM_FORM = form_with(
    field("companyName", "text", label="Name of Company", required=True),
    field("claimDate", "date", label="Date", required=True),
    field("department", "text", label="Department", required=True),
    field("claimerName", "text", label="Name of Claimer", required=True),
    field("expenseTypes", "expense_type_checklist", label="Types of Expenses", required=True,
          options=[{"value": "food", "label": "Food"}, {"value": "travel", "label": "Travel"}]),
    field("expenseClaims", "expense_table", label="Expense Details", required=True, columns=[
        {"key": "invoiceDate", "label": "Invoice Date", "type": "date", "required": True},
        {"key": "billNumber", "label": "Bill no.", "required": True},
        {"key": "supplier", "label": "Name of Suppliers", "required": True},
        {"key": "amount", "label": "Amount", "type": "amount", "required": True},
        {"key": "remarks", "label": "Remarks"},
    ]),
    field("advanceAmount", "amount", label="Advance Amount", required=True, min_value=0),
    field("remainingAmount", "calculated", label="Remaining Amount", formula="expenseClaims_total", result_type="amount"),
    field("eligibleAmount", "calculated", label="Eligible Amount", formula="expenseClaims_total - advanceAmount",
          result_type="amount", is_claim_amount=True),
    field("supportingBills", "file", label="Supporting invoices", required=True),
)


def row(date, particulars, head, amount, docs=("bill.jpg",), **extra):
    return {"date": date, "particulars": particulars, "expenseHead": head, "location": "Hetauda",
            "amount": amount, "supportingDocuments": list(docs), **extra}


def outstation_values(advance, rows):
    return {"employeeName": "Ram Karki", "settlementDate": "2026-11-12", "advanceAmount": advance,
            "clientName": "ABC Traders", "timePeriod": "10-12 Nov 2026", "outstationExpenses": rows}


def expense_values(advance, amounts):
    return {"companyName": "FSBC", "claimDate": "2026-11-12", "department": "Sales", "claimerName": "Priya",
            "expenseTypes": ["travel"], "advanceAmount": advance, "supportingBills": ["inv.pdf"],
            "expenseClaims": [{"invoiceDate": "2026-11-10", "billNumber": f"B-{i}", "supplier": "Shop", "amount": a}
                              for i, a in enumerate(amounts, start=1)]}


@pytest.fixture
async def s(api):
    s = SimpleNamespace()
    s.A = await api.entity("FSBC")
    s.emp = await api.user("Ram Karki", "EMPLOYEE", s.A["id"])
    s.outstation = await api.category("Outstation Advance Settlement", [s.A["id"]])
    s.expense = await api.category("Expense Claim", [s.A["id"]])
    s.out_url = f"/expense-categories/{s.outstation['id']}/form"
    s.exp_url = f"/expense-categories/{s.expense['id']}/form"
    await api.put(s.out_url, json=OUTSTATION_FORM, expect=200)
    await api.put(s.exp_url, json=EXPENSE_CLAIM_FORM, expect=200)
    return s


async def evaluate(api, s, url, values):
    return (await api.post(f"{url}/evaluate", as_=s.emp["auth"], json={"values": values}, expect=200)).json()


def errors_of(r, key):
    return [e["message"] for e in r["errors"] if e["field"] == key]


class TestOutstation:
    async def test_saved_form_keeps_new_column_settings(self, api, s):
        form = (await api.get(s.out_url, as_=s.emp["auth"], expect=200)).json()
        table = next(f for f in form["fields"] if f["key"] == "outstationExpenses")
        cols = {c["key"]: c for c in table["columns"]}
        assert cols["expenseHead"]["type"] == "dropdown" and len(cols["expenseHead"]["options"]) == 5
        assert (cols["supportingDocuments"]["type"], cols["supportingDocuments"]["max_files"]) == ("file", 3)
        total = next(f for f in form["fields"] if f["key"] == "outstationTotal")
        assert total["is_claim_amount"] is True

    async def test_refund_and_company_owes(self, api, s):
        rows = [row("2026-11-10", "Bus ticket", "travel", 1200, billNumber="TKT-889"),
                row("2026-11-10", "Hotel 2 nights", "accommodation", 6000, ("hotel.pdf", "receipt.jpg")),
                row("2026-11-12", "Meals", "food", 4500)]
        r = await evaluate(api, s, s.out_url, outstation_values(20000, rows))
        assert r["errors"] == []
        assert (r["values"]["outstationTotal"], r["values"]["refundBalance"]) == (11700, 8300)  # employee refunds
        assert r["values"]["outstationExpenses"][1]["supportingDocuments"] == ["hotel.pdf", "receipt.jpg"]

        r = await evaluate(api, s, s.out_url, outstation_values(10000, rows))
        assert r["values"]["refundBalance"] == -1700  # company owes the employee

    async def test_row_checks(self, api, s):
        rows = [row("2026-11-10", "Bus", "spaceship", 100),
                row("2026-11-10", "Hotel", "accommodation", 50, docs=()),
                row("2026-11-10", "Food", "food", 10, docs=("a", "b", "c", "d"))]
        msgs = errors_of(await evaluate(api, s, s.out_url, outstation_values(0, rows)), "outstationExpenses")
        assert "Row 1: Expense Head must be one of the listed options" in msgs
        assert "Row 2: Supporting Documents is required" in msgs
        assert "Row 3: at most 3 files for Supporting Documents" in msgs

    async def test_total_must_be_positive(self, api, s):
        r = await evaluate(api, s, s.out_url, outstation_values(5000, [row("2026-11-10", "Free ride", "travel", 0)]))
        assert errors_of(r, "outstationTotal") == ["Total must be greater than 0"]

    async def test_submit_uses_calculated_total(self, api, s):
        values = outstation_values(20000, [row("2026-11-10", "Bus", "travel", 1200), row("2026-11-11", "Hotel", "accommodation", 6000)])
        claim = (await api.claim(s.emp["auth"], category_id=s.outstation["id"], form_values=values)).json()
        assert claim["amount"] == 7200
        assert claim["form_values"]["values"]["refundBalance"] == 12800
        await api.claim(s.emp["auth"], expect=400, category_id=s.outstation["id"], form_values=values, amount=9999)
        await api.claim(s.emp["auth"], category_id=s.outstation["id"], form_values=values, amount=7200)


class TestExpenseClaim:
    async def test_eligible_is_bills_minus_advance(self, api, s):
        r = await evaluate(api, s, s.exp_url, expense_values(1000, [3000, 1200]))
        assert r["errors"] == [] and r["values"]["eligibleAmount"] == 3200
        claim = (await api.claim(s.emp["auth"], category_id=s.expense["id"], form_values=expense_values(1000, [3000, 1200]))).json()
        assert claim["amount"] == 3200

    async def test_advance_bigger_than_bills_is_refused(self, api, s):
        r = await evaluate(api, s, s.exp_url, expense_values(5000, [3000]))
        assert errors_of(r, "eligibleAmount") == ["Eligible Amount must be greater than 0"]
        await api.claim(s.emp["auth"], expect=422, category_id=s.expense["id"], form_values=expense_values(5000, [3000]))


class TestBuilderChecks:
    @pytest.mark.parametrize("fields,message", [
        ([field("t", "expense_table", columns=[{"key": "a", "label": "A", "type": "amount"},
                                               {"key": "h", "label": "Head", "type": "dropdown"}])], "Column 'Head': add at least one option"),
        ([field("t", "expense_table", columns=[{"key": "a", "label": "A", "type": "amount"},
                                               {"key": "h", "label": "Head", "type": "dropdown",
                                                "options": [{"value": "x", "label": "X"}, {"value": "x", "label": "Y"}]}])], "unique"),
        ([field("t", "expense_table", columns=[{"key": "a", "label": "A", "type": "amount",
                                                "options": [{"value": "x", "label": "X"}]}])], "only for dropdown columns"),
        ([field("t", "expense_table", columns=[{"key": "a", "label": "A", "type": "amount", "max_files": 2}])], "only for file columns"),
        ([field("c", "calculated", formula="1", is_claim_amount=True)], "result_type 'amount'"),
        ([field("c", "calculated", formula="1", result_type="number", is_claim_amount=True)], "result_type 'amount'"),
        ([field("n", "number", is_claim_amount=True)], "result_type 'amount'"),
    ])
    async def test_invalid(self, api, s, fields, message):
        r = (await api.post(f"{s.out_url}/validate", json=form_with(*fields), expect=200)).json()
        assert any(message in e["message"] for e in r["errors"]), r["errors"]
