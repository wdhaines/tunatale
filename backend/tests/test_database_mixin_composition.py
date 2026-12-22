"""Guards for the SRSDatabase mixin decomposition (god-module split).

(a) MRO pin: every expected base must stay in SRSDatabase.__mro__ — catches an
accidental `class SRSDatabase:` that drops the composition.
(b) Public-method-count pin: a mixin move that silently loses a method fails
here loudly instead of as an obscure AttributeError elsewhere.
"""

from app.srs.database import SRSDatabase
from app.srs.db_base import SRSDatabaseBase
from app.srs.db_collocations import DbCollocationsMixin
from app.srs.db_counts import DbCountsMixin
from app.srs.db_directions import DbDirectionsMixin
from app.srs.db_histogram import DbHistogramMixin
from app.srs.db_ignored_lemmas import DbIgnoredLemmasMixin
from app.srs.db_kv_cache import DbKvCacheMixin
from app.srs.db_lemma_cache import DbLemmaCacheMixin
from app.srs.db_listens import DbListensMixin
from app.srs.db_media import DbMediaMixin
from app.srs.db_queue import DbQueueMixin
from app.srs.db_revlog import DbRevlogMixin
from app.srs.db_sync import DbSyncMixin
from app.srs.db_sync_conflicts import DbSyncConflictsMixin

_EXPECTED_BASES = [
    DbCollocationsMixin,
    DbDirectionsMixin,
    DbQueueMixin,
    DbCountsMixin,
    DbRevlogMixin,
    DbSyncMixin,
    DbMediaMixin,
    DbKvCacheMixin,
    DbHistogramMixin,
    DbLemmaCacheMixin,
    DbListensMixin,
    DbIgnoredLemmasMixin,
    DbSyncConflictsMixin,
    SRSDatabaseBase,
]


def test_mixin_composition() -> None:
    for base in _EXPECTED_BASES:
        assert base in SRSDatabase.__mro__, base


def test_public_method_count_pinned() -> None:
    count = sum(1 for m in dir(SRSDatabase) if not m.startswith("_") and callable(getattr(SRSDatabase, m)))
    # 100 + count_interday_learning_due (Layer 79); the variant scan+hydrate
    # single-query merge was a net-zero swap; +get_unpushed_revlog_rows (Layer 80)
    # +list_media_by_collocation_and_filename +update_media_stat (media refresh optimisation)
    # +add_dirty_field_by_id (Step 6: manual image-update API)
    # +get_image_filenames (Step 6-tail: batched image lookup for /items)
    # +is_media_filename_referenced (fix #4), since removed: tunatale-ja9q
    # +record_listen, has_listen, count_listens, get_listened_lessons (lesson_listens)
    # +count_new_created_today (staged-listen creation budget)
    # +add_production_direction (just-in-time production mint, tunatale-qf6.2)
    # +count_words_awaiting_production, list_words_awaiting_production (its selection)
    # +set_base_collocation_id, get_base_collocation_id, get_covering_cloze
    #  (the base-cloze link: one word, two rows, one resolver — tunatale-qf6.9)
    # +get_inflection_candidates (the deck's own Inflections table as a dedup
    #  key — tunatale-qi4b; returns raw extras, NOT hydrated items, because the
    #  Norwegian deck has 2591 such rows and only the one winner is hydrated)
    # +set_translation_dirty (gloss retry backfills a translation and marks it
    #  for push, without re-keying the guid — tunatale-1wiw)
    # +mark_image_unavailable, is_image_unavailable (the pre-stage's verdict that
    #  a word cannot be pictured; the mint no longer fetches, so it cannot reach
    #  that verdict itself — tunatale-byw)
    # -get_due_collocations, -get_new_collocations (tunatale-1l26.5: superseded by
    #  get_due_items / get_new_items, which db_queue's own docstring already named
    #  as the richer form — "Like get_due_collocations but returns (id, SRSItem,
    #  language_code) tuples". No app code called either, and both were SHADOWED
    #  BY NAME by live route handlers in api/srs.py, so a grep for "is this used?"
    #  answered yes about a different symbol. Their three behaviour tests were
    #  consolidated onto get_due_items/get_new_items, not deleted.)
    # +get_cached_cloze_sentence, set_cached_cloze_sentence (the LLM tier
    #  `cloze_source`'s docstring names: a sentence for the closed-class words
    #  whose own notes carry no clozable example, written off the critical path
    #  because the mint makes no network call)
    # +set_cloze_sentence (the /review "try again" control writes the regenerated
    #  sentence and flags it; the next sync carries it to Anki — tunatale-keb0)
    # +list_production_cards_missing_images (the repair queue: production cards
    #  that already exist in Anki with no image and no cloze. A separate query
    #  rather than a widening of list_words_awaiting_production, because that one
    #  must keep excluding rows with a production direction or the mint doubles
    #  the card — the exclusion is right for minting and was silently wrong for
    #  image acquisition, which walks the same list)
    # +image_digest_owner (does any OTHER card already hold these exact image
    #  bytes? The cross-card half of a guard that lived only within one pass —
    #  16 Norwegian image files were each shown on 2+ different words)
    # +seed_review_state (a Cebuano starter card begins as a REVIEW card with
    #  stability carried over from its Tagalog cognate, and no revlog — u8nz.7)
    # +count_vocab_with_text (homographs: each meaning gets its own cloze and its
    #  own cached sentence, so the cache key must know the spelling is shared —
    #  tunatale-umbu)
    # +get_collocations_by_lemma_with_id (every row for a lemma, so a homograph
    #  resolves to the meaning its sentence uses — tunatale-u8nz.22)
    # -is_media_filename_referenced (tunatale-ja9q: no caller once swaps stopped
    #  deleting files — its one-DB answer was the bug)
    # +list_seen_vocab_missing_word_audio (the audio pre-stage's "already met"
    #  queue: metered TTS is rendered when a card is about to be heard, not at
    #  mint — tunatale-r8hk)
    # +get_homograph_surfaces (the review queue's "does another card share this
    #  spelling?", as one set per language. count_vocab_with_text answers the
    #  same question for one text, exact-case, one query each — the queue asks
    #  it of every item, casefolded — tunatale-p7ak)
    # +get_listens / +get_collocation_ids_by_disambig_key (the affix pace gate:
    #  on which study days a pattern's drill was heard, and which contrast cards
    #  are its cells — tunatale-ve4p.26)
    # +list_vocab_for_extras / +set_extras (a learner with no Anki gets the
    #  dictionary layers written into TT directly — tunatale-h0q3.2)
    # +list_shared_photo_groups (photographs two or more cards already share,
    #  for the one-off repair that re-pictures the less common word — tunatale-jlwy)
    # +get_media_filename / +update_sentence_card (the sentence card: its cue take is
    #  a second audio kind, and a card edit re-pushes both note fields — h0q3.42)
    # +sibling_groups, +list_sibling_rows, +get_collocation_by_anki_card_id (a lesson line's cards share one Anki note, so the queue
    #  buries them as siblings — h0q3.55)
    # +set_anki_ord (sync_pull records a card's Anki ord, the TEMPLATE sort key — h0q3.60)
    # +copy_media_row (a mined blank plays its line's takes, which another row of the
    #  line already holds — h0q3.52)
    # +count_steps_passed (a drill card's step counts the steps its answers have passed,
    #  read from tt_revlog — 5i1p.10, h0q3.73)
    # +rewrite_lesson_rows (a card the lesson corrected is updated in place, its whole
    #  line in one transaction, its guid kept — adxy)
    # +set_anki_card_mod (a push that leaves a row dirty records its own card write as
    #  the mod TT last saw, so the next push does not read it as Anki's — Layer 99)
    # +get_cloze_sentences_by_key_prefix (the pace gate reads a word pattern's
    #  evidence from the sentence cards' blanks — tunatale-ve4p.36)
    # +add_sentence_card_mark, +remove_sentence_card_mark, +sentence_card_marks (a list card
    #  the learner turned off is never minted again), +list_sibling_groups (the Grade page
    #  reads every line of a lesson, mined ones too — h0q3.66)
    # +relabel_collocation (a merged pair's survivor takes the text and key its note was
    #  already renamed to, with no dirty flag — h0q3.71)
    # +get_vocab_ids_by_text, +add_also_line (the same-answer apply finds a plan's cards by
    #  front and names a pair on the Also line, flagged for the push — fau0.3)
    # +remove_also_line (a spelling the converter decides comes off the Also line,
    #  flagged for the push — owner 2026-12-04)
    # +add_audio_report, +get_audio_report, +set_audio_report_candidate,
    #  +set_audio_report_verdict, +highest_forvo_index_tried, +get_audio_source (the Review
    #  card's 'sounds wrong' report draws a new take and keeps the learner's labels — n4hj)
    # +langeek_image_fingerprints, +set_media_fingerprints (a LanGeek drawing another card
    #  shows under other bytes is refused, by fingerprint — iiwm.15)
    # +list_drill_card_data (a word a drill card practises is not offered as a new word —
    #  5i1p.13)
    # +get_audio_filenames (the Cards list's audio_url, which "Sounds wrong?" needs — d4h5)
    # +ui_word_cards, +ui_counted_cards (which UI labels switch, and the latch — xqqz.4)
    # -11 (tunatale-5i1p.16): the lesson_reviews and pending-listen-grades mixins,
    #  has_counting_review_today and latest_listen_at retired with Mark as Listened
    # +list_card_data_spoken (the Grade plan's line spellings — sdhu)
    # +last_listen_at (Grade's "Studied N times, last on <date>" line — h0q3.72)
    # +set_grammar (an inflection cloze's hint becomes its verb parts, flagged for the
    #  push — h0q3.35)
    # +record_study (a study counts once per lesson per learner day — u3th)
    # +studied_today (the Grade page says whether today's study is already counted — zkgh)
    # +day_level_directions (a (re)learning row is day-level by its latest answer — pvqn, Layer 109)
    # +delete_sentence_rows_for_card_graves (a sentence card deleted in Anki is honoured — x6xn, Layer 111)
    # +get_queue_media (the review queue's media in one query — xnv9.3)
    # +request_production, production_request_states (the reader's Make a production card — dvdm.4)
    # +clear_production_request, decline_production_request (its served and declined ends — PR #582 review)
    # +record_same_meaning (the picture editor's same-meaning answer — fau0.5)
    # +held_connection (one connection for a whole due-counts request — 38ke)
    # +list_new_card_keys, +get_items_by_ids (the queue orders the new pool from its sort
    #  keys and builds only the cards it serves — xnv9.6)
    # +list_media_by_sha256, list_word_tts_since, replace_media_file (hearing the takes the
    #  box could not check, and swapping a bad one on every card that plays it — tunatale-bcrf)
    # +refresh_dictionary_also (the mint gives the row today's dictionary line, so the push after
    #  it can't write a stale one back — 3a69)
    # +list_new_cards_charged_today (who used the day's new cards, tunatale-h0q3.116)
    # +get_same_front_ids (whose front another card shares, so its Also line stays there — dqsl)
    # +dialogue_familiarity, set_dialogue_familiarity, clear_dialogue_familiarity (how well the learner
    #  knows each dialogue, which decides how often a dialogues-only run plays it — h0q3.119)
    # +get_picture_band, set_picture_band (the sentence band under a picture — fau0.7)
    # +list_image_pending_ids (a picture saved after a sync push outlives that sync's refresh — fau0.7)
    assert count == 199
