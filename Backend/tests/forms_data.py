"""Form definitions used by the form-builder tests."""
import copy

QUARTERS = [{"value": q, "label": q} for q in ("Q1", "Q2", "Q3", "Q4")]
OVER = {"field": "overBudget", "operator": "eq", "value": True}

# The 'Team Bonding' form from the product design (26 fields)
TEAM_BONDING_FORM = {
    "title": "Team Bonding expenses Details",
    "fields": [
        {"key": "teamBondingDetails", "label": "Team Bonding Details", "type": "section"},
        {"key": "eventName", "label": "Event / outing name", "type": "text", "required": True, "placeholder": "e.g. Nagarkot outing"},
        {"key": "team", "label": "Team", "type": "text", "required": True},
        {"key": "applicantName", "label": "Name of Applicant", "type": "text", "required": True},
        {"key": "eventDate", "label": "Date", "type": "date", "required": True},
        {"key": "period", "label": "For the period of", "type": "text", "required": True},
        {"key": "participants", "label": "No. of Participants", "type": "calculated", "formula": "= attendees_count"},
        {"key": "attendees", "label": "Attendee details for budget analysis", "type": "participant_amounts", "required": True},
        {"key": "claimDetails", "label": "Previous and Current Claim Details", "type": "section"},
        {"key": "amount", "label": "Claimed Amount", "type": "amount", "required": True, "is_claim_amount": True},
        {"key": "eligibleAmount", "label": "Eligible Amount", "type": "calculated", "formula": "= amount", "result_type": "amount"},
        {"key": "claimQuarter", "label": "Claim For Quarter", "type": "dropdown", "required": True, "options": QUARTERS},
        {"key": "lastClaimQuarter", "label": "Last Claim made for Quarter", "type": "dropdown", "options": QUARTERS},
        {"key": "expenseDetails", "label": "Expense Details Table", "type": "section"},
        {"key": "expenseItems", "label": "Expense Details", "type": "expense_table", "required": True,
         "total_must_match_claim_amount": True},
        {"key": "receipt", "label": "PAN/VAT invoice or bill", "type": "file", "required": True},
        {"key": "budgetReview", "label": "Entity Budget Review", "type": "section"},
        {"key": "budgetPerPerson", "label": "Budget per person", "type": "calculated", "formula": "= tagBudget", "result_type": "amount"},
        {"key": "approvedBudget", "label": "Approved budget", "type": "calculated", "formula": "= tagBudget * participants", "result_type": "amount"},
        {"key": "actualPerPerson", "label": "Actual per person", "type": "calculated", "formula": "= amount / participants", "result_type": "amount"},
        {"key": "overBudget", "label": "Exceeds budget?", "type": "calculated", "formula": "= amount > approvedBudget"},
        {"key": "overBy", "label": "Over budget by", "type": "calculated", "formula": "= amount - approvedBudget",
         "result_type": "amount", "visible_if": OVER},
        {"key": "budgetAvailable", "label": "Entity budget available?", "type": "yes_no", "required": True},
        {"key": "justification", "label": "Justification for exceeding budget", "type": "long_text", "required_if": OVER},
        {"key": "supportDocs", "label": "Supporting documents (over budget)", "type": "file", "required_if": OVER},
        {"key": "notesInstructions", "label": "Notes and Instructions", "type": "section",
         "content": "PAN/VAT invoice must be submitted wherever applicable."},
    ],
}


def team_bonding_values(amount: float = 6000, attendees: int = 4) -> dict:
    return {
        "eventName": "Nagarkot outing", "team": "Content Management Team", "applicantName": "Priya",
        "eventDate": "2026-11-20", "period": "10-12 Kartik 2083",
        "attendees": [{"name": f"Person {i}", "amount": amount / attendees} for i in range(attendees)],
        "amount": amount, "claimQuarter": "Q2",
        "expenseItems": [{"particulars": "Bus", "invoiceNumber": "INV-1", "amount": amount - 1000},
                         {"particulars": "Food", "amount": 1000}, {}],
        "receipt": ["file-123"], "budgetAvailable": "yes",
    }


def form_with(*fields: dict, title: str | None = None) -> dict:
    return {"title": title, "fields": [copy.deepcopy(f) for f in fields]}


def field(key: str, type_: str, **extra) -> dict:
    return {"key": key, "label": extra.pop("label", key), "type": type_, **extra}
