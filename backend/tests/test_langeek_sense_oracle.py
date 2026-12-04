"""The six cards the owner re-pictured by hand, minted again through the real sense walk (tunatale-iiwm.15).

Each card runs the real ``fetch_card_media`` LanGeek path: every alternative of
its gloss and the headwords the model proposes are looked up in LanGeek's
recorded answers (``fixtures/langeek/iiwm15/``, 2026-12-04), the model ranks the
senses (a cassette of the production model), and the walk takes the first
drawing no other card shows. "Taken" is what the live decks showed on
2026-12-04: the drawings of the senses in ``TAKEN`` are, exactly or under other
bytes, another card's picture (bead comment, the walk simulation).

The outcomes are the owner's (2026-12-04): ta and egenskap land on the hand
picks ('select', 'characteristic'; 'quality' was also accepted for egenskap);
skifte on 'shift', accepted in place of 'change', which erstatte shows; press,
økning and kasamtangan find every drawing that fits already taken, and go on to
Pixabay rather than share one. A re-recording may reorder the model's ranking;
a new outcome needs the owner's word, not a new expected value.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.cards.media.langeek import LangeekSearch, _illustrated_senses
from app.cards.media.pipeline import fetch_card_media

_RECORDED = Path(__file__).parent / "fixtures" / "langeek" / "iiwm15"

#: Senses whose drawing another live card showed on 2026-12-04 (exact or near-copy).
TAKEN = {
    # skifte: bytte's 'swap' drawing, erstatte's 'replace'
    181997, 63019, 182460, 153883, 31684,
    # ta: skaffe's 'get', kjøpe's 'buy'
    183508, 183520,
    # press: trykke/presse's 'press', tvinge's 'force'
    144361, 144368,
    # økning: stige's 'increase', vekst's 'growth'
    95343, 84256,
    # kasamtangan: karon's 'now', re-served for every 'at present' sense
    45697, 144196, 126726, 11975,
}  # fmt: skip

CARDS = [
    # (word, language, gloss, the sense the card must land on, or None for "no LanGeek drawing")
    ("ta", "no", "take", 183497),
    ("egenskap", "no", "property", 31886),
    ("skifte", "no", "shift, swap (one for another)", 166640),
    ("press", "no", "pressure", None),
    ("økning", "no", "increase", None),
    ("kasamtangan", "ceb", "currently", None),
]


def _search(term: str, **_kw) -> LangeekSearch:
    path = _RECORDED / f"{term.replace(' ', '_')}.json"
    if not path.exists():
        pytest.fail(f"the model proposed {term!r}: record LanGeek's answer for it in {_RECORDED}")
    senses = _illustrated_senses(json.loads(path.read_text(encoding="utf-8")), term)
    return LangeekSearch("ok" if senses else "no_results", senses)


def _download(sense, **_kw):
    return f"sense:{sense.sense_id}".encode(), "jpg", sense.photo_url


async def _taken(data: bytes) -> bool:
    return int(data.decode().removeprefix("sense:")) in TAKEN


class TestLangeekSenseOracle:
    @pytest.mark.parametrize(
        ("word", "language", "gloss", "expected"), CARDS, ids=[c[0].replace("ø", "o") for c in CARDS]
    )
    async def test_the_card_lands_where_the_owner_accepts(self, cassette_llm, word, language, gloss, expected):
        result = await fetch_card_media(
            word,
            gloss,
            pixabay_key="",
            language_code=language,
            image_query="",  # no Pixabay: the walk's own verdict is the claim
            llm=cassette_llm,
            audio="none",
            image_taken=_taken,
            _langeek_search_fn=_search,
            _langeek_download_fn=_download,
        )
        landed = None if result.image_bytes is None else int(result.image_bytes.decode().removeprefix("sense:"))
        assert landed == expected
        if expected is not None:
            assert (result.image_source, result.image_chooser) == ("langeek", "langeek_llm")


def test_every_recorded_answer_is_a_real_langeek_response():
    """A fixture is LanGeek's own JSON, kept to the exact entry; never an empty stand-in."""
    files = sorted(_RECORDED.glob("*.json"))
    assert len(files) >= 13
    for path in files:
        body = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(body, list)
        assert all("entry" in e and "translations" in e for e in body), path.name
