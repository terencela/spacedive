"""Live microphone transcripts via Apple SFSpeechRecognizer.

Uses shouldReportPartialResults=true.
Partial strings update as the user speaks; callers feed them into PartialController
so mid-sentence actions can fire. whisper-server only does finished WAV chunks —
it cannot stream the on-screen line.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from AVFoundation import (  # type: ignore
    AVAudioEngine,
    AVAuthorizationStatusAuthorized,
    AVCaptureDevice,
    AVMediaTypeAudio,
)
from Speech import (  # type: ignore
    SFSpeechAudioBufferRecognitionRequest,
    SFSpeechRecognizer,
    SFSpeechRecognizerAuthorizationStatusAuthorized,
    SFSpeechRecognitionTaskHintDictation,
)


def supported_locales() -> list[str]:
    """Locales Apple speech recognition knows on this Mac ("de-CH", "fr-FR", "ja-JP" …; 63 on macOS 26)."""
    try:
        return sorted(str(loc.localeIdentifier()) for loc in SFSpeechRecognizer.supportedLocales())
    except Exception:  # noqa: BLE001
        return []


def listen_locale(supported: list[str] | None = None) -> str | None:
    """The recognizer locale for SPACEDIVE_LANG / SPACEDIVE_LISTEN_LOCALE / the first macOS language, matched to
    what Apple supports ("fr" on a Swiss Mac → fr-CH). None: the system default."""
    from spacedive import lang

    want = lang.listen_tag()
    if not want:
        return None
    loc = lang.pick_locale(want, supported_locales() if supported is None else supported, lang.mac_region())
    if loc is None:
        print(f"  ! speech: Apple does not recognize {want}; listening in the system language")
    return loc


def make_recognizer():  # noqa: ANN201
    """SFSpeechRecognizer in the listening locale (one locale per session). Only call inside Spacedive.app:
    plain Python without a speech usage text is killed by macOS when it makes a recognizer."""
    loc = listen_locale()
    if loc:
        from Foundation import NSLocale  # type: ignore

        r = SFSpeechRecognizer.alloc().initWithLocale_(NSLocale.localeWithLocaleIdentifier_(loc))
        if r is not None:
            return r
    return SFSpeechRecognizer.alloc().init()


def keep_on_device(recognizer, request) -> None:  # noqa: ANN001
    """Local mode: the audio must not go to Apple's servers. Ask for on-device recognition, or refuse to listen."""
    from spacedive import local

    if not local.enabled():
        return
    supported = getattr(recognizer, "supportsOnDeviceRecognition", None)
    if supported is None or not supported():
        raise RuntimeError("Local mode: on-device speech recognition is not available for this language on this Mac, "
                           "so I am not listening (audio would go to Apple). Add the language's dictation in System "
                           "Settings > Keyboard > Dictation, or turn local mode off.")
    request.setRequiresOnDeviceRecognition_(True)


def level_from_samples(samples) -> float:  # noqa: ANN001
    """RMS of float samples → 0…1 on a speech-friendly scale (-50 dBFS silent … -10 dBFS loud)."""
    import numpy as np

    a = np.asarray(samples, dtype=np.float32)
    if a.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(a))))
    if rms <= 1e-6:
        return 0.0
    db = 20.0 * np.log10(rms)
    return float(min(1.0, max(0.0, (db + 50.0) / 40.0)))


def buffer_level(buffer) -> float:  # noqa: ANN001
    """Level of an AVAudioPCMBuffer (first channel, float32)."""
    import numpy as np

    n = int(buffer.frameLength())
    data = buffer.floatChannelData()
    if not n or data is None:
        return 0.0
    return level_from_samples(np.frombuffer(data[0].as_buffer(n), dtype=np.float32))


class AppleLiveSpeech:
    """Hands-free mic: partial transcripts while speaking, then a silence final.

    Silence after the last partial update ends the utterance (1.5 s).
    """

    SILENCE_S = 1.5
    SESSION_MAX_S = 45.0

    def __init__(
        self,
        on_partial: Callable[[str], None],
        on_final: Callable[[str], None],
        on_error: Callable[[str], None] | None = None,
        *,
        hold_mode: bool = False,
        contextual_strings: list[str] | None = None,
        locale: str | None = None,
        prefer_on_device: bool = False,
        on_level: Callable[[float], None] | None = None,
    ) -> None:
        # Game mode (spacedive/fast): bias the recogniser to short command words, pick a language,
        # and use on-device recognition when the Mac has it (faster partials, no server limit).
        self.contextual_strings = list(contextual_strings or [])
        self.locale = locale
        self.prefer_on_device = prefer_on_device
        self.on_partial = on_partial
        self.on_level = on_level  # microphone level 0…1 for the listening bubble's orb
        self.on_final = on_final
        self.on_error = on_error or (lambda _m: None)
        # Hold F8: do not auto-finish on silence; release finishes the utterance.
        self.hold_mode = hold_mode
        self._engine: AVAudioEngine | None = None
        self._request: SFSpeechAudioBufferRecognitionRequest | None = None
        self._task = None
        self._recognizer: SFSpeechRecognizer | None = None
        self._lock = threading.Lock()
        self._transcript = ""
        self._updated_at = 0.0
        self._listening = False
        self._finish_timer: threading.Timer | None = None
        self._session_timer: threading.Timer | None = None
        self._tap_installed = False
        self._gen = 0
        self._delivered = False

    def permissions_ok(self) -> bool:
        mic = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
        speech = SFSpeechRecognizer.authorizationStatus()
        return mic == AVAuthorizationStatusAuthorized and speech == SFSpeechRecognizerAuthorizationStatusAuthorized

    def request_permissions(self) -> tuple[bool, str]:
        """Read status only. Never prompt. Never open System Settings.

        He already approved Microphone + Speech for the app. Calling
        requestAccess/requestAuthorization again can re-trigger TCC dialogs.
        """
        mic = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
        if mic != AVAuthorizationStatusAuthorized:
            return False, "Microphone not authorized for this process (no prompt)."

        speech = SFSpeechRecognizer.authorizationStatus()
        if speech != SFSpeechRecognizerAuthorizationStatusAuthorized:
            return False, "Speech Recognition not authorized for this process (no prompt)."
        return True, ""

    def start(self) -> None:
        with self._lock:
            self.stop_unlocked()
            self._gen += 1
            gen = self._gen
            self._transcript = ""
            self._updated_at = time.monotonic()
            self._listening = True
            self._delivered = False

            ok, msg = self.request_permissions()
            if not ok:
                self._listening = False
                raise PermissionError(msg)

            if self.locale:
                from Foundation import NSLocale  # type: ignore

                recognizer = SFSpeechRecognizer.alloc().initWithLocale_(NSLocale.localeWithLocaleIdentifier_(self.locale)) or make_recognizer()
            else:
                recognizer = make_recognizer()  # SPACEDIVE_LANG / macOS language → Apple locale
            if recognizer is None or not recognizer.isAvailable():
                self._listening = False
                raise RuntimeError("Apple speech recognition is unavailable.")
            self._recognizer = recognizer

            request = SFSpeechAudioBufferRecognitionRequest.alloc().init()
            request.setShouldReportPartialResults_(True)
            request.setTaskHint_(SFSpeechRecognitionTaskHintDictation)
            if self.contextual_strings:
                request.setContextualStrings_(self.contextual_strings)
            if self.prefer_on_device:
                supports = getattr(recognizer, "supportsOnDeviceRecognition", None)
                if supports is not None and supports():
                    request.setRequiresOnDeviceRecognition_(True)
            try:
                keep_on_device(recognizer, request)
            except RuntimeError:
                self._listening = False
                raise
            self._request = request

            engine = AVAudioEngine.alloc().init()
            self._engine = engine
            node = engine.inputNode()
            fmt = node.outputFormatForBus_(0)
            if fmt is None or fmt.channelCount() < 1 or not fmt.sampleRate():
                self._listening = False
                raise RuntimeError("No usable microphone format.")

            def _tap(buffer, _when) -> None:  # noqa: ANN001
                req = self._request
                if req is not None and self._listening and self._gen == gen:
                    req.appendAudioPCMBuffer_(buffer)
                    if self.on_level is not None:
                        try:
                            from spacedive.pointer.level import buffer_rms, rms_to_level

                            self.on_level(rms_to_level(buffer_rms(buffer)))
                        except Exception:  # noqa: BLE001  (feedback only)
                            pass

            node.installTapOnBus_bufferSize_format_block_(0, 1024, fmt, _tap)
            self._tap_installed = True

            def _handler(result, error) -> None:  # noqa: ANN001
                if self._gen != gen:
                    return
                if error is not None:
                    # Empty-session / no-speech codes are normal between phrases.
                    domain = str(error.domain()) if hasattr(error, "domain") else ""
                    code = int(error.code()) if hasattr(error, "code") else -1
                    desc = str(error.localizedDescription()) if hasattr(error, "localizedDescription") else str(error)
                    # finish_hold / stop cancels the task after a good final — not a user error.
                    if self._delivered or "canceled" in desc.lower() or "cancelled" in desc.lower():
                        return
                    if domain == "kAFAssistantErrorDomain" and code in (1110, 1101, 216):
                        with self._lock:
                            if self._gen == gen and self._listening and not self._transcript:
                                self.stop_unlocked()
                        return
                    with self._lock:
                        if self._gen == gen:
                            self.stop_unlocked()
                    try:
                        self.on_error(desc)
                    except Exception:
                        pass
                    return
                if result is None:
                    return
                text = str(result.bestTranscription().formattedString() or "").strip()
                is_final = bool(result.isFinal())
                if not text:
                    return
                if is_final:
                    with self._lock:
                        if self._gen != gen or not self._listening:
                            return
                        self._transcript = text
                        self._updated_at = time.monotonic()
                        # Hold F8: keep the session open until finish_hold (key release).
                        # SFSpeech may mark isFinal when the speaker pauses mid-hold.
                        if self.hold_mode:
                            pass
                        else:
                            self._finish_unlocked(text)
                    if self.hold_mode:
                        try:
                            self.on_partial(text)
                        except Exception:
                            pass
                    return
                with self._lock:
                    if self._gen != gen or not self._listening:
                        return
                    if text == self._transcript:
                        return
                    self._transcript = text
                    self._updated_at = time.monotonic()
                    if not self.hold_mode:
                        self._arm_silence(gen)
                try:
                    self.on_partial(text)
                except Exception:
                    pass

            self._task = recognizer.recognitionTaskWithRequest_resultHandler_(request, _handler)

            err = None
            # startAndReturnError_ expects an error pointer; PyObjC accepts None.
            started = engine.startAndReturnError_(None)
            if not started:
                self.stop_unlocked()
                raise RuntimeError("Could not start the microphone engine.")

            self._arm_session(gen)

    def _arm_session(self, gen: int) -> None:
        if self._session_timer:
            self._session_timer.cancel()

        def _expire() -> None:
            with self._lock:
                if self._gen != gen or not self._listening:
                    return
                self._finish_unlocked(self._transcript)

        self._session_timer = threading.Timer(self.SESSION_MAX_S, _expire)
        self._session_timer.daemon = True
        self._session_timer.start()

    def _arm_silence(self, gen: int) -> None:
        if self._finish_timer:
            self._finish_timer.cancel()

        def _silence() -> None:
            with self._lock:
                if self._gen != gen or not self._listening:
                    return
                if time.monotonic() - self._updated_at < self.SILENCE_S - 0.05:
                    return
                self._finish_unlocked(self._transcript)

        self._finish_timer = threading.Timer(self.SILENCE_S, _silence)
        self._finish_timer.daemon = True
        self._finish_timer.start()

    def _finish_unlocked(self, text: str) -> None:
        if self._delivered:
            self.stop_unlocked()
            return
        clean = " ".join((text or "").split())
        self._delivered = True
        self.stop_unlocked()
        if clean:
            try:
                self.on_final(clean)
            except Exception:
                pass

    def finish_hold(self) -> None:
        """End a hold-to-talk session with whatever transcript we have."""
        with self._lock:
            if not self._listening:
                return
            self._finish_unlocked(self._transcript)

    def stop(self) -> None:
        with self._lock:
            self.stop_unlocked()

    def stop_unlocked(self) -> None:
        if self._listening and self.on_level is not None:
            try:
                self.on_level(0.0)  # the waveform settles when the mic stops
            except Exception:  # noqa: BLE001
                pass
        self._listening = False
        if self._finish_timer:
            self._finish_timer.cancel()
            self._finish_timer = None
        if self._session_timer:
            self._session_timer.cancel()
            self._session_timer = None
        req = self._request
        self._request = None
        if req is not None:
            try:
                req.endAudio()
            except Exception:
                pass
        if self._task is not None:
            try:
                self._task.cancel()
            except Exception:
                pass
            self._task = None
        engine = self._engine
        self._engine = None
        if engine is not None:
            try:
                if self._tap_installed:
                    engine.inputNode().removeTapOnBus_(0)
                    self._tap_installed = False
            except Exception:
                pass
            try:
                engine.stop()
            except Exception:
                pass
        self._recognizer = None
