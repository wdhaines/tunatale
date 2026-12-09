"""A deck whose UI-label cards have all arrived (tunatale-ka0f).

A language that registers a UI card list adds up to three cards on its first sync
(``AnkiSync.release_ui_cards``). Tests that use such a language as a generic sync
language, and count what one sync mints, record the list as already handled here.
"""

from __future__ import annotations

from app.languages import get_ui_cards_path
from app.srs.database import SRSDatabase
from app.srs.ui_cards import load_ui_cards


def ui_cards_already_released(db: SRSDatabase, language_code: str) -> None:
    path = get_ui_cards_path(language_code)
    for card in load_ui_cards(path) if path is not None else []:
        db.record_ui_release(card.key, "2000-01-01", "present")
