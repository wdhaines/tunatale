"""Which spatial words get a drawn picture — and the data files that decide it.

``app.cards.spatial_picture`` maps a language's spatial words (``under``,
``sulod``, ``gor``) to a language-neutral concept, and draws it with
``app.cards.spatial_scenes`` (which has its own suite). This one pins the
ROUTING, the gloss guard that keeps a homograph off the wrong picture, and the
function-word veto that makes these words picture cards instead of clozes
(tunatale-hvj0).
"""

from __future__ import annotations

import hashlib
import json

import pytest

from app.cards.drawn_picture import drawn_picture
from app.cards.number_picture import number_picture
from app.cards.spatial_picture import gloss_matches, is_spatial_word, load_spatial_words, pair_cue, spatial_picture
from app.cards.spatial_scenes import SPATIAL_CONCEPTS, render_spatial_svg
from app.languages import get_function_words_path, get_spatial_path, known_language_codes
from app.srs.function_words import is_function_word

LANGS = tuple(sorted(c for c in known_language_codes() if get_spatial_path(c) is not None))


def _words(code: str) -> dict[str, str | list[str]]:
    return json.loads(get_spatial_path(code).read_text(encoding="utf-8"))["words"]


def _senses(value: str | list[str]) -> list[str]:
    """A word's concepts in priority order: a string is one sense, a list is several."""
    return value if isinstance(value, list) else [value]


class TestDataFiles:
    def test_every_language_that_teaches_vocabulary_registers_a_file(self) -> None:
        assert set(LANGS) == {"ceb", "no", "sl", "tl"}

    @pytest.mark.parametrize("code", LANGS)
    def test_every_word_names_a_concept_the_renderer_can_draw(self, code) -> None:
        unknown = {w: c for w, c in _words(code).items() if any(s not in SPATIAL_CONCEPTS for s in _senses(c))}
        assert unknown == {}

    @pytest.mark.parametrize("code", LANGS)
    def test_words_are_lowercase_single_tokens(self, code) -> None:
        bad = [w for w in _words(code) if w != w.casefold() or not w.isalpha()]
        assert bad == []

    @pytest.mark.parametrize("code", LANGS)
    def test_no_spatial_word_is_also_listed_as_a_function_word(self, code) -> None:
        # The veto makes an `include` entry for a spatial word dead data. Dead
        # data is where the next reader believes the wrong file, so it is refused.
        path = get_function_words_path(code)
        include = {w.casefold() for w in json.loads(path.read_text(encoding="utf-8")).get("include", [])}
        assert include & set(_words(code)) == set()

    @pytest.mark.parametrize("code", LANGS)
    def test_no_spatial_word_is_also_a_number(self, code) -> None:
        assert [w for w in _words(code) if number_picture(w, code) is not None] == []

    #: Pairs the user decided MAY share a picture: true synonyms, where a second
    #: drawing would invent a distinction the language does not make (Slovene
    #: poleg / zraven, both "beside"; "we can ignore the synonyms", 2026-09-29).
    #: Cebuano's existentials share theirs with their long forms (Wolff nía =
    #: anía, túa = atúa, náa = anáa; the user, 2026-10-22: "Share the drawing").
    _SYNONYMS_MAY_SHARE: dict[str, dict[str, list[str]]] = {
        "sl": {"beside": ["poleg", "zraven"]},
        # The Cebuano groups below are words that share a FIRST concept (tunatale-tofg.5):
        # the picture a word is drawn with on a gloss only its first sense names.
        "ceb": {
            "is_here_both": ["ania", "nia"],
            "is_there_far": ["atua", "tua"],
            "is_there_yours": ["anaa", "naa"],
            "this_mine": ["kari", "kiri", "ri"],
            "this_both": ["kani", "kini"],
            "is_here_mine": ["adia", "dia"],
            "was_there_yours": ["diha", "dinha"],
            "of_this_mine": ["iri", "niari", "niiri"],
            "of_this_both": ["ani", "ini", "niani", "niini"],
            "of_that_yours": ["ana", "niana"],
            # Wolff 1A: 'to' is the short form of kádto (tunatale-tofg.19, design R8).
            "that_far": ["kadto", "to"],
        },
    }

    @pytest.mark.parametrize("code", ["no", "ceb", "sl", "tl"])
    def test_no_two_words_share_a_picture(self, code) -> None:
        """A picture card must not be ambiguous: distinct words, distinct drawings.

        A word's picture is its FIRST listed concept, the one the gloss guard
        tries first (a multi-sense word is drawn with a later concept only on a
        gloss the first does not match, and the card's gloss names one sense).

        The user found inn and innenfor on one picture (2026-09-29); six groups
        of Norwegian words, two Cebuano pairs (kilid/tupad, taliwala/tunga) and
        two Slovene ones (nad/zgoraj, pod/spodaj) shared one then. The only
        sharing left is the user's recorded synonym exception above.
        """
        first = {w: _senses(c)[0] for w, c in _words(code).items()}
        shared = {c: sorted(w for w, k in first.items() if k == c) for c in set(first.values())}
        assert {c: ws for c, ws in shared.items() if len(ws) > 1} == self._SYNONYMS_MAY_SHARE.get(code, {})

    def test_a_language_without_a_file_has_no_spatial_words(self) -> None:
        assert load_spatial_words("en") == {}
        assert spatial_picture("under", "en", "under") is None


class TestGlossGuard:
    @pytest.mark.parametrize(
        ("concept", "gloss"),
        [
            ("under", "below; down; low"),
            ("above", "top; above"),
            ("above", "high"),
            ("right", "right (side)"),
            ("right", "turn right"),
            ("behind", "behind, at the back"),
            ("beside", "side"),
            ("in_front", "in front of"),
            ("in_front", "front"),
            ("in", "inside, within"),
            ("out", "outside"),
            ("between", "between"),
            ("up", "UP"),
            # The eight added 2026-09-29, on the glosses their Norwegian words carry.
            ("into", "in, into"),
            ("within", "inside, within"),
            ("outside_of", "outside"),
            ("outdoors", "outside; outdoors"),
            ("up_there", "up (there)"),
            ("down_there", "down (there)"),
            ("further_down", "below"),
            ("further_up", "above"),
            ("side", "side"),
            ("middle", "middle, centre"),
            ("first", "first"),
            ("first", "at first; firstly"),
            ("last", "last"),
            ("last", "last; latest"),
            # The flag pair (2026-10-14), on the glosses the Cebuano cards carry.
            ("from", "come from"),
            ("from", "from"),
            ("toward", "going"),
            ("toward", "towards; heading to"),
            # Cebuano's four distances, on the glosses the deck carries.
            ("this_both", "this (near you and me)"),
            ("this_mine", "this (near me, not you)"),
            ("that_yours", "that (near you)"),
            ("that_far", "that (far from us both)"),
            ("here_both", "here"),
            ("here_mine", "here (near me, not you)"),
            ("there_yours", "there (near you)"),
            ("there_far", "over there"),
            ("to_here_both", "here"),
            ("to_there_far", "there"),
            # Someone present, on the Wolff 1 lesson's gloss for nia.
            ("is_here_both", "is here (near you and me)"),
            ("is_there_far", "is there (far from us both)"),
            # The long forms, on the glosses next_words.tsv gives them.
            ("is_here_both", "there exists (near both the speaker and listener)"),
            ("is_there_far", "there exists (far from both the speaker and listener)"),
            # naa, on the owner's card and on Wolff's anáa {1}.
            ("is_there_yours", "there is; is at (a place)"),
            ("is_there_yours", "be there (near you)"),
            # The three question words, on their cards' glosses (tunatale-fau0.8).
            ("where_is", "where is (now)"),
            ("where_was", "where (past); the place where"),
            ("where_to", "where to; where (future)"),
        ],
    )
    def test_a_gloss_that_names_the_relation_matches(self, concept, gloss) -> None:
        assert gloss_matches(concept, gloss)

    @pytest.mark.parametrize(
        ("concept", "gloss"),
        [
            # The live homographs this guard exists for (Cebuano, 2026-09-28):
            ("left", "none"),  # wala
            ("right", "believe"),  # tuo
            ("between", "half"),  # tunga
            ("left", ""),
            ("up", "upset"),  # a word containing the keyword is not the keyword
            ("on", "only"),
            ("in", "inch"),
            ("last", "lasting"),
            ("first", "fir"),
            ("from", "frome"),
            ("toward", "tow"),
            ("this_both", "thistle"),
            ("there_far", "therefore"),
            ("is_here_both", "where"),
            ("is_there_far", "gone"),
            ("is_there_yours", "has"),  # Wolff's anáa {3}
            ("is_there_yours", "therefore"),
            ("where_to", "hope"),  # Wolff's other ása
            ("where_was", "the end of a movie"),  # Wolff's other dìín
            ("where_is", "nowhere"),
        ],
    )
    def test_a_gloss_that_does_not_name_the_relation_refuses(self, concept, gloss) -> None:
        assert not gloss_matches(concept, gloss)

    def test_every_concept_has_keywords(self) -> None:
        assert all(gloss_matches(c, c.replace("_", " ")) for c in SPATIAL_CONCEPTS)


class TestDispatch:
    @pytest.mark.parametrize(
        ("word", "code", "gloss", "concept"),
        [
            ("under", "no", "under", "under"),
            ("opp", "no", "up", "up"),
            ("inni", "no", "inside", "in"),
            ("foran", "no", "in front of", "in_front"),
            ("sulod", "ceb", "inside", "in"),
            ("ubos", "ceb", "below; down; low", "under"),
            ("likod", "ceb", "back (behind)", "behind"),
            ("gor", "sl", "up", "up"),
            ("zunaj", "sl", "outside", "out"),
            ("kaliwa", "tl", "to the left", "left"),
            ("Under", "no", "under", "under"),
            # The user's report (2026-09-29): inn and innenfor were one picture.
            ("inn", "no", "in", "into"),
            ("innenfor", "no", "inside, within", "within"),
            ("utenfor", "no", "outside", "outside_of"),
            ("ute", "no", "outside", "outdoors"),
            ("ut", "no", "out", "out"),
            ("oppe", "no", "up", "up_there"),
            ("nede", "no", "down", "down_there"),
            ("nedenfor", "no", "below", "further_down"),
            ("ovenfor", "no", "above", "further_up"),
            # The user's report (2026-10-06): oppå had a photo. `på` stays a
            # cloze, so no Norwegian word had claimed the `on` picture.
            ("oppå", "no", "on top of", "on"),
            # A place in a line (the user, 2026-10-06: "sist made me think of this").
            ("først", "no", "first", "first"),
            ("sist", "no", "last", "last"),
            # The user's report (2026-12-02): her had LanGeek's "here" photo.
            ("her", "no", "here", "here_both"),
            ("hit", "no", "here", "to_here_both"),
            ("der", "no", "there", "there_far"),
            ("dit", "no", "there", "to_there_far"),
            # "Also una first?" (the user, 2026-10-06). The Cebuano base list
            # glosses it "first"; Tagalog's una is the same word.
            ("una", "ceb", "first", "first"),
            ("una", "tl", "first; ahead", "first"),
            # una's partner (Tanangkingsing 2009 p. 311: sequential una 'be first', ulahi 'be last');
            # Wolff ulahi {1} 'last in a group to do s.t.' (tunatale-sg97). Live card 971 is glossed "last".
            ("ulahi", "ceb", "last", "last"),
            # Cebuano (2026-09-29): kilid shared tupad's "beside", tunga shared
            # taliwala's "between".
            ("kilid", "ceb", "side", "side"),
            ("tunga", "ceb", "middle", "middle"),
            ("tupad", "ceb", "beside", "beside"),
            ("taliwala", "ceb", "between", "between"),
            # Slovene (2026-09-29): the Norwegian going/being split again — nad
            # "above (something)" vs zgoraj "up there", pod vs spodaj.
            ("zgoraj", "sl", "up; upstairs", "up_there"),
            ("spodaj", "sl", "down; downstairs", "down_there"),
            ("nad", "sl", "above", "above"),
            ("pod", "sl", "under", "under"),
            # A place in a line in Slovene too (tunatale-sg97): SSKJ² pŕvi 1, zádnji 2-3.
            ("prvi", "sl", "first", "first"),
            ("zadnji", "sl", "last", "last"),
            ("prvi", "sl", "1st", "first"),  # the live deck's own gloss (card 257, 2026-12-15)
            ("zadnji", "sl", "last; final", "last"),
            # Productive roots the POS route had made clozes (the user, 2026-10-14:
            # "it's about pictureability"); drawn with a flag for the place.
            ("gikan", "ceb", "come from", "from"),
            ("padulong", "ceb", "going", "toward"),
            # Four distances (the user, 2026-10-14: "Kini could be a good svg?",
            # then "Keep kiri/diri").
            ("kini", "ceb", "this (near you and me)", "this_both"),
            ("kiri", "ceb", "this (near me, not you)", "this_mine"),
            ("kana", "ceb", "that (near you)", "that_yours"),
            ("kadto", "ceb", "that (far from us both)", "that_far"),
            ("dinhi", "ceb", "here", "here_both"),
            ("diri", "ceb", "here (near me, not you)", "here_mine"),
            ("diha", "ceb", "there (near you)", "there_yours"),
            ("didto", "ceb", "over there", "there_far"),
            # The existential short forms (Wolff nía = anía, túa = atúa): someone
            # IS there. The long forms share the short forms' pictures (the user,
            # 2026-10-22), and naa/anaa is drawn near you (Wolff anáa {1}).
            ("nia", "ceb", "is here (near you and me)", "is_here_both"),
            ("Nia", "ceb", "is here", "is_here_both"),
            ("tua", "ceb", "is there (far)", "is_there_far"),
            ("ania", "ceb", "there exists (near both the speaker and listener)", "is_here_both"),
            ("atua", "ceb", "there exists (far from both the speaker and listener)", "is_there_far"),
            ("naa", "ceb", "there is; is at (a place)", "is_there_yours"),
            ("anaa", "ceb", "be there (near you)", "is_there_yours"),
            # Three "where" words split by time (Wolff 2 A 2; the owner, 2026-12-19: "not the
            # same word"). asa and diin shared one photograph until then (tunatale-fau0.8).
            ("hain", "ceb", "where is (now)", "where_is"),
            ("diin", "ceb", "where (past); the place where", "where_was"),
            ("asa", "ceb", "where to; where (future)", "where_to"),
            ("asa", "ceb", "where", "where_to"),
        ],
    )
    def test_a_spatial_word_is_drawn_as_its_concept(self, word, code, gloss, concept) -> None:
        picture = spatial_picture(word, code, gloss)
        assert picture is not None
        cue = pair_cue(word, code)  # a demonstrative pair's card carries its band (tunatale-avcl)
        svg = render_spatial_svg(concept, *cue) if cue else render_spatial_svg(concept)
        assert picture.svg == svg
        assert picture.filename == f"spatial_{concept}_{hashlib.sha256(svg).hexdigest()[:8]}.svg"

    @pytest.mark.parametrize(
        ("word", "code", "gloss"),
        [
            ("wala", "ceb", "none"),  # a homograph of "left", glossed as its other sense
            ("tunga", "ceb", "half"),
            ("naa", "ceb", "has"),  # Wolff's anáa {3}: a possession, not a presence
            # SSKJ² homographs (tunatale-sg97): zádnji 1 is the back of a thing, pŕvi 2 the
            # best and pŕvi 4 the front; neither is a place in a line.
            ("zadnji", "sl", "rear; back; hind"),
            # Wolff ulahi {2} 'late' is the commoner sense (Bunye & Yap: "late, tardy").
            ("ulahi", "ceb", "late, tardy"),
            # katapusan is the END (Wolff tápus ka-an n {1}; B&Y "the end, conclusion"), not listed.
            ("katapusan", "ceb", "the end; last"),
            ("prvi", "sl", "best; top-grade"),
            ("prvi", "sl", "front"),
            ("asa", "ceb", "hope"),  # Wolff's other ása
            ("under", "no", ""),  # no gloss: cannot confirm the sense, so no picture
            ("hus", "no", "house"),  # not a spatial word at all
            ("fem", "no", "five"),
        ],
    )
    def test_anything_else_is_left_on_its_route(self, word, code, gloss) -> None:
        assert spatial_picture(word, code, gloss) is None

    @pytest.mark.parametrize(
        ("word", "gloss", "concept"),
        [
            # A word with several senses is drawn as the sense its gloss names (tunatale-tofg.5).
            ("didto", "over there", "there_far"),
            ("didto", "was there (far, past)", "was_there_far"),
            ("dinhi", "here (near you and me)", "here_both"),
            ("diri", "was here (near me)", "was_here_mine"),
            ("adto", "there (far, future); go there", "will_be_there_far"),
            ("adto", "of that (far)", "of_that_far"),
            ("anhi", "here; come here", "will_be_here_both"),
            ("ari", "will be here (future; near me, not near you)", "will_be_here_mine"),
            ("ari", "of this (near me)", "of_this_mine"),
            ("niini", "of this; to this", "of_this_both"),
            ("dia", "is here (near me, not you)", "is_here_mine"),
            ("ngadto", "there (far)", "there_far"),
        ],
    )
    def test_a_multi_sense_word_is_drawn_as_the_sense_its_gloss_names(self, word, gloss, concept) -> None:
        picture = spatial_picture(word, "ceb", gloss)
        assert picture is not None
        assert picture.filename.startswith(f"spatial_{concept}_")

    @pytest.mark.parametrize(("word", "gloss"), [("adto", "far"), ("ari", "mine")])
    def test_no_sense_whose_guard_the_gloss_misses_is_drawn(self, word, gloss) -> None:
        assert spatial_picture(word, "ceb", gloss) is None


class TestDrawnPicture:
    def test_a_number_is_drawn_as_a_number_whatever_the_gloss(self) -> None:
        assert drawn_picture("fem", "no", "") == number_picture("fem", "no")
        assert drawn_picture("singko", "ceb", "five") == number_picture("singko", "ceb")

    def test_a_spatial_word_is_drawn_as_its_concept(self) -> None:
        assert drawn_picture("under", "no", "under") == spatial_picture("under", "no", "under")

    def test_an_ordinary_word_has_no_drawing(self) -> None:
        assert drawn_picture("hus", "no", "house") is None


class TestFunctionWordVeto:
    """A spatial word is a picture card, never a cloze (the user, 2026-09-28)."""

    @pytest.mark.parametrize(
        ("word", "code"),
        [("under", "no"), ("over", "no"), ("mellom", "no"), ("pod", "sl"), ("gikan", "ceb"), ("padulong", "ceb")],
    )
    def test_a_spatial_word_is_not_a_function_word(self, word, code) -> None:
        assert is_spatial_word(word, code)
        assert not is_function_word(word, code)

    @pytest.mark.parametrize(("word", "code"), [("under", "no"), ("nad", "sl")])
    def test_the_veto_outranks_a_closed_class_pos_tag(self, word, code) -> None:
        # The mint's fork passes the deck's UPOS; ADP is in every `pos` set.
        assert not is_function_word(word, code, upos="ADP")

    @pytest.mark.parametrize(("word", "code"), [("på", "no"), ("i", "no"), ("na", "sl"), ("sa", "ceb")])
    def test_the_polysemous_prepositions_stay_clozes(self, word, code) -> None:
        # Deliberately NOT mapped: `på mandag`, `i dag`, `na pošti` are not
        # places, and the cloze drills the preposition CHOICE, which is the
        # difficulty. A picture of "on" would teach the wrong half.
        assert not is_spatial_word(word, code)
        assert is_function_word(word, code)
