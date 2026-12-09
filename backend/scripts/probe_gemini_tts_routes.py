#!/usr/bin/env python3
"""Probe which Google routes serve a Gemini TTS model, and what each accepts (tunatale-tegj.1).

Google retires gemini-2.5-flash-tts on 2027-06-15. This is the reach spike for
its successors: it sends one short Cebuano line down every route Google offers
and records the status, the body, the output format and the billed tokens.
Every route sends a 2.5 model beside the new one in the SAME request shape, so a
404 on the new model is told apart from a wrong URL by the control's 200.

Routes:

- ``cloudtts``  Cloud Text-to-Speech ``text:synthesize`` with ``voice.model_name``
  (the route the live adapter uses: service-account OAuth, postpaid).
- ``vertex``    Vertex AI ``generateContent`` in ``global`` and ``us-central1``
  (service-account OAuth, postpaid).
- ``geminiapi`` The Gemini API on AI Studio (``GEMINI_API_KEY``, prepaid credits).
- ``vertexopts`` On Vertex global: every voice, ``speechMetadata.style``, a
  language code; plus the style field sent to the 2.5 control.
- ``options``   On the Gemini API: every voice, a language code, a speed field,
  a style prompt. Sent only to the 3.8 models.

Takes go to a research folder and never to the live TTS cache. Each call is a
few seconds of audio (~25 audio tokens a second); the whole default run is
about 2,500 audio tokens, a few cents. ``--dry-run`` prints the plan only.

    uv run python scripts/probe_gemini_tts_routes.py --out ~/TunaTaleLive/research/gemini38-reach-2026-12-09
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

NEW_MODELS = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")
# The control on each route: the model today's lessons render with, by the name
# that route knows it under.
CONTROL = {
    "cloudtts": "gemini-2.5-flash-tts",
    "vertex": "gemini-2.5-flash-tts",
    "geminiapi": "gemini-2.5-flash-preview-tts",
}
VOICES = ("Kore", "Despina", "Charon", "Orus", "Algenib")
LINE = "Maayong buntag. Asa ka padulong karon?"
LOCALE = "ceb-PH"
STYLE_FIELD = "slowly and warmly, like a teacher speaking to a beginner"
STYLE = "Say this slowly and warmly, like a teacher speaking to a beginner:"


@dataclass
class Call:
    label: str
    route: str
    model: str
    method: str
    url: str
    body: dict[str, Any] | None
    auth: str  # "oauth" | "key"
    result: dict[str, Any] = field(default_factory=dict)


def _gen_body(voice: str = "Kore", text: str = LINE, style: str | None = None, **speech_extra: Any) -> dict[str, Any]:
    speech: dict[str, Any] = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}, **speech_extra}
    part: dict[str, Any] = {"text": text}
    if style is not None:
        # 3.8's delivery field (docs 2026-12-09): beside the text, inside the part.
        part["speechMetadata"] = {"style": style}
    return {
        "contents": [{"role": "user", "parts": [part]}],
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": speech},
    }


def _cloudtts_body(model: str) -> dict[str, Any]:
    return {
        "input": {"text": LINE},
        "voice": {"languageCode": LOCALE, "name": "Kore", "model_name": model},
        "audioConfig": {"audioEncoding": "MP3", "speakingRate": 1.0},
    }


def plan(project: str, routes: set[str]) -> list[Call]:
    calls: list[Call] = []
    if "cloudtts" in routes:
        url = "https://texttospeech.googleapis.com/v1/text:synthesize"
        for model in (*NEW_MODELS, CONTROL["cloudtts"]):
            calls.append(Call(f"cloudtts-{model}", "cloudtts", model, "POST", url, _cloudtts_body(model), "oauth"))
    if "vertex" in routes:
        for loc in ("global", "us-central1", "us"):
            host = _vertex_host(loc)
            for model in (*NEW_MODELS, CONTROL["vertex"]):
                url = f"https://{host}/v1/projects/{project}/locations/{loc}/publishers/google/models/{model}:generateContent"
                calls.append(Call(f"vertex-{loc}-{model}", "vertex", model, "POST", url, _gen_body(), "oauth"))
    gapi = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    if "geminiapi" in routes:
        for model in (*NEW_MODELS, CONTROL["geminiapi"]):
            calls.append(
                Call(f"geminiapi-{model}", "geminiapi", model, "POST", gapi.format(model=model), _gen_body(), "key")
            )
    if "options" in routes:
        for model in NEW_MODELS:
            url = gapi.format(model=model)
            for voice in VOICES[1:]:
                calls.append(Call(f"voice-{voice}-{model}", "options", model, "POST", url, _gen_body(voice), "key"))
            calls.append(
                Call(f"lang-ceb-{model}", "options", model, "POST", url, _gen_body(languageCode=LOCALE), "key")
            )
            calls.append(Call(f"speed-{model}", "options", model, "POST", url, _gen_body(speakingRate=0.8), "key"))
            calls.append(
                Call(f"style-{model}", "options", model, "POST", url, _gen_body(text=f"{STYLE} {LINE}"), "key")
            )
    if "vertexopts" in routes:
        for model in NEW_MODELS:
            url = _vertex_url(project, "global", model)
            for voice in VOICES[1:]:
                calls.append(
                    Call(f"vx-voice-{voice}-{model}", "vertexopts", model, "POST", url, _gen_body(voice), "oauth")
                )
            calls.append(
                Call(f"vx-style-{model}", "vertexopts", model, "POST", url, _gen_body(style=STYLE_FIELD), "oauth")
            )
            calls.append(
                Call(f"vx-lang-ceb-{model}", "vertexopts", model, "POST", url, _gen_body(languageCode=LOCALE), "oauth")
            )
        url = _vertex_url(project, "global", CONTROL["vertex"])
        calls.append(
            Call(
                f"vx-style-{CONTROL['vertex']}",
                "vertexopts",
                CONTROL["vertex"],
                "POST",
                url,
                _gen_body(style=STYLE_FIELD),
                "oauth",
            )
        )
    return calls


def _vertex_host(loc: str) -> str:
    if loc == "global":
        return "aiplatform.googleapis.com"
    if loc in ("us", "eu"):
        return f"aiplatform.{loc}.rep.googleapis.com"
    return f"{loc}-aiplatform.googleapis.com"


def _vertex_url(project: str, loc: str, model: str) -> str:
    return f"https://{_vertex_host(loc)}/v1/projects/{project}/locations/{loc}/publishers/google/models/{model}:generateContent"


def _oauth_token() -> str:
    import google.auth.transport.requests

    from app.audio.gemini_tts import _default_credentials

    creds = _default_credentials()
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def _api_key() -> str:
    for line in Path(".env").read_text().splitlines():
        if line.startswith("GEMINI_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"')
    sys.exit("GEMINI_API_KEY is not in backend/.env")


def _save_audio(out: Path, label: str, call: Call, payload: dict[str, Any]) -> None:
    if call.route == "cloudtts":
        data = base64.b64decode(payload["audioContent"])
        path = out / f"{label}.mp3"
        path.write_bytes(data)
        call.result.update(mime="audio/mpeg", bytes=len(data), file=path.name)
        return
    part = payload["candidates"][0]["content"]["parts"][0]["inlineData"]
    data = base64.b64decode(part["data"])
    mime = part["mimeType"]
    rate = 24000
    for piece in mime.split(";"):
        if piece.strip().startswith("rate="):
            rate = int(piece.split("=")[1])
    path = out / f"{label}.wav"
    import wave

    if mime == "audio/wav":
        # 3.8 answers with a whole WAV file; 2.5 with bare PCM (audio/L16). Measured 2026-12-09.
        path.write_bytes(data)
        with wave.open(str(path)) as w:
            rate, frames = w.getframerate(), w.getnframes()
        call.result.update(mime=mime, bytes=len(data), seconds=round(frames / rate, 2), file=path.name)
        call.result["usage"] = payload.get("usageMetadata")
        call.result["modelVersion"] = payload.get("modelVersion")
        return
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)
    call.result.update(mime=mime, bytes=len(data), seconds=round(len(data) / 2 / rate, 2), file=path.name)
    call.result["usage"] = payload.get("usageMetadata")
    call.result["modelVersion"] = payload.get("modelVersion")


def run(calls: list[Call], out: Path, pace: float) -> None:
    token = _oauth_token() if any(c.auth == "oauth" for c in calls) else ""
    key = _api_key() if any(c.auth == "key" for c in calls) else ""
    project = ""
    with httpx.Client(timeout=120) as http:
        for call in calls:
            headers = {"Content-Type": "application/json"}
            if call.auth == "oauth":
                headers["Authorization"] = f"Bearer {token}"
                project = call.url.split("/projects/")[1].split("/")[0] if "/projects/" in call.url else project
                if project:
                    headers["x-goog-user-project"] = project
            else:
                headers["x-goog-api-key"] = key
            started = time.monotonic()
            response = http.request(call.method, call.url, headers=headers, json=call.body)
            call.result.update(status=response.status_code, elapsed=round(time.monotonic() - started, 2))
            try:
                payload = response.json()
            except ValueError:
                payload = {"raw": response.text[:500]}
            if response.status_code == 200:
                try:
                    _save_audio(out, call.label, call, payload)
                except (KeyError, IndexError) as exc:
                    call.result["parse_error"] = repr(exc)
                    call.result["body"] = json.dumps(payload)[:800]
            else:
                call.result["body"] = json.dumps(payload)[:800]
            print(
                f"{call.label:50} {call.result.get('status')} {call.result.get('seconds', '')} "
                f"{(call.result.get('body') or '')[:160]}",
                flush=True,
            )
            time.sleep(pace)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--routes", default="cloudtts,vertex,geminiapi,options")
    parser.add_argument("--project", default="tagalog-tts")
    parser.add_argument("--pace", type=float, default=2.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    calls = plan(args.project, set(args.routes.split(",")))
    if args.dry_run:
        for c in calls:
            print(c.label, c.url)
        print(f"{len(calls)} calls")
        return
    args.out.mkdir(parents=True, exist_ok=True)
    run(calls, args.out, args.pace)
    record = [
        {"label": c.label, "route": c.route, "model": c.model, "url": c.url, "request": c.body, **c.result}
        for c in calls
    ]
    (args.out / "probe.json").write_text(json.dumps(record, indent=2, ensure_ascii=False))
    print(f"wrote {args.out / 'probe.json'}")


if __name__ == "__main__":
    main()
