"""The court library: exact quotations, citation links and independent outputs."""
import numpy as np

from munshi.library import UNITS, library

KALATHIA, GAMDOOR = "sc-efbf193a24e75f12", "sc-012e230ed552c956"


def test_quotes_come_from_the_source_text_at_the_stated_offsets():
    q = library().quote(KALATHIA, [40, 49])
    text = library().judgments[KALATHIA]["text"]
    assert " ".join(text[a:b] for a, b in q["spans"]) == q["text"] and q["source_version"] == "clean_v1"
    assert library().quote(KALATHIA, [99999]) is None


def test_all_eight_outputs_open_independently():
    for unit in UNITS:
        assert library().unit(unit, GAMDOOR)["unit_id"] == unit


def test_citations_resolve_only_with_real_support():
    links = {x["cites"][:12]: x["document_id"] for x in library().follow(KALATHIA)}
    assert "Boghara" in library().judgments[links["National Ins"]]["title"]
    assert "Reshmi" in library().judgments[links["Chairman and"]]["title"]
    assert library().resolve("State of Punjab vs. Union of India", None) [0] is None


def test_search_reports_when_the_encoder_is_unavailable():
    hits, method = library().search("full and final settlement discharge voucher coercion", "plain", 5)
    assert "keyword only" in method and any("Boghara" in h["title"] for h in hits)


def test_retrieval_profiles_are_row_aligned_and_distinct():
    a, b = library()._profile("plain"), library()._profile("metadata")
    assert len(a[0]) == len(a[1]) == len(b[0]) == len(b[1]) == 3262 and all(c["row_index"] == i for i, c in enumerate(b[0]))
    assert not np.allclose(a[1][:50], b[1][:50])
