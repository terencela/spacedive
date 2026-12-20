"""Live microphone transcripts via Apple SFSpeechRecognizer.

Uses shouldReportPartialResults=true.
Partial strings update as the user speaks; callers feed them into PartialController
so mid-sentence actions can fire. whisper-server only does finished WAV chunks —
it cannot stream the on-screen line.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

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


def type_key_label() -> str:
    """The pill's typing shortcut as the menu shows it ("⇧⌘Space", SPACEDIVE_TYPE_KEY); "" when it is off."""
    import os

    spec = (os.environ.get("SPACEDIVE_TYPE_KEY") or "cmd+shift+space").strip().lower().replace(" ", "")
    if spec in ("", "off", "0", "no"):
        return ""
    parts = spec.split("+")
    mods = set(parts[:-1])
    sym = "".join(sym for names, sym in ((("ctrl", "control", "⌃"), "⌃"), (("option", "opt", "alt", "⌥"), "⌥"),
                                          (("shift", "⇧"), "⇧"), (("cmd", "command", "⌘"), "⌘")) if mods & set(names))
    key = parts[-1]
    return sym + {"space": "Space", "return": "Return"}.get(key, key.upper())


def no_voice_line() -> str:
    """No speech model and no Speech Recognition: what to switch on, in plain words (the pill shows ~80 characters,
    the log the whole line)."""
    typed = type_key_label()
    head = "Turn on Spacedive in Privacy & Security > Speech Recognition"
    return (head + (f", or type: {typed}." if typed else ".")
            + " Voice needs Speech Recognition or a speech key (Settings).")


# Said once per run when the speech model refuses the key (401/402/403): every later hold quietly uses Apple's text.
_REFUSAL_TOLD: set[str] = set()


def refusal_line(status: int, used_apple: bool) -> str:
    what = "is out of credit" if status == 402 else "refused the key"
    return (f"The speech model {what}, so Apple's text was used." if used_apple
            else f"The speech model {what}. Check the key in Settings.")


def _key_held() -> bool | None:
    """Is the talk key still physically down? None when it can't be told (a click on the pill's mic, no tap)."""
    try:
        from spacedive.voice import hotkey

        return hotkey.key_held()
    except Exception:  # noqa: BLE001
        return None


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


def buffer_samples(buffer, picker=None):  # noqa: ANN001, ANN201
    """The voice channel of an AVAudioPCMBuffer as a float32 numpy copy (the clip recorder keeps it).

    `picker` (spacedive.pointer.level.LoudestChannel, one per hold) follows the loudest input, so a mic on input 2 of an
    audio interface is heard; without one, a fresh picker is used (channel 0 unless another is clearly louder)."""
    from spacedive.pointer.level import LoudestChannel, buffer_channels

    return (picker or LoudestChannel()).pick(buffer_channels(buffer)).copy()


def buffer_level(buffer) -> float:  # noqa: ANN001
    """Level of an AVAudioPCMBuffer (its loudest channel, float32)."""
    from spacedive.pointer.level import buffer_channels

    chans = buffer_channels(buffer)
    return max((level_from_samples(c) for c in chans), default=0.0) if chans.size else 0.0


def restarted(prev: str, text: str) -> bool:
    """Apple sometimes starts its transcript over after a pause without sending a final: the new partial is much
    shorter and begins with other words. Then the words before must be kept, not replaced."""
    a, b = prev.lower().split(), text.lower().split()
    return len(a) >= 3 and 0 < len(b) <= len(a) // 2 and a[0] != b[0]


# Apple errors worth another try mid-hold (a busy or briefly lost recognizer); after RETRY_DELAYS run out, stop.
TRANSIENT_CODES = (203, 1107)
RETRY_DELAYS = (0.15, 0.4, 0.9)


def transient(domain: str, code: int) -> bool:
    return domain == "SFSpeechErrorDomain" or (domain == "kAFAssistantErrorDomain" and code in TRANSIENT_CODES)


def mic_signal(clip: Any, held: float, source: str) -> str:
    """Note whether this hold had any signal (spacedive/voice/mic_health.py). A hold of only zeros with no words is
    "mute": the pill then says the microphone sends nothing, not just "No speech heard"."""
    zeros = getattr(clip, "digital_silence", None)
    if not callable(zeros):
        return source
    try:
        from spacedive.voice import mic_health

        dead = bool(zeros())
        mic_health.note(dead, held)
        return "mute" if dead and source == "silence" else source
    except Exception:  # noqa: BLE001  (a hint only)
        return source


class AppleLiveSpeech:
    """Hands-free mic: partial transcripts while speaking, then a silence final.

    Silence after the last partial update ends the utterance (1.5 s).
    """

    SILENCE_S = 1.5
    SESSION_MAX_S = 45.0
    CLIP_MAX_S = 110.0  # clip mode: Apple restarts its task at each final, the clip holds up to 2 minutes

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
        clip=None,  # noqa: ANN001  spacedive.voice.clip.ClipRecorder: the whole hold, turned into text at key up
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
        # Hold-to-talk: Apple ends a recognition task when you pause. Text heard before the pause is kept here and
        # a fresh task continues on the same microphone, so a pause never cuts the sentence.
        self._committed = ""
        self._seg = 0
        self._ending = False  # the key is up: waiting (briefly) for Apple's last words
        # Whole-clip mode (spacedive/voice/clip.py): the words that start a task come from a model that hears the whole
        # hold; Apple's text is only the live line and the fallback. Apple Speech is optional then: without its
        # permission only the microphone runs (no Speech prompt).
        self.clip = clip
        self._apple = True
        self._apple_final: str | None = None
        self._apple_done = threading.Event()
        self.last_source = ""  # where the last hold's words came from: clip | apple | silence | none
        self.last_wait_s = 0.0
        # The microphone stopped before the key went up (Apple failed, or the 45 s limit): (text, source) handed
        # over at key up, so the spinner key up shows always ends.
        self._parked: tuple[str, str] | None = None
        self.key_held: Callable[[], bool | None] = _key_held
        self._fails = 0  # transient Apple errors in a row this hold (retried with a short wait, then given up)
        self._seg_text = ""  # the current recognition task's own words (to notice when Apple starts over)
        self._hold_t0 = time.monotonic()  # when this listen started (Apple-only holds renew their task up to CLIP_MAX_S)
        self._observer = None  # audio device change notification while listening
        self._picker = None  # spacedive.pointer.level.LoudestChannel for this hold
        self._fold: tuple[str, str] | None = None  # (committed before, words kept) when Apple started over
        self.latched = False  # a tap started this listen: no key is held, and that is fine (spacedive/voice/stream.py)

    def permissions_ok(self) -> bool:
        mic = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
        speech = SFSpeechRecognizer.authorizationStatus()
        return mic == AVAuthorizationStatusAuthorized and speech == SFSpeechRecognizerAuthorizationStatusAuthorized

    def request_permissions(self) -> tuple[bool, str]:
        """Read status only. Never prompt for Speech. Never open System Settings.

        Microphone not asked yet: macOS's own dialog the first time (the only prompt on the talk path).
        Speech Recognition is needed only without a clip model; with one, Apple's live text is used when it is
        already allowed and skipped otherwise (`self._apple`).
        """
        mic = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
        if mic == 0:  # AVAuthorizationStatusNotDetermined: ask once, the system dialog (with or without a clip model)
            done = threading.Event()
            AVCaptureDevice.requestAccessForMediaType_completionHandler_(AVMediaTypeAudio, lambda _ok: done.set())
            done.wait(60.0)
            mic = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
            if mic == AVAuthorizationStatusAuthorized:  # the key is likely up by now: this press only gave access
                return False, "Microphone is on. Hold the talk key again and speak."
        if mic != AVAuthorizationStatusAuthorized:
            return False, "Microphone is off for Spacedive: System Settings > Privacy & Security > Microphone."

        speech = SFSpeechRecognizer.authorizationStatus()
        if speech == 0 and self.clip is None:  # not asked yet and no model hears the clip: macOS asks once
            done = threading.Event()
            SFSpeechRecognizer.requestAuthorization_(lambda _status: done.set())
            done.wait(60.0)
            speech = SFSpeechRecognizer.authorizationStatus()
            if speech == SFSpeechRecognizerAuthorizationStatusAuthorized:  # the key is likely up by now
                return False, "Speech Recognition is on. Hold the talk key again and speak."
        self._apple = speech == SFSpeechRecognizerAuthorizationStatusAuthorized
        if not self._apple and self.clip is None:
            return False, no_voice_line()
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
            self._committed = ""
            self._ending = False
            self._apple_final = None
            self._apple_done = threading.Event()
            self._parked = None
            self._fails = 0
            self._seg_text = ""
            self._hold_t0 = time.monotonic()

            ok, msg = self.request_permissions()
            if not ok:
                self._listening = False
                raise PermissionError(msg)

            if not self._apple:
                self._recognizer = None  # microphone only: the clip model hears it at key up
            elif self.locale:
                from Foundation import NSLocale  # type: ignore

                recognizer = SFSpeechRecognizer.alloc().initWithLocale_(NSLocale.localeWithLocaleIdentifier_(self.locale)) or make_recognizer()
            else:
                recognizer = make_recognizer()  # SPACEDIVE_LANG / macOS language → Apple locale
            if self._apple and (recognizer is None or not recognizer.isAvailable()):
                if self.clip is None:
                    self._listening = False
                    raise RuntimeError("Apple speech recognition is unavailable.")
                self._apple = False  # offline or no on-device model: the clip still records
            if self._apple:
                self._recognizer = recognizer
                try:
                    self._begin_segment(gen)
                except RuntimeError:
                    if self.clip is None:
                        raise
                    self._listening = True  # local mode refused Apple's server: the clip (local model) still hears it
                    self._apple = False

            engine = AVAudioEngine.alloc().init()
            self._engine = engine
            from spacedive.pointer.level import LoudestChannel

            self._picker = LoudestChannel()  # sticky per hold: the input that carries the voice
            self._install_tap(engine, gen)

            # startAndReturnError_ expects an error pointer; PyObjC accepts None.
            started = engine.startAndReturnError_(None)
            if not started:
                self.stop_unlocked()
                raise RuntimeError("Could not start the microphone engine.")
            self._watch_device(engine, gen)

            self._arm_session(gen)

    def _install_tap(self, engine, gen: int) -> None:  # noqa: ANN001
        """The microphone tap at the input's current format (read again after a device change)."""
        node = engine.inputNode()
        fmt = node.outputFormatForBus_(0)
        if fmt is None or fmt.channelCount() < 1 or not fmt.sampleRate():
            self._listening = False
            raise RuntimeError("No usable microphone format.")
        rate = int(fmt.sampleRate())
        picker = self._picker

        def _tap(buffer, _when) -> None:  # noqa: ANN001
            req = self._request
            if self._listening and self._gen == gen and not self._ending:
                if req is not None:
                    req.appendAudioPCMBuffer_(buffer)
                if self.clip is None and self.on_level is None:
                    return
                try:
                    samples = buffer_samples(buffer, picker)  # the loudest input, for the clip and the meter alike
                except Exception:  # noqa: BLE001
                    return
                if self.clip is not None:
                    try:
                        self.clip.feed(samples, rate)
                    except Exception:  # noqa: BLE001  (Apple's text still arrives)
                        pass
                if self.on_level is not None:
                    try:
                        from spacedive.pointer.level import pcm_rms, rms_to_level

                        self.on_level(rms_to_level(pcm_rms(samples)))
                    except Exception:  # noqa: BLE001  (feedback only)
                        pass

        node.installTapOnBus_bufferSize_format_block_(0, 1024, fmt, _tap)
        self._tap_installed = True

    def _watch_device(self, engine, gen: int) -> None:  # noqa: ANN001
        """AirPods connecting or a USB mic unplugged mid-listen stops the engine: hear about it and recover."""
        try:
            from AVFoundation import AVAudioEngineConfigurationChangeNotification  # type: ignore
            from Foundation import NSNotificationCenter  # type: ignore
        except Exception:  # noqa: BLE001
            return

        def changed(_note) -> None:  # noqa: ANN001
            has_mic = AVCaptureDevice.defaultDeviceWithMediaType_(AVMediaTypeAudio) is not None
            self._on_config_change(gen, has_mic, lambda: self._restart_engine(gen))

        try:
            self._observer = NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
                AVAudioEngineConfigurationChangeNotification, engine, None, changed)
        except Exception:  # noqa: BLE001  (no recovery then; the hold still ends at key up)
            self._observer = None

    def _restart_engine(self, gen: int) -> None:
        """Called with the lock held: the tap again at the new device's format, and the engine back on."""
        engine = self._engine
        if engine is None:
            raise RuntimeError("no engine")
        if self._tap_installed:
            try:
                engine.inputNode().removeTapOnBus_(0)
            except Exception:  # noqa: BLE001
                pass
            self._tap_installed = False
        self._install_tap(engine, gen)  # the clip resamples a new rate to the first one
        if not engine.startAndReturnError_(None):
            raise RuntimeError("Could not restart the microphone engine.")

    def _on_config_change(self, gen: int, has_mic: bool, restart: Callable[[], None]) -> None:
        """The audio device changed mid-listen. No microphone left: stop and say so, keeping what was heard (key up
        hands it over). Otherwise restart the microphone and carry on in a fresh recognition task."""
        told = ""
        with self._lock:
            if self._gen != gen or not self._listening or self._delivered or self._ending:
                return
            if has_mic:
                try:
                    restart()
                except Exception:  # noqa: BLE001
                    has_mic = False
                else:
                    if self._apple and self._recognizer is not None:
                        self._committed = self._transcript
                        try:
                            self._begin_segment(gen)
                        except Exception:  # noqa: BLE001
                            pass
                    print("  · microphone changed: listening on", flush=True)
                    return
            if self.hold_mode and self.clip is not None:
                # The clip has the hold so far: key up still sends it to the model. Only the dead engine goes.
                self._drop_apple_unlocked()
                engine = self._engine
                if engine is not None:
                    try:
                        engine.stop()
                    except Exception:  # noqa: BLE001
                        pass
            elif self.hold_mode:
                self._park_unlocked(self._transcript, "apple" if self._transcript else "none")
            else:
                self._finish_unlocked(self._transcript)
            told = "Microphone disconnected."
        if told:
            self._tell(told)

    def _begin_segment(self, gen: int) -> None:
        """A recognition request + task for this listen. Called with the lock held: at start, and again after Apple
        ends a task on a pause mid-hold (the microphone tap feeds whichever request is current)."""
        recognizer = self._recognizer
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
        old = self._request
        self._request = request
        if old is not None:
            try:
                old.endAudio()
            except Exception:  # noqa: BLE001
                pass
        self._seg += 1
        seg = self._seg
        self._seg_text = ""
        self._fold = None
        self._task = recognizer.recognitionTaskWithRequest_resultHandler_(request, self._handler_for(gen, seg))

    def _handler_for(self, gen: int, seg: int):  # noqa: ANN201
        def _handler(result, error) -> None:  # noqa: ANN001
            if self._gen != gen or self._seg != seg:
                return
            if error is not None:
                # Empty-session / no-speech codes are normal between phrases.
                domain = str(error.domain()) if hasattr(error, "domain") else ""
                code = int(error.code()) if hasattr(error, "code") else -1
                desc = str(error.localizedDescription()) if hasattr(error, "localizedDescription") else str(error)
                # finish_hold / stop cancels the task after a good final — not a user error.
                if self._delivered or "canceled" in desc.lower() or "cancelled" in desc.lower():
                    return
                if self._ending:  # key up and Apple had nothing more: go with what was heard
                    with self._lock:
                        if self._gen == gen and self._listening:
                            self._apple_end_unlocked(self._transcript)
                    return
                quiet = domain == "kAFAssistantErrorDomain" and code in (1110, 1101, 216)  # no speech / offline
                with self._lock:
                    if self._gen != gen or not self._listening:
                        return
                    if self.hold_mode and self.clip is not None:
                        # Only Apple's live line stops: the microphone and the clip go on, key up gives the clip's words.
                        print(f"  · Apple live text stopped ({domain} {code}); the clip still records", flush=True)
                        self._drop_apple_unlocked()
                        return
                    if self.hold_mode:
                        if quiet:  # a pause or a dropped task while the key is held: keep what was said, listen on
                            self._committed = self._transcript
                            try:
                                self._begin_segment(gen)
                                return
                            except Exception:  # noqa: BLE001
                                self._park_unlocked(self._transcript, "apple" if self._transcript else "silence")
                                return
                        if transient(domain, code) and self._fails < len(RETRY_DELAYS):
                            # A busy or briefly lost recognizer: keep what was said, try a fresh task after a moment.
                            self._fails += 1
                            print(f"  · Apple speech hiccup ({domain} {code}), try {self._fails}", flush=True)
                            self._renew_later_unlocked(gen, RETRY_DELAYS[self._fails - 1])
                            return
                        if transient(domain, code):
                            desc = "Speech recognition stopped after repeated errors."
                        # The words heard so far stay the command at key up; with none, key up says so.
                        self._park_unlocked(self._transcript, "apple" if self._transcript else "none")
                    elif quiet and not self._transcript:
                        self.stop_unlocked()
                        return
                    else:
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
                if is_final and self._ending:
                    with self._lock:
                        if self._gen == gen and self._listening:
                            self._apple_end_unlocked(self._transcript)
                elif is_final and self.hold_mode:
                    # Apple ended its task with nothing new while the key is still held: a fresh task listens on,
                    # the words so far are kept.
                    with self._lock:
                        if self._gen == gen and self._seg == seg and self._listening and not self._ending:
                            self._renew_later_unlocked(gen, 0.15)
                return
            if is_final:
                with self._lock:
                    if self._gen != gen or not self._listening:
                        return
                    self._fails = 0
                    full = self._join_unlocked(text)
                    self._transcript = full
                    self._updated_at = time.monotonic()
                    if self._ending:
                        self._apple_end_unlocked(full)  # Apple's last words are in
                        return
                    if not self.hold_mode:
                        self._finish_unlocked(full)
                        return
                    # A pause while the key is still held: keep what was said, listen on in a fresh task.
                    self._committed = full
                    try:
                        self._begin_segment(gen)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    self.on_partial(full)
                except Exception:
                    pass
                return
            with self._lock:
                if self._gen != gen or not self._listening:
                    return
                self._fails = 0
                full = self._join_unlocked(text)
                if full == self._transcript:
                    return
                self._transcript = full
                self._updated_at = time.monotonic()
                if not self.hold_mode:
                    self._arm_silence(gen)
            try:
                self.on_partial(full)
            except Exception:
                pass

        return _handler

    def cut(self):  # noqa: ANN201
        """Continuous listening (spacedive/voice/stream.py): the words so far were one prompt. The live text starts over on
        the same microphone; with a clip model, the audio since the last cut is returned for that prompt. Returns
        (live text, (samples, rate) or None), or None when the listen is already ending (its final has the words)."""
        with self._lock:
            if not self._listening or self._ending or self._delivered:
                return None
            text = self._transcript
            audio = None
            if self.clip is not None:
                try:
                    audio = self.clip.cut()
                except Exception:  # noqa: BLE001  (Apple's words are the prompt then)
                    audio = None
            self._committed = self._transcript = ""
            self._seg_text, self._fold = "", None
            if self._apple and self._request is not None:
                try:
                    self._begin_segment(self._gen)  # the old task's late words go to a stale handler
                except Exception:  # noqa: BLE001
                    pass
        return text, audio

    def _join_unlocked(self, text: str) -> str:
        """This task's words after the ones kept from earlier tasks. When Apple starts its transcript over mid-task
        ("open the calendar for next week" → "and mail"), the earlier words are kept too; if it then comes back
        with all of them after all, they are not doubled."""
        prev = self._seg_text
        if self._fold is not None and text.lower().startswith(self._fold[1].lower()):
            self._committed = self._fold[0]  # the full text is back: undo the keep
            self._fold = None
        elif restarted(prev, text):
            self._fold = (self._committed, prev)
            self._committed = (self._committed + " " + prev).strip()
        self._seg_text = text
        return (self._committed + " " + text).strip()

    def _renew_later_unlocked(self, gen: int, delay: float) -> None:
        """Keep what was heard and start a fresh recognition task after `delay` (the hold goes on). Lock held."""
        self._committed = self._transcript
        self._seg_text, self._fold = "", None
        req = self._request
        self._request = None  # the ended task gets no more audio; key up meanwhile goes with what was heard
        if req is not None:
            try:
                req.endAudio()
            except Exception:  # noqa: BLE001
                pass

        def renew() -> None:
            failed = ""
            with self._lock:
                if self._gen != gen or not self._listening or self._ending or self._delivered:
                    return
                try:
                    self._begin_segment(gen)
                except Exception as e:  # noqa: BLE001
                    self._park_unlocked(self._transcript, "apple" if self._transcript else "none")
                    failed = str(e) or "Speech recognition stopped."
            if failed:
                self._tell(failed)

        t = threading.Timer(delay, renew)
        t.daemon = True
        t.start()

    def _arm_session(self, gen: int) -> None:
        if self._session_timer:
            self._session_timer.cancel()

        def _expire() -> None:
            if self._gen != gen or not self._listening:
                return
            if self.hold_mode and not self.latched and self.key_held() is False:
                # The key went up and its release never reached us: what was heard since is not a command.
                with self._lock:
                    if self._gen != gen or not self._listening:
                        return
                    self._delivered = True
                    self.last_source = "none"
                    self.stop_unlocked()
                if self.clip is not None:
                    self.clip.close()
                self._tell("Stopped listening: the talk key was no longer held.")
                return
            if self.clip is not None:  # a very long hold: the clip model hears all of it, as on key up
                self.finish_hold()
                return
            if self.hold_mode and self._renew_session(gen):
                return
            with self._lock:
                if self._gen != gen or not self._listening:
                    return
                if not self.hold_mode:
                    self._finish_unlocked(self._transcript)
                    return
                # Apple-only hold at the hard limit: the microphone stops; what was heard is the command at key up.
                self._park_unlocked(self._transcript, "apple" if self._transcript else "silence")
            self._tell(f"Stopped listening after {int(round(time.monotonic() - self._hold_t0))} s.")

        if self.clip is not None:
            limit = self.CLIP_MAX_S
        elif self.hold_mode:  # Apple-only hold: a fresh task every SESSION_MAX_S, up to CLIP_MAX_S in all
            limit = max(0.01, min(self.SESSION_MAX_S, self.CLIP_MAX_S - (time.monotonic() - self._hold_t0)))
        else:
            limit = self.SESSION_MAX_S
        self._session_timer = threading.Timer(limit, _expire)
        self._session_timer.daemon = True
        self._session_timer.start()

    RENEW_QUIET_S = 1.0  # an Apple-only hold renews its task only after this long without new words

    def _renew_session(self, gen: int) -> bool:
        """Apple-only hold at Apple's per-task limit: wait for a quiet moment, keep the words, start a fresh task and
        a fresh limit. False at the hard limit (CLIP_MAX_S) or when the task cannot start: the caller stops then."""
        if self.clip is not None or not self._apple:
            return False
        while time.monotonic() - self._updated_at < self.RENEW_QUIET_S:
            if time.monotonic() - self._hold_t0 >= self.CLIP_MAX_S:
                return False
            if self._gen != gen or not self._listening or self._ending:
                return True  # the hold ended meanwhile: nothing to do
            time.sleep(0.25)
        if time.monotonic() - self._hold_t0 >= self.CLIP_MAX_S:
            return False
        with self._lock:
            if self._gen != gen or not self._listening or self._ending or self._delivered:
                return True
            self._committed = self._transcript
            try:
                self._begin_segment(gen)
            except Exception:  # noqa: BLE001
                self._park_unlocked(self._transcript, "apple" if self._transcript else "silence")
                failed = True
            else:
                self._arm_session(gen)
                return True
        if failed:
            self._tell("Speech recognition stopped. Let go of the key to use what was heard.")
        return True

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

    def _tell(self, message: str) -> None:
        try:
            self.on_error(message)
        except Exception:  # noqa: BLE001
            pass

    def _drop_apple_unlocked(self) -> None:
        """Apple's recognizer goes; the microphone keeps feeding the clip."""
        self._apple = False
        self._seg += 1  # its handler is stale from now on
        req, task = self._request, self._task
        self._request, self._task = None, None
        for stop in ((lambda: req.endAudio()) if req is not None else None,
                     (lambda: task.cancel()) if task is not None else None):
            if stop is not None:
                try:
                    stop()
                except Exception:  # noqa: BLE001
                    pass

    def _park_unlocked(self, text: str, source: str) -> None:
        """The microphone stops before the key goes up; key up hands over `text` (finish_hold)."""
        self.stop_unlocked()
        self._parked = (text, source)

    def _apple_end_unlocked(self, text: str) -> None:
        """Apple's last words after the key went up. Without a clip model they are the command; with one they wait
        for the clip's text and are used only when it does not come."""
        if self.clip is None:
            self._finish_unlocked(text)
            return
        self._apple_final = text
        self._apple_done.set()

    def _finish_unlocked(self, text: str, source: str | None = None, *, inline: bool = False) -> str | None:
        """Hands the words over once. The caller's on_final can run a whole task, so it never runs under the lock or
        on Apple's (main) thread: on its own thread, or, with `inline`, returned for the caller to deliver after it
        let go of the lock. Hold mode delivers "" too, so the caller can say nothing was heard and end the spinner."""
        if self._delivered:
            self.stop_unlocked()
            return None
        clean = " ".join((text or "").split())
        self._delivered = True
        if source:
            self.last_source = source
        elif self.hold_mode and self.clip is None:
            self.last_source = "apple" if clean else "silence"
        self.stop_unlocked()
        if not (clean or self.hold_mode):
            return None
        if inline:
            return clean
        threading.Thread(target=self._deliver, args=(clean,), daemon=True, name="spacedive-final").start()
        return None

    def _deliver(self, text: str) -> None:
        try:
            self.on_final(text)
        except Exception:  # noqa: BLE001
            pass

    FINAL_WAIT_S = 0.7  # after the key goes up, at most this long for Apple's last words (usually ~0.2 s)
    CLIP_WAIT_S = 2.5  # after the key goes up, at most this long for the clip model (median 0.8-0.9 s, p90 ~1.1 s)

    def finish_hold(self) -> None:
        """End a hold-to-talk session. The last partial lags the voice by a few words ("Go to my Link" for "…LinkedIn
        dot com"), so close the audio and take Apple's final transcript; after FINAL_WAIT_S, go with what was heard."""
        with self._lock:
            if self._parked is not None and not self._delivered:  # the microphone already stopped during the hold
                text, source = self._parked
                self._parked = None
                self._finish_unlocked(text, source)
                return
            if not self._listening or self._ending:
                return
            self._ending = True
            req = self._request
            gen = self._gen
            if self.clip is not None:
                if req is not None:
                    try:
                        req.endAudio()  # Apple's final arrives in parallel, as the fallback
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    self._apple_done.set()
                threading.Thread(target=self._resolve, args=(gen,), daemon=True, name="spacedive-heard").start()
                return
            if req is None:
                self._finish_unlocked(self._transcript)
                return
            try:
                req.endAudio()
            except Exception:  # noqa: BLE001
                self._finish_unlocked(self._transcript)
                return
            if self._finish_timer:
                self._finish_timer.cancel()

            def _give_up() -> None:
                with self._lock:
                    if self._gen == gen and self._listening:
                        self._finish_unlocked(self._transcript)

            self._finish_timer = threading.Timer(self.FINAL_WAIT_S, _give_up)
            self._finish_timer.daemon = True
            self._finish_timer.start()

    def _resolve(self, gen: int) -> None:
        """Key up in clip mode: the clip model's words; when it is slow, offline or not set up, Apple's final (or
        the last live text). Silence gives "" (the caller says nothing was heard)."""
        from spacedive.voice import clip as cliplib

        t0 = time.monotonic()
        seconds = getattr(self.clip, "seconds", None)
        held = seconds() if callable(seconds) else 0.0
        text = self.clip.finish(cliplib.wait_for(held, self.CLIP_WAIT_S))  # a long hold waits longer for the model
        source = "clip"
        if not text:
            heard_nothing = text == ""
            self._apple_done.wait(max(0.0, self.FINAL_WAIT_S - (time.monotonic() - t0)))
            apple = (self._apple_final if self._apple_final is not None else self._transcript) or ""
            if heard_nothing and not apple:
                text, source = "", "silence"
            elif apple:
                text, source = apple, "apple"
            else:
                text, source = "", "none"  # speech, but no model answered and Apple had nothing
        source = mic_signal(self.clip, held, source)
        self.last_source = source
        self.last_wait_s = time.monotonic() - t0
        why = getattr(self.clip, "last_error", "") if source != "clip" else ""
        from spacedive.voice import turn_timing

        turn_timing.mark("heard")
        print(f"  · heard via {source} in {self.last_wait_s * 1000:.0f} ms"
              f"{' (started early)' if getattr(self.clip, 'used_early', False) else ''}"
              f"{f' (model: {why})' if why else ''}", flush=True)
        refused = getattr(self.clip, "refused", 0) if source != "clip" else 0
        if refused and str(refused) not in _REFUSAL_TOLD:  # said once per run; the log has every one
            _REFUSAL_TOLD.add(str(refused))
            self._tell(refusal_line(refused, source == "apple"))
        with self._lock:
            out = self._finish_unlocked(text, source, inline=True) if self._gen == gen and self._listening else None
        if out is not None:
            self._deliver(out)  # this is our own thread: the words go out here, outside the lock

    def stop(self) -> None:
        with self._lock:
            self.stop_unlocked()
        if self.clip is not None:
            self.clip.close()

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
        obs = self._observer
        self._observer = None
        if obs is not None:
            try:
                from Foundation import NSNotificationCenter  # type: ignore

                NSNotificationCenter.defaultCenter().removeObserver_(obs)
            except Exception:  # noqa: BLE001
                pass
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
