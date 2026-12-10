import pytest

from genie_ai.masking.masker import LeakBlocked, LeakGate, Masker
from genie_ai.masking.validators import cusip_valid, isin_valid, sedol_valid


def test_validators():
    assert isin_valid("US0378331005")
    assert not isin_valid("US0378331006")
    assert sedol_valid("0263494")
    assert cusip_valid("037833100")


def test_masks_identifiers_and_keeps_technical_text():
    m = Masker()
    text = (r"Login with id = ABCD12 failed for US0378331005 and GB0002634946; "
            r"path C:\Users\12345678\Desktop\input.xlsx; mail jane.doe@example.com; password=Secr3t; "
            "TestStack.White.AutomationException: Couldn't find window; Version: Ver. 1.0.5.14")
    r = m.mask(text)
    for raw in ("ABCD12", "US0378331005", "GB0002634946", "12345678", "jane.doe@example.com", "Secr3t"):
        assert raw not in r.text
    assert "<ISIN_1>" in r.text and "<ISIN_2>" in r.text
    assert "TestStack.White.AutomationException" in r.text
    assert "1.0.5.14" in r.text
    assert LeakGate(m).scan(r.text) == []


def test_consistent_numbering():
    r = Masker().mask("US0378331005 then GB0002634946 then US0378331005")
    assert r.text.count("<ISIN_1>") == 2


def test_leak_gate_blocks_raw():
    with pytest.raises(LeakBlocked):
        LeakGate().check("contact jane.doe@example.com password=abc123")
