from decimal import Decimal

import pytest

from app.services.extraction import extract_amounts, extract_invoice_numbers, invoice_key
from app.services.risk import check_sender, is_bank_change_request, looks_like


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Payment for INV-1042 and inv 1057?", ["INV-1042", "INV-1057"]),
        ("Re: invoice #88213", ["88213"]),
        ("Invoice No. 4471-B is attached", ["4471-B"]),
        ("our invoice is attached", []),
        ("PO 5521 only", []),
    ],
)
def test_extract_invoice_numbers(text, expected):
    assert extract_invoice_numbers(text) == expected


def test_invoice_keys_match_across_spellings():
    assert invoice_key("INV-1042") == invoice_key("inv 1042") == invoice_key("Invoice #1042")
    assert invoice_key("PM-4471-B") == "PM4471B"


def test_extract_amounts():
    assert extract_amounts("paid $8,980.00 of $9,780 (USD 12.50)") == [
        Decimal("8980.00"),
        Decimal("9780"),
        Decimal("12.50"),
    ]


@pytest.mark.parametrize(
    ("subject", "body", "expected"),
    [
        ("Updated banking details", "Please update our account for future payments", True),
        ("", "Our new routing number is below", True),
        ("Remittance", "Can you send remittance details for the ACH payment?", False),
        ("", "Which bank account was the payment sent from?", False),
    ],
)
def test_bank_change_detection(subject, body, expected):
    assert is_bank_change_request(subject, body) is expected


@pytest.mark.parametrize(
    ("sender", "vendor", "expected"),
    [
        ("lonestar-freight.example", "lonestarfreight.example", True),
        ("lonestarfreight.co", "lonestarfreight.example", True),  # same name, other TLD
        ("bluefreight.example", "lonestarfreight.example", False),
        ("lonestarfreigth.example", "lonestarfreight.example", True),
        ("summ1toffice.example", "summitoffice.example", True),
        ("gmail.com", "summitoffice.example", False),
        ("lonestarfreight.example", "lonestarfreight.example", False),
    ],
)
def test_lookalike_domains(sender, vendor, expected):
    assert looks_like(sender, vendor) is expected


def test_check_sender():
    vendors = [("v1", ["lonestarfreight.example"])]
    assert check_sender("Billing@LoneStarFreight.example", vendors).verified
    spoof = check_sender("billing@lonestar-freight.example", vendors)
    assert not spoof.verified and spoof.lookalike_of == "lonestarfreight.example"
    assert check_sender("someone@gmail.com", vendors).lookalike_of is None
