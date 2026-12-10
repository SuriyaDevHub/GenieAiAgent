from importlib import resources

from genie_ai.config import get_settings
from genie_ai.masking.masker import get_masker
from genie_ai.parsing.log_parser import parse_log


def _sample():
    return resources.files("genie_ai.samples").joinpath("genie_sample.log").read_text(encoding="utf-8")


def test_parse_sample_log():
    masked = get_masker().mask(_sample()).text
    r = parse_log(masked, get_settings().library_namespaces)
    assert r.unparsed_lines == 0
    assert len(r.runs) == 1
    run = r.runs[0]
    assert run.bot == "IM PROD"
    assert run.version == "1.0.5.14"
    groups = run.groups
    assert len(groups) == 1
    g = groups[0]
    assert g.occurrences == 2
    assert g.exception_type.endswith("AutomationException")
    assert g.affected_items == ["<ISIN_1>", "<ISIN_2>"]


def test_signature_stable_across_identifiers():
    a = get_masker().mask(_sample()).text
    b = get_masker().mask(_sample().replace("US0378331005", "GB0002634946")).text
    ns = get_settings().library_namespaces
    assert parse_log(a, ns).runs[0].groups[0].signature == parse_log(b, ns).runs[0].groups[0].signature


def test_write_step_marker():
    text = ("5/20/2026 2:17:26 AM\t[INFO] : IM PROD Bot triggered;\n"
            "5/20/2026 2:17:27 AM\t[INFO] : Creating ICON record for X;\n"
            "5/20/2026 2:17:28 AM\t[ERROR] : System.TimeoutException: timed out;\n")
    r = parse_log(text, [], ["Creating ICON record"])
    assert r.runs[0].write_step_reached


def test_http_status_codes_survive_normalisation():
    from genie_ai.parsing.signature import normalise_message as n

    assert "(503)" in n("The remote server returned an error: (503) Server Unavailable.")
    assert "HTTP 401" in n("HTTP 401 Unauthorized")
    assert n("timeout after 30000 ms") == "timeout after <N> ms"
