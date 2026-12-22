"""A sentence band under a card's picture, put there by the learner (tunatale-fau0.7).

The band is drawn INTO the picture file, so TT's Review card and Anki show one
front. The row remembers the picture it was drawn on and the line, so the band can
be edited, moved to a new picture, or taken off.
"""

from __future__ import annotations

import base64
import hashlib
import json
from unittest.mock import MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.cards.banded_picture import banded_svg
from app.cards.media import vocab_media
from app.cards.picture_band import adapt_examples, band_lines, card_examples, check_line
from app.cards.picture_redraw import apply_redraws, plan_redraws
from app.cards.spatial_picture import spatial_picture
from app.languages import get_language
from app.llm.call_sites import CallSite
from app.main import app
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.plugins.anki_sync.import_seed import _refresh_media_for_collocation
from app.srs.database import SRSDatabase

PHOTO = b"\xff\xd8\xff" + b"\x07" * 90
OTHER = b"\xff\xd8\xff" + b"\x08" * 90
LINE = "Vi har en ___ for dette."
EXAMPLES = (
    "Vi har en ordning for dette (<i>We have an arrangement for this</i>).<br>"
    "Det er en ny ordning på plass i kommunen (<i>There's a new system in place</i>)."
)


@pytest.fixture
def media_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(vocab_media, "_MEDIA_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def db(media_dir):
    with SRSDatabase(":memory:") as database:
        app.state.srs_db = database
        app.state.content_store = MagicMock()
        app.state.language = get_language("no")
        try:
            yield database
        finally:
            for attr in ("srs_db", "content_store", "language", "llm"):
                if hasattr(app.state, attr):
                    delattr(app.state, attr)


def _card(db, text="ordning", english="arrangement", *, examples=EXAMPLES, image=PHOTO, **unit) -> int:
    extras = (BackField("Examples", examples, "details"),) if examples else ()
    db.add_collocation(
        SyntacticUnit(
            text=text, translation=english, word_count=1, difficulty=1, source="corpus", extras=extras, **unit
        ),
        language_code="no",
    )
    with db._get_conn() as conn:
        coll_id = conn.execute("SELECT id FROM collocations WHERE text = ?", (text,)).fetchone()[0]
    if image is not None:
        vocab_media.store_tt_media(db, coll_id, "image", f"lgk_{text}_aaaa1111.jpg", image)
    return coll_id


def _dirty(db, coll_id) -> str:
    with db._get_conn() as conn:
        return conn.execute("SELECT dirty_fields FROM collocations WHERE id = ?", (coll_id,)).fetchone()[0] or ""


async def _call(method: str, path: str, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, f"/api/srs/items/{path}", **kwargs)


class TestThePicture:
    def test_the_photo_is_embedded_whole_over_the_line(self):
        svg = banded_svg(PHOTO, "a.jpg", LINE).decode()
        assert f"data:image/jpeg;base64,{base64.b64encode(PHOTO).decode()}" in svg
        assert "Vi har en ____ for dette." in svg
        assert 'height="256"' in svg
        # Black ink: with no ground of its own the line vanishes on a dark theme.
        assert '<rect x="0" y="0" width="260" height="256" fill="#ffffff"/>' in svg

    def test_a_drawn_picture_and_an_unknown_ending(self):
        assert "data:image/svg+xml;base64," in banded_svg(b"<svg/>", "a.svg", LINE).decode()
        assert "data:image/jpeg;base64," in banded_svg(PHOTO, "a", LINE).decode()


class TestPutAndRemove:
    async def test_put_draws_a_new_file_and_keeps_the_photo(self, db, media_dir):
        cid = _card(db)
        r = await _call("PUT", f"{cid}/image/band", json={"line": f" {LINE} "})
        assert r.status_code == 200
        name = db.get_image_filename(cid)
        assert r.json()["image_url"] == f"/api/srs/media/{name}"
        assert name.startswith("band_lgk_ordning_aaaa1111_") and name.endswith(".svg")
        assert (media_dir / name).read_bytes() == banded_svg(PHOTO, "x.jpg", LINE)
        assert (media_dir / "lgk_ordning_aaaa1111.jpg").read_bytes() == PHOTO
        assert db.get_picture_band(cid) == ("lgk_ordning_aaaa1111.jpg", LINE)
        assert "image" in _dirty(db, cid)

    async def test_a_second_put_redraws_from_the_photo_under_a_new_name(self, db, media_dir):
        cid = _card(db)
        await _call("PUT", f"{cid}/image/band", json={"line": LINE})
        first = db.get_image_filename(cid)
        await _call("PUT", f"{cid}/image/band", json={"line": "En ny ___."})
        second = db.get_image_filename(cid)
        assert second != first
        assert (media_dir / second).read_bytes() == banded_svg(PHOTO, "x.jpg", "En ny ___.")

    async def test_remove_puts_the_photo_back(self, db):
        cid = _card(db)
        await _call("PUT", f"{cid}/image/band", json={"line": LINE})
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET dirty_fields = '' WHERE id = ?", (cid,))
        r = await _call("DELETE", f"{cid}/image/band")
        assert r.json()["image_url"] == "/api/srs/media/lgk_ordning_aaaa1111.jpg"
        assert db.get_picture_band(cid) == ("lgk_ordning_aaaa1111.jpg", None)
        assert "image" in _dirty(db, cid)

    async def test_remove_with_no_band_changes_nothing(self, db):
        cid = _card(db)
        r = await _call("DELETE", f"{cid}/image/band")
        assert r.status_code == 200
        assert _dirty(db, cid) == ""

    async def test_a_new_picture_takes_the_band_with_it(self, db, media_dir):
        cid = _card(db)
        await _call("PUT", f"{cid}/image/band", json={"line": LINE})
        r = await _call("PUT", f"{cid}/image/upload", files={"file": ("n.jpg", OTHER, "image/jpeg")})
        assert r.status_code == 200
        base, line = db.get_picture_band(cid)
        assert ((media_dir / base).read_bytes(), line) == (OTHER, LINE)
        assert r.json()["image_url"].startswith("/api/srs/media/band_")

    async def test_removing_the_picture_removes_the_band(self, db):
        cid = _card(db)
        await _call("PUT", f"{cid}/image/band", json={"line": LINE})
        await _call("DELETE", f"{cid}/image")
        assert db.get_picture_band(cid) is None

    @pytest.mark.parametrize(
        ("line", "says"),
        [
            ("Vi har en ordning.", "exactly one"),
            ("___ og ___.", "exactly one"),
            ("Vi har en ganske god ___ for dette nå.", "at most 26"),
            ("En ordning er en ___.", "ordning"),
            ("___", "words around"),
            ("En\x0b ny ___.", "cannot be drawn"),
        ],
    )
    async def test_a_line_that_cannot_be_a_band_is_refused(self, db, line, says):
        cid = _card(db)
        r = await _call("PUT", f"{cid}/image/band", json={"line": line})
        assert r.status_code == 422
        assert says in r.json()["detail"]
        assert db.get_picture_band(cid) == ("lgk_ordning_aaaa1111.jpg", None)

    async def test_no_spelling_of_the_word_may_stand_in_the_line(self, db):
        cid = _card(db, "mot, imot", "against")
        r = await _call("PUT", f"{cid}/image/band", json={"line": "Han er ___, ikke imot."})
        assert r.status_code == 422
        assert "imot" in r.json()["detail"]

    async def test_a_band_tt_has_no_record_of_is_never_drawn_on(self, db, media_dir):
        """A TT database restored from before the band: the picture that comes back from Anki already carries a line."""
        cid = _card(db)
        vocab_media.put_band(db, cid, "lgk_ordning_aaaa1111.jpg", LINE)
        name = db.get_image_filename(cid)
        svg = (media_dir / name).read_bytes()
        vocab_media._drop_image_rows(db, cid, "image")
        vocab_media.store_tt_media(db, cid, "image", name, svg)
        for method, path in (("PUT", "image/band"), ("POST", "image/band/preview")):
            r = await _call(method, f"{cid}/{path}", json={"line": "En ny ___."})
            assert r.status_code == 409
            assert "already has a line" in r.json()["detail"]
        assert db.get_image_filename(cid) == name

    async def test_a_photo_that_only_starts_with_band_can_be_drawn_on(self, db):
        cid = _card(db, image=None)
        vocab_media.store_tt_media(db, cid, "image", "band_rock.jpg", PHOTO)
        assert (await _call("PUT", f"{cid}/image/band", json={"line": LINE})).status_code == 200

    async def test_a_card_with_no_picture_has_nothing_to_band(self, db):
        cid = _card(db, image=None)
        assert (await _call("PUT", f"{cid}/image/band", json={"line": LINE})).status_code == 409
        assert (await _call("DELETE", f"{cid}/image/band")).status_code == 200

    async def test_a_photo_missing_from_disk_is_said_and_nothing_changes(self, db, media_dir):
        cid = _card(db)
        (media_dir / "lgk_ordning_aaaa1111.jpg").unlink()
        r = await _call("PUT", f"{cid}/image/band", json={"line": LINE})
        assert r.status_code == 409
        assert "lgk_ordning_aaaa1111.jpg" in r.json()["detail"]
        assert db.get_image_filename(cid) == "lgk_ordning_aaaa1111.jpg"


class TestPreview:
    async def test_the_preview_is_the_file_a_save_would_write(self, db):
        cid = _card(db)
        r = await _call("POST", f"{cid}/image/band/preview", json={"line": LINE})
        assert r.json() == {"svg": banded_svg(PHOTO, "x.jpg", LINE).decode(), "problem": None}
        assert db.get_picture_band(cid) == ("lgk_ordning_aaaa1111.jpg", None)

    async def test_a_bad_line_says_what_is_wrong(self, db):
        r = await _call("POST", f"{_card(db)}/image/band/preview", json={"line": "Uten hull."})
        assert r.status_code == 200
        assert r.json()["svg"] is None
        assert "exactly one" in r.json()["problem"]


class TestOtherReadersOfThePicture:
    async def test_a_banded_photo_still_counts_as_shown(self, db):
        """Else the same photo could go bare onto a second word: its front would have two answers."""
        cid = _card(db)
        await _call("PUT", f"{cid}/image/band", json={"line": LINE})
        assert db.image_digest_owner(hashlib.sha256(PHOTO).hexdigest(), exclude_collocation_id=0) == cid

    async def test_a_banded_langeek_drawing_is_compared_by_its_own_file(self, db):
        cid = _card(db)
        await _call("PUT", f"{cid}/image/band", json={"line": LINE})
        ((_, owner, filename, _),) = db.langeek_image_fingerprints(exclude_collocation_id=0)
        assert (owner, filename) == (cid, "lgk_ordning_aaaa1111.jpg")

    async def test_the_redraw_repair_leaves_a_band_on_a_right_drawing(self, db):
        picture = spatial_picture("opp", "no", "up")
        cid = _card(db, "opp", "up", image=None)
        vocab_media.store_tt_media(db, cid, "image", picture.filename, picture.svg)
        await _call("PUT", f"{cid}/image/band", json={"line": "Se ___!"})
        assert plan_redraws(db, "no") == []

    async def test_a_redraw_keeps_the_line(self, db):
        picture = spatial_picture("opp", "no", "up")
        cid = _card(db, "opp", "up")
        await _call("PUT", f"{cid}/image/band", json={"line": "Se ___!"})
        apply_redraws(db, plan_redraws(db, "no"), "no")
        assert db.get_picture_band(cid) == (picture.filename, "Se ___!")


class TestLines:
    def test_examples_come_from_each_field_a_deck_uses(self):
        def one(label, html):
            return [(e.l2, e.gloss) for e in card_examples((BackField(label, html, "details"),))]

        assert one("Examples", EXAMPLES)[0] == ("Vi har en ordning for dette", "We have an arrangement for this")
        assert one("Dictionary entry", '<li>"kirken ligger ovenfor byen" (<em>the church is above</em>)</li>') == [
            ("kirken ligger ovenfor byen", "the church is above")
        ]
        # Wolff's stress marks are not how a card spells a word.
        assert one("Details", "<li>thanks<br><i>Salamát sa tábang</i> Thanks for the help.</li>") == [
            ("Salamat sa tabang", "Thanks for the help.")
        ]
        assert one("Verb", '<div class="wolff-ceb">Nagmahál si\u00f1a.</div><div class="wolff-en">He loves.</div>') == [
            ("Nagmahal si\u00f1a.", "He loves.")
        ]
        assert one("IPA", "/x/") == []

    def test_an_example_that_says_the_base_form_and_fits_is_a_line(self):
        examples = card_examples((BackField("Examples", EXAMPLES, "details"),))
        assert [(b.line, b.english) for b in band_lines(["ordning"], examples)] == [
            ("Vi har en ___ for dette.", "We have an arrangement for this")
        ]

    def test_one_sentence_of_a_longer_example_will_do(self):
        examples = card_examples(
            (BackField("Examples", "Er du ikke sulten i dag? Jo, det er jeg. (<i>Yes.</i>)", "details"),)
        )
        # Two sentences, one English one: which half it is cannot be told, so all of it stands.
        assert band_lines(["jo"], examples) == [("___, det er jeg.", "Yes.")]

    def test_one_sentence_brings_its_own_english(self):
        raw = "Abli ang bintana. Sirhi palihog. (<i>The window is open. Please close it.</i>)"
        examples = card_examples((BackField("Examples", raw, "details"),))
        assert band_lines(["abli"], examples) == [("___ ang bintana.", "The window is open.")]
        assert band_lines(["palihog"], examples) == [("Sirhi ___.", "Please close it.")]

    @pytest.mark.parametrize(
        ("after", "english"),
        [
            ("Turn to the right. wala ug \u2014 see wala.", "Turn to the right."),
            ("You may have it. [so-and-so] ug \u2014 do it.", "You may have it."),
            ("Whipped (lit. only the tongue escaped).", "Whipped (lit. only the tongue escaped)."),
            ("S.o. was looking for the P.C. again, etc. and so on.",) * 2,
            ("This and that ... there\u2019s no end to it.",) * 2,
        ],
    )
    def test_wolffs_next_entry_is_no_part_of_the_english(self, after, english):
        (example,) = card_examples((BackField("Details", f"<li>a<br><i>Sa tuo</i> {after}</li>", "details"),))
        assert example.gloss == english

    def test_an_inflected_or_repeated_word_is_no_line(self):
        raw = "Hun passer barnet (<i>a</i>)<br>Passe og passe (<i>b</i>)"
        assert band_lines(["passe"], card_examples((BackField("Examples", raw, "details"),))) == []

    def test_a_line_may_not_print_either_spelling(self):
        assert "imot" in check_line("Han er ___, ikke imot.", ["mot", "imot"])


class _LLM:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    async def complete(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class TestAdaptedLines:
    EX = card_examples((BackField("Examples", "Hun passer barnet (<i>She cares for the child</i>)", "details"),))

    async def test_the_model_adapts_an_example_and_every_reply_is_checked(self):
        reply = json.dumps(
            [
                {"example": 1, "sentence": "Kan du passe barnet?", "english": "Can you look after the child?"},
                {"example": 1, "sentence": "Hun passer barnet.", "english": "still inflected"},
                {"example": 1, "sentence": "Kan du ___ barnet?", "english": "blanked by the model"},
                {"example": 7, "sentence": "Vil du passe?", "english": "of no example"},
                {"example": 1, "sentence": "Kan du passe barnet?", "english": "again"},
                {"example": 1, "sentence": None, "english": "x"},
                {"example": 1, "sentence": "Can you passe the child?", "english": "Can you mind the child?"},
                {"example": 1, "sentence": "Vil du passe?"},
                "junk",
            ]
        )
        llm = _LLM(f"Here:\n{reply}\n")
        lines = await adapt_examples(["passe"], "care", "Norwegian", self.EX, llm)
        assert [(b.line, b.english) for b in lines] == [("Kan du ___ barnet?", "Can you look after the child?")]
        ((prompt, kwargs),) = llm.calls
        assert "1. Hun passer barnet = She cares for the child" in prompt
        assert kwargs["call_site"] == CallSite.PICTURE_BAND

    @pytest.mark.parametrize("reply", ["no list here", "[broken", RuntimeError("down")])
    async def test_no_usable_reply_is_no_line(self, reply):
        assert await adapt_examples(["passe"], "care", "Norwegian", self.EX, _LLM(reply)) == []

    async def test_no_example_asks_no_model(self):
        llm = _LLM("[]")
        assert await adapt_examples(["passe"], "care", "Norwegian", [], llm) == []
        assert llm.calls == []


class TestPictureBandModel:
    """The prompt against the model's recorded reply: every line passes the check and says the base form's slot."""

    async def test_inflected_examples_become_base_form_lines(self, cassette_llm):
        raw = (
            "Hun passer barnet (<i>She cares for the child</i>)<br>"
            "Han passet hunden hele helga (<i>He looked after the dog all weekend</i>)"
        )
        examples = card_examples((BackField("Examples", raw, "details"),))
        lines = await adapt_examples(["passe"], "care, look after", "Norwegian", examples, cassette_llm)
        assert lines
        assert all(check_line(b.line, ["passe"]) is None and b.english for b in lines)


class TestTheEditorsRoutes:
    async def test_get_gives_the_band_and_the_lines_the_examples_give(self, db):
        cid = _card(db)
        await _call("PUT", f"{cid}/image/band", json={"line": LINE})
        r = await _call("GET", f"{cid}/image/band")
        assert r.json() == {
            "line": LINE,
            "suggestions": [{"line": "Vi har en ___ for dette.", "english": "We have an arrangement for this"}],
            "adaptable": True,
        }

    async def test_a_card_with_no_examples_offers_none(self, db):
        cid = _card(db, examples="")
        assert (await _call("GET", f"{cid}/image/band")).json() == {"line": None, "suggestions": [], "adaptable": False}

    async def test_adapt_asks_the_model_only_when_tapped(self, db):
        cid = _card(db)
        app.state.llm = _LLM('[{"example": 2, "sentence": "En ny ordning.", "english": "A new system."}]')
        await _call("GET", f"{cid}/image/band")
        assert app.state.llm.calls == []
        r = await _call("POST", f"{cid}/image/band/adapt")
        assert r.json() == {"suggestions": [{"line": "En ny ___.", "english": "A new system."}]}

    async def test_adapt_without_a_model_says_so(self, db):
        assert (await _call("POST", f"{_card(db)}/image/band/adapt")).status_code == 503

    async def test_a_cloze_has_no_picture_to_band(self, db):
        cid = _card(db, "dan", card_type="cloze", image=None)
        assert (await _call("GET", f"{cid}/image/band")).status_code == 409


class TestSync:
    def test_the_band_is_still_known_after_anki_hands_the_picture_back(self, db, media_dir, tmp_path_factory):
        """The media refresh reads the note's Image field every sync: it must find this row, not make a bare one."""
        cid = _card(db)
        vocab_media.put_band(db, cid, "lgk_ordning_aaaa1111.jpg", LINE)
        name = db.get_image_filename(cid)
        anki = tmp_path_factory.mktemp("anki_media")
        (anki / name).write_bytes((media_dir / name).read_bytes())
        results = {"new_media": 0, "updated_media": 0, "unchanged_media": 0, "collapsed_media": 0}
        _refresh_media_for_collocation(anki, [f'<img src="{name}">'], cid, media_dir, db, results)
        assert db.get_image_filename(cid) == name
        assert db.get_picture_band(cid) == ("lgk_ordning_aaaa1111.jpg", LINE)

    def test_the_line_outlives_a_sync_that_cannot_find_its_file(self, db, media_dir, tmp_path_factory):
        """A media sync that failed leaves the note naming a file not in the folder yet: the row, and its line, stay."""
        cid = _card(db)
        vocab_media.put_band(db, cid, "lgk_ordning_aaaa1111.jpg", LINE)
        name = db.get_image_filename(cid)
        anki = tmp_path_factory.mktemp("anki_media")
        results = {"new_media": 0, "updated_media": 0, "unchanged_media": 0, "collapsed_media": 0}
        _refresh_media_for_collocation(anki, [f'<img src="{name}">'], cid, media_dir, db, results)
        assert db.get_picture_band(cid) == ("lgk_ordning_aaaa1111.jpg", LINE)
        assert results["collapsed_media"] == 0

    @pytest.mark.parametrize("theirs", ["file", "inline", "none"])
    def test_a_picture_edit_not_yet_pushed_is_left_alone(self, db, media_dir, tmp_path_factory, theirs):
        """Saved after this sync's push: the note still shows the old picture, and the next push brings the new one."""
        cid = _card(db)
        vocab_media.put_band(db, cid, "lgk_ordning_aaaa1111.jpg", LINE)
        anki = tmp_path_factory.mktemp("anki_media")
        (anki / "old.jpg").write_bytes(OTHER)
        (anki / "said.mp3").write_bytes(b"ID3")
        field = {
            "file": '<img src="old.jpg">',
            "inline": f'<img src="data:image/jpeg;base64,{base64.b64encode(OTHER).decode()}">',
            "none": "",
        }[theirs]
        results = {"new_media": 0, "updated_media": 0, "unchanged_media": 0, "collapsed_media": 0}
        fields = [field, "[sound:said.mp3]"]
        _refresh_media_for_collocation(anki, fields, cid, media_dir, db, results, image_pending=True)
        assert db.get_picture_band(cid) == ("lgk_ordning_aaaa1111.jpg", LINE)
        assert db.get_audio_filename(cid) == "said.mp3"  # only the picture waits
        assert results["new_media"] == 1
        _refresh_media_for_collocation(anki, fields, cid, media_dir, db, results)
        assert db.get_picture_band(cid) != ("lgk_ordning_aaaa1111.jpg", LINE)  # control: without the flag Anki wins

    def test_only_cards_with_an_image_flag_count_as_pending(self, db):
        pictured, worded, clean = (_card(db, w, image=None) for w in ("ordning", "hund", "katt"))
        db.add_dirty_field_by_id(pictured, "translation")
        db.add_dirty_field_by_id(pictured, "image")
        db.add_dirty_field_by_id(worded, "translation")
        assert db.list_image_pending_ids() == {pictured}
        assert clean not in db.list_image_pending_ids()

    async def test_taking_off_a_band_whose_photo_is_gone_is_said(self, db, media_dir):
        cid = _card(db)
        vocab_media.put_band(db, cid, "lgk_ordning_aaaa1111.jpg", LINE)
        (media_dir / "lgk_ordning_aaaa1111.jpg").unlink()
        assert (await _call("DELETE", f"{cid}/image/band")).status_code == 409
        assert (await _call("POST", f"{cid}/image/band/preview", json={"line": LINE})).status_code == 409
        assert db.get_picture_band(cid)[1] == LINE
