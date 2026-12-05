"""The take check's model, MMS-1b-all with one adapter — the only place this plugin imports transformers.

Thin on purpose, and excluded from coverage for the reason
``app/plugins/languages/no/alignment.py`` is: running it means downloading the
model. Every decision (the spelling, the scoring, the threshold, what happens on
a failure to load) lives in ``take_check.py`` and ``app.audio.take_check``,
both covered by model-free tests.
"""

from __future__ import annotations

import threading

import numpy as np

# One base model per id, whichever adapters ask for it: MMS-1b is about 4 GB in
# memory, and the consonant check (Cebuano) and the one-word listener (Tagalog)
# hear through different adapters of the same checkpoint. An adapter is a few
# MB, so a check swaps its adapter in before it listens, under this lock, rather
# than holding a second copy of the model.
_BASES: dict[str, tuple[object, object]] = {}
_LOCK = threading.Lock()


def _load_base(model_id: str) -> tuple[object, object]:
    from transformers import AutoProcessor, Wav2Vec2ForCTC

    processor = AutoProcessor.from_pretrained(model_id)
    return processor, Wav2Vec2ForCTC.from_pretrained(model_id).eval()


def _base(model_id: str) -> tuple[object, object]:
    with _LOCK:
        if model_id not in _BASES:
            _BASES[model_id] = _load_base(model_id)
        return _BASES[model_id]


class MmsListener:
    """MMS-1b-all heard through one language adapter: per-frame log-probabilities over that adapter's letters."""

    def __init__(self, model_id: str, adapter: str) -> None:
        self._processor, self._model = _base(model_id)
        self._adapter = adapter
        tokenizer = self._processor.tokenizer
        with _LOCK:
            # Each adapter has its own letters, in its own order: read them now,
            # while this adapter's table is the tokenizer's.
            tokenizer.set_target_lang(adapter)
            self.vocab = dict(tokenizer.get_vocab())
            self.blank = tokenizer.pad_token_id
            # Fetch the adapter's weights HERE, inside the factory TakeChecker
            # guards: a missing adapter is TAKE_CHECK_UNAVAILABLE and the take
            # renders unchecked, never an exception out of a render (review
            # 2026-12-04, F1). Later swaps read only the local cache.
            self._model.load_adapter(adapter)

    def log_probs(self, samples: np.ndarray) -> np.ndarray:
        import torch

        from app.audio.alignment import MODEL_SAMPLE_RATE

        inputs = self._processor(samples, sampling_rate=MODEL_SAMPLE_RATE, return_tensors="pt")
        with _LOCK, torch.no_grad():
            # Only on a change (transformers logs a line for every no-op call),
            # and from the cache __init__ filled: no Hub request per swap (F2).
            if getattr(self._model, "target_lang", None) != self._adapter:
                self._model.load_adapter(self._adapter, local_files_only=True)
            logits = self._model(inputs.input_values).logits[0]
        return torch.log_softmax(logits, dim=-1).numpy().astype(np.float64)


def create_consonant_model(model_id: str) -> MmsListener:
    from app.plugins.languages.ceb.take_check import CONSONANT_ADAPTER

    return MmsListener(model_id, CONSONANT_ADAPTER)


def create_listener(model_id: str) -> MmsListener:
    from app.plugins.languages.ceb.take_check import LISTENER_ADAPTER

    return MmsListener(model_id, LISTENER_ADAPTER)
