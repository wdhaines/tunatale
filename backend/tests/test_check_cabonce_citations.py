"""scripts/check_cabonce_citations.py: a Cabonce quote is checked against the OCR'd page (tunatale-xqqz.10)."""

from __future__ import annotations

import json

from scripts.check_cabonce_citations import citation_errors, entry_text, kwf_errors, main

PAGE = """PHENOMENA 724 PHYSIC

phrase, I. n. (a combination of words; a part of a sentence) hug-
pong sa mga pulong; pamulong; prase (Span. frase).

phrasing, n. paagi sa pagsulti.
"""


def _catalog(quote: str, headword: str = "phrase", pdf_page: int = 728) -> dict:
    ref = {"pdf_page": pdf_page, "headword": headword, "quote": quote}
    word = {"form": "hugpong", "lemma": "hugpong", "source": "cabonce", "ref": ref}
    return {"messages": {"k": {"text": "hugpong", "words": [word, {"form": "x", "source": "wolff"}]}}}


def _ocr(tmp_path):
    (tmp_path / "p-0728.txt").write_text(PAGE)
    return tmp_path


def test_a_quote_in_the_entry_passes_across_a_line_break(tmp_path):
    assert citation_errors(_catalog("hugpong sa mga pulong"), _ocr(tmp_path)) == []


def test_spelling_is_folded(tmp_path):
    assert citation_errors(_catalog("húgpung sa mga pulúng"), _ocr(tmp_path)) == []


def test_a_quote_from_the_next_entry_fails(tmp_path):
    """'paagi' is on the page, but in phrasing's entry, not phrase's."""
    assert citation_errors(_catalog("paagi"), _ocr(tmp_path)) == ["k: 'phrase' p. 728 does not say 'paagi'"]


def test_a_missing_headword_fails(tmp_path):
    assert citation_errors(_catalog("hugpong", headword="phase"), _ocr(tmp_path)) == ["k: no entry 'phase' on page 728"]


def test_a_missing_page_fails(tmp_path):
    assert citation_errors(_catalog("hugpong", pdf_page=9), _ocr(tmp_path)) == ["k: page 9 not in the OCR"]


def test_the_last_entry_on_a_page_runs_to_its_end():
    assert entry_text(PAGE, "phrasing").strip() == "phrasing, n. paagi sa pagsulti."


def test_main_fails_loudly_without_the_ocr(tmp_path, capsys):
    assert main(["--ocr", str(tmp_path / "absent"), "--kwf", str(_kwf(tmp_path))]) == 1
    assert "cannot run here" in capsys.readouterr().err


def test_main_fails_loudly_without_the_kwf_text(tmp_path, capsys):
    assert main(["--ocr", str(_ocr(tmp_path)), "--kwf", str(tmp_path / "absent.txt")]) == 1
    assert "cannot run here" in capsys.readouterr().err


# KWF 2022 (pass 8): a kwf quote is checked against the guide's text, spelling folded.
KWF = """14.2. Ang Paggamit sa “Ug”
Ang ug gamiton isip usa ka panugtong lamang; katugbang
sa Iningles nga and at sa Filipino nga at; gamiton kini nga
pangdugtong sa mga pulong o pulungan nga samag batadilan-
ong matang.
"""


def _kwf(tmp_path):
    path = tmp_path / "kwf.txt"
    path.write_text(KWF)
    return path


def _kwf_catalog(quote: str) -> dict:
    ref = {"page": 78, "section": "14.2", "quote": quote}
    word = {"form": "pulungan", "lemma": "pulungan", "source": "kwf", "ref": ref}
    return {"messages": {"k": {"text": "pulungan", "words": [word, {"form": "x", "source": "wolff"}]}}}


def test_a_kwf_quote_in_the_text_passes():
    assert kwf_errors(_kwf_catalog("mga pulong o pulúngan"), KWF) == []


def test_a_kwf_quote_not_in_the_text_fails():
    assert kwf_errors(_kwf_catalog("hugpong sa mga pulong"), KWF) == [
        "k: KWF p. 78 §14.2 does not say 'hugpong sa mga pulong'"
    ]


def test_main_reports_counts_and_exit_status(tmp_path, capsys):
    (tmp_path / "ocr").mkdir()
    ocr = _ocr(tmp_path / "ocr")
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(_catalog("hugpong sa mga pulong")))
    bad.write_text(json.dumps(_catalog("paagi")))
    kwf = _kwf(tmp_path)
    assert main(["--ocr", str(ocr), "--kwf", str(kwf), "--catalog", str(good)]) == 0
    assert "1 Cabonce citations, 0 KWF citations, 0 wrong" in capsys.readouterr().out
    assert main(["--ocr", str(ocr), "--kwf", str(kwf), "--catalog", str(bad)]) == 1
    assert "FAIL k:" in capsys.readouterr().err


# Review F5 (findings-review-2026-12-07-pr524): Cabonce often starts the next entry on the very
# next line, with no blank line between. Measured: load p. 594 ran on into loadstone and loaf.
TIGHT = """LITTER 590 LOAF

load, I. n. (freight) lulan; karga (Span. carga); (weight) kabug’at.
loadstone, n. bato-balani.
loaf, I. n. (of bread) pan.
"""


def _tight(tmp_path):
    (tmp_path / "p-0594.txt").write_text(TIGHT)
    return tmp_path


def test_an_entry_ends_where_the_next_line_starts_one(tmp_path):
    assert citation_errors(_catalog("bato-balani", headword="load", pdf_page=594), _tight(tmp_path)) == [
        "k: 'load' p. 594 does not say 'bato-balani'"
    ]


def test_a_quote_inside_a_tight_entry_still_passes(tmp_path):
    cat = _catalog("karga", headword="load", pdf_page=594)
    cat["messages"]["k"]["words"][0]["lemma"] = "karga"
    assert citation_errors(cat, _tight(tmp_path)) == []
    assert entry_text(TIGHT, "loadstone").strip() == "loadstone, n. bato-balani."
