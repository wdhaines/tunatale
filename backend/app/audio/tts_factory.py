"""TTS adapter construction — two providers, routed by voice id.

The unofficial Edge Read Aloud adapter (once selectable through a provider
setting) was retired by ``tunatale-i69``, leaving Azure Speech as the only
implementation. Gemini-TTS voices arrived after that and needed a second
adapter, so ``get_tts_service`` now builds both and returns them behind
``RoutingTTSService``.

There is still nothing to select and, deliberately, nothing to fall back to.
A voice id names its provider, and the router honours that; if the named
adapter cannot render, the render fails. An automatic runtime swap would
splice a second provider's rendition of the "same" voice into a curriculum
silently, and voice-id parity is not voice parity.
"""

from __future__ import annotations

from pathlib import Path

from app.audio.azure_tts import AzureTTSService
from app.audio.gemini38_tts import Gemini38TTSService
from app.audio.gemini_tts import GeminiTTSService
from app.audio.ports import TTSService
from app.audio.take_check import checkers_by_locale
from app.audio.tts_router import RoutingTTSService
from app.audio.unchecked_takes import DIR_NAME, UncheckedTakes


def get_tts_service(cache_dir: Path | None = None) -> TTSService:
    """Return the routing TTS service, both adapters wired in.

    Args:
        cache_dir: Optional file-cache directory, shared by both adapters.
    """
    # The character ledger counts Azure spend, which is a per-provider fact —
    # it stays on the Azure adapter and is not attached to the other one.
    from app.audio.char_ledger import AzureCharacterLedger
    from app.config import settings

    # The same zone the usage readout uses (app/api/llm.py), so the month the UI
    # shows is the month synthesis is refused in.
    ledger = AzureCharacterLedger(settings.azure_tts_usage_ledger_path, reset_tz=settings.azure_tts_quota_reset_tz)
    azure = AzureTTSService(cache_dir=cache_dir, ledger=ledger)
    # Gemini only: it is the nondeterministic provider, so a re-drawn take can differ.
    # One checker lookup for both Gemini adapters, so each model loads once.
    checkers = checkers_by_locale()
    # A lesson pinned to a 3.8 model renders through this one (tunatale-tegj.5).
    # Always the app's own list, whatever *cache_dir* is: a card's word is drawn with no cache at all.
    unchecked = UncheckedTakes(settings.tts_cache_dir / DIR_NAME)
    v38 = Gemini38TTSService(cache_dir=cache_dir, take_checker=checkers, unchecked=unchecked)
    gemini = GeminiTTSService(cache_dir=cache_dir, take_checker=checkers, v38=v38, unchecked=unchecked)
    return RoutingTTSService(azure, gemini, cache_dir=cache_dir)
