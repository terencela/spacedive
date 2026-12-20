"""Realtime wire formats ↔ one small event model.

Events (dicts with "type"):
  ready · audio{pcm, rate} · text{text} · heard{text} (user transcript) · said{text} (model transcript)
  interrupted · turn_complete · tool_calls{calls: [{id, name, args}]} · tool_cancel{ids}
  go_away{time_left} · resume_handle{handle} · usage{usage} · error{message}
  send{msgs} (the adapter has messages to send now, e.g. OpenAI's next response once every call is answered)
Transcripts come in pieces (Gemini: a few words at a time); the printer joins them into one line per turn.

Gemini Live (aistudio.google.com/api-reference/live, Dec 2026): one stateful WebSocket, client messages carry exactly
one of setup / clientContent / realtimeInput / toolResponse. Audio in 16-bit PCM 16 kHz, frames JPEG ≤ 1 fps,
audio out 16-bit PCM 24 kHz. OpenAI Realtime (GA events): session.update, input_audio_buffer.append (PCM 24 kHz),
images as conversation items, function calls via response.function_call_arguments.done.
"""
from __future__ import annotations

import base64
import json
import os
from typing import Any

import numpy as np


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _gemini_schema(s: dict[str, Any]) -> dict[str, Any]:
    """JSON schema → Gemini Schema (type names in upper case, the proto enum spelling)."""
    out: dict[str, Any] = {}
    for k, v in s.items():
        if k == "type":
            out[k] = str(v).upper()
        elif k == "properties":
            out[k] = {n: _gemini_schema(p) for n, p in v.items()}
        elif k == "items":
            out[k] = _gemini_schema(v)
        elif k in ("description", "enum", "required"):
            out[k] = v
    return out


def _decode(raw: str | bytes) -> dict[str, Any]:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


class Gemini:
    name = "gemini"
    in_rate = 16000
    out_rate = 24000
    max_fps = 1.0  # the Live API takes at most one frame per second
    URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"

    def __init__(self, model: str | None = None, voice: str | None = None) -> None:
        self.model = model or os.environ.get("SPACEDIVE_LIVE_MODEL", "gemini-4-live")
        self.voice = voice or os.environ.get("SPACEDIVE_LIVE_VOICE", "")

    def url(self) -> str:
        return os.environ.get("SPACEDIVE_LIVE_URL", self.URL)

    def headers(self, key: str) -> dict[str, str]:
        return {"x-goog-api-key": key}  # header, not ?key=, so the key never lands in a URL or log

    def setup(self, system: str, tools: list[dict[str, Any]], resume: str | None = None) -> list[dict[str, Any]]:
        gen: dict[str, Any] = {"responseModalities": ["AUDIO"]}
        if self.voice:
            gen["speechConfig"] = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice}}}
        # Low resolution by default: ~4x fewer tokens per frame, faster answers; controls are named via the
        # Accessibility tree, not read off pixels. SPACEDIVE_LIVE_MEDIA_RES=MEDIA_RESOLUTION_MEDIUM (or HIGH) for
        # small text; "default" leaves it to the server.
        res = os.environ.get("SPACEDIVE_LIVE_MEDIA_RES", "MEDIA_RESOLUTION_LOW").strip()
        if res and res.lower() != "default":
            gen["mediaResolution"] = res
        decls = []
        for t in tools:
            d: dict[str, Any] = {"name": t["name"], "description": t["description"],
                                 "parameters": _gemini_schema(t["parameters"])}
            if os.environ.get("SPACEDIVE_LIVE_BLOCKING", "0") == "1":
                d["behavior"] = "BLOCKING"
            decls.append(d)
        setup: dict[str, Any] = {
            "model": self.model if self.model.startswith("models/") else f"models/{self.model}",
            "generationConfig": gen,
            "systemInstruction": {"parts": [{"text": system}]},
            "tools": [{"functionDeclarations": decls}],
            "realtimeInputConfig": {"automaticActivityDetection": {"silenceDurationMs": 600}},
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            # Audio+video sessions end after ~2 minutes without compression; the sliding window keeps them going.
            "contextWindowCompression": {"slidingWindow": {}},
            "sessionResumption": {"handle": resume} if resume else {},
        }
        return [{"setup": setup}]

    def audio(self, pcm16: bytes) -> list[dict[str, Any]]:
        return [{"realtimeInput": {"audio": {"data": b64(pcm16), "mimeType": f"audio/pcm;rate={self.in_rate}"}}}]

    def frame(self, jpeg: bytes) -> list[dict[str, Any]]:
        return [{"realtimeInput": {"video": {"data": b64(jpeg), "mimeType": "image/jpeg"}}}]

    def text(self, text: str) -> list[dict[str, Any]]:
        return [{"realtimeInput": {"text": text}}]

    def end_audio(self) -> list[dict[str, Any]]:
        return [{"realtimeInput": {"audioStreamEnd": True}}]

    def tool_results(self, results: list[tuple[dict[str, Any], dict[str, Any]]],
                     frame: bytes | None = None) -> list[dict[str, Any]]:
        """`frame`: the screen right after the last call ran. It rides inside that call's answer, so the model judges
        the step on the picture it caused, never on a frame streamed before it (video and answers can arrive out of
        order)."""
        out = [{"id": c["id"], "name": c["name"], "response": r} for c, r in results]
        if frame and out:
            out[-1]["parts"] = [{"inlineData": {"mimeType": "image/jpeg", "data": b64(frame)}}]
        return [{"toolResponse": {"functionResponses": out}}]

    def parse(self, raw: str | bytes) -> list[dict[str, Any]]:
        m = _decode(raw)
        ev: list[dict[str, Any]] = []
        if "setupComplete" in m:
            ev.append({"type": "ready"})
        sc = m.get("serverContent")
        if sc:
            for p in (sc.get("modelTurn") or {}).get("parts", []):
                inline = p.get("inlineData")
                if inline and str(inline.get("mimeType", "")).startswith("audio/"):
                    rate = self.out_rate
                    if "rate=" in inline["mimeType"]:
                        try:
                            rate = int(inline["mimeType"].split("rate=")[1].split(";")[0])
                        except ValueError:
                            pass
                    ev.append({"type": "audio", "pcm": base64.b64decode(inline.get("data", "")), "rate": rate})
                elif p.get("text") and not p.get("thought"):
                    ev.append({"type": "text", "text": p["text"]})
            if (sc.get("inputTranscription") or {}).get("text"):
                ev.append({"type": "heard", "text": sc["inputTranscription"]["text"]})
            if (sc.get("outputTranscription") or {}).get("text"):
                ev.append({"type": "said", "text": sc["outputTranscription"]["text"]})
            if sc.get("interrupted"):
                ev.append({"type": "interrupted"})
            if sc.get("turnComplete"):
                ev.append({"type": "turn_complete"})
        tc = m.get("toolCall")
        if tc:
            calls = [{"id": c.get("id", ""), "name": c.get("name", ""), "args": c.get("args") or {}}
                     for c in tc.get("functionCalls", [])]
            ev.append({"type": "tool_calls", "calls": calls})
        if "toolCallCancellation" in m:
            ev.append({"type": "tool_cancel", "ids": m["toolCallCancellation"].get("ids", [])})
        if "goAway" in m:
            ev.append({"type": "go_away", "time_left": (m["goAway"] or {}).get("timeLeft", "")})
        sru = m.get("sessionResumptionUpdate")
        if sru and sru.get("resumable") and sru.get("newHandle"):
            ev.append({"type": "resume_handle", "handle": sru["newHandle"]})
        if "usageMetadata" in m:
            ev.append({"type": "usage", "usage": m["usageMetadata"]})
        if "error" in m:
            ev.append({"type": "error", "message": str(m["error"])[:300]})
        return ev


def resample(pcm16: bytes, src: int, dst: int) -> bytes:
    if src == dst or not pcm16:
        return pcm16
    a = np.frombuffer(pcm16, dtype="<i2").astype(np.float32)
    n = int(round(len(a) * dst / src))
    out = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a)
    return np.clip(out, -32768, 32767).astype("<i2").tobytes()


class OpenAI:
    name = "openai"
    in_rate = 16000   # what the session hands us (mic/files); resampled to the wire rate below
    wire_rate = 24000
    out_rate = 24000
    max_fps = 0.5     # images are billed per frame ($5 / 1M image tokens): at most one every 2 s
    URL = "wss://api.openai.com/v1/realtime"

    def __init__(self, model: str | None = None, voice: str | None = None) -> None:
        self.model = model or os.environ.get("SPACEDIVE_LIVE_OPENAI_MODEL", "gpt-realtime-2.1")
        self.voice = voice or os.environ.get("SPACEDIVE_LIVE_VOICE", "marin")
        self._pending: set[str] = set()   # calls of the current response not answered yet
        self._open = False                 # a response is streaming (between response.created and response.done)
        self._owed = False                 # answers went out, the follow-up response.create did not yet
        self._frames: list[str] = []       # ids of the screen frames still in the conversation, oldest first
        self._seq = 0
        self.keep_frames = 2

    def url(self) -> str:
        return os.environ.get("SPACEDIVE_LIVE_URL", f"{self.URL}?model={self.model}")

    def headers(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def setup(self, system: str, tools: list[dict[str, Any]], resume: str | None = None) -> list[dict[str, Any]]:
        fmt = {"type": "audio/pcm", "rate": self.wire_rate}
        return [{"type": "session.update", "session": {
            "type": "realtime",
            "model": self.model,
            "instructions": system,
            "output_modalities": ["audio"],
            "audio": {"input": {"format": fmt, "turn_detection": {"type": "server_vad", "silence_duration_ms": 600},
                                "transcription": {"model": "gpt-4o-mini-transcribe"}},
                      "output": {"format": fmt, "voice": self.voice}},
            "tools": [{"type": "function", "name": t["name"], "description": t["description"],
                       "parameters": t["parameters"]} for t in tools],
            "tool_choice": "auto",
        }}]

    def audio(self, pcm16: bytes) -> list[dict[str, Any]]:
        return [{"type": "input_audio_buffer.append", "audio": b64(resample(pcm16, self.in_rate, self.wire_rate))}]

    def frame(self, jpeg: bytes) -> list[dict[str, Any]]:
        """A frame is a conversation item: it stays (and is billed again each turn) until deleted. Only the newest
        `keep_frames` stay; older ones are deleted."""
        self._seq += 1
        fid = f"frame_{self._seq}"
        msgs: list[dict[str, Any]] = [{"type": "conversation.item.create", "item": {
            "id": fid, "type": "message", "role": "user",
            "content": [{"type": "input_image", "image_url": "data:image/jpeg;base64," + b64(jpeg)}]}}]
        self._frames.append(fid)
        while len(self._frames) > self.keep_frames:
            msgs.append({"type": "conversation.item.delete", "item_id": self._frames.pop(0)})
        return msgs

    def text(self, text: str) -> list[dict[str, Any]]:
        return [{"type": "conversation.item.create", "item": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}},
            {"type": "response.create"}]

    def end_audio(self) -> list[dict[str, Any]]:
        return []  # server VAD ends the turn on silence

    def tool_results(self, results: list[tuple[dict[str, Any], dict[str, Any]]],
                     frame: bytes | None = None) -> list[dict[str, Any]]:
        """Answers go out at once; the next response is asked for once, when every call of the response is answered
        and the response itself has ended (two calls in one response → one response.create, not two)."""
        msgs: list[dict[str, Any]] = [{"type": "conversation.item.create", "item": {
            "type": "function_call_output", "call_id": c["id"], "output": json.dumps(r, ensure_ascii=False)}}
            for c, r in results]
        if frame:  # the screen right after the step: an image item next to its answer, before the next response
            msgs += self.frame(frame)
        for c, _ in results:
            self._pending.discard(str(c.get("id") or ""))
        self._owed = True
        return msgs + self._follow_up()

    def _follow_up(self) -> list[dict[str, Any]]:
        if self._owed and not self._pending and not self._open:
            self._owed = False
            return [{"type": "response.create"}]
        return []

    def parse(self, raw: str | bytes) -> list[dict[str, Any]]:
        m = _decode(raw)
        t = m.get("type", "")
        if t in ("session.updated",):
            return [{"type": "ready"}]
        if t == "response.created":
            self._open = True
            return []
        if t in ("response.output_audio.delta", "response.audio.delta"):
            return [{"type": "audio", "pcm": base64.b64decode(m.get("delta", "")), "rate": self.out_rate}]
        if t in ("response.output_audio_transcript.done", "response.audio_transcript.done"):
            return [{"type": "said", "text": m.get("transcript", ""), "whole": True}]
        if t == "conversation.item.input_audio_transcription.completed":
            return [{"type": "heard", "text": m.get("transcript", ""), "whole": True}]
        if t in ("response.output_text.delta", "response.text.delta"):
            return [{"type": "text", "text": m.get("delta", "")}]
        if t == "input_audio_buffer.speech_started":
            return [{"type": "interrupted"}]
        if t == "response.function_call_arguments.done":
            try:
                args = json.loads(m.get("arguments") or "{}")
            except ValueError:
                args = {}
            if m.get("call_id"):
                self._pending.add(str(m["call_id"]))
            return [{"type": "tool_calls", "calls": [{"id": m.get("call_id", ""), "name": m.get("name", ""), "args": args}]}]
        if t == "response.done":
            self._open = False
            ev: list[dict[str, Any]] = [{"type": "turn_complete"}]
            if (m.get("response") or {}).get("usage"):
                ev.append({"type": "usage", "usage": m["response"]["usage"]})
            nxt = self._follow_up()
            if nxt:
                ev.append({"type": "send", "msgs": nxt})
            return ev
        if t == "error":
            return [{"type": "error", "message": str(m.get("error"))[:300]}]
        return []


def adapter(provider: str) -> Gemini | OpenAI:
    return OpenAI() if provider == "openai" else Gemini()
