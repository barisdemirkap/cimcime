"""Voice notes over Telegram: local speech-to-text in, text-to-speech out.

Deterministic pipeline, no LLM tokens. Voice stays off the critical path: every function
raises VoiceError on failure and the caller answers in text instead. Approval gates never
accept voice input (GLOSSARY / ADR-0001) - transcripts are text for Cimcime to read, and any
action-triggering or gate-related command must be echoed and confirmed by typed text.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import uuid

from pathlib import Path

from cimcime import pronounce
from cimcime.config import owner_language

VOICE_DISABLED_ENV = "CIMCIME_VOICE"  # set to "off" to disable
VOICE_DISABLED_FLAG = Path.home() / ".cache" / "cimcime" / "voice.off"
MODEL_ENV = "CIMCIME_WHISPER_MODEL"
DEFAULT_MODEL = Path.home() / ".cache" / "cimcime" / "models" / "ggml-large-v3-turbo-q5_0.bin"
TTS_VOICE_ENV = "CIMCIME_TTS_VOICE"
DEFAULT_TTS_VOICE = "tr-TR-EmelNeural"  # the only female Turkish neural voice edge-tts offers
TTS_RATE_ENV = "CIMCIME_TTS_RATE"
TTS_PITCH_ENV = "CIMCIME_TTS_PITCH"
DEFAULT_TTS_RATE = "+5%"  # +12% sounded rushed and robotic; brisk but breathable
DEFAULT_TTS_PITCH = "-6Hz"  # user asked for a thicker, deeper voice (was +3Hz)
LOCAL_FALLBACK_VOICE = "Yelda"
EN_VOICE_ENV = "CIMCIME_TTS_EN_VOICE"  # voice for English spans in mixed-language notes (owner m2234)
DEFAULT_EN_VOICE = "en-US-AvaNeural"  # female like the Turkish voice; edge-tts, same online service
EN_LOCAL_FALLBACK_VOICE = "Samantha"
DEFAULT_EN_RATE = "+5%"
DEFAULT_EN_PITCH = "+0Hz"
SPAN_GAP_SECONDS = 0.05
TTS_ENGINE_ENV = "CIMCIME_TTS_ENGINE"  # "yazgi" (default, owner pick m1944), "chatterbox" (opt-in) or "edge"
YAZGI_PY = Path.home() / ".local" / "share" / "la-fontaine-tts" / "yazgi" / ".venv" / "bin" / "python"
YAZGI_VOICE = "female-01"
YAZGI_TEMPO_ENV = "CIMCIME_YAZGI_TEMPO"
DEFAULT_YAZGI_TEMPO = "1.15"  # owner wants fast, energetic delivery; yazgi has no rate control so ffmpeg atempo
CHATTERBOX_PY = Path.home() / ".local" / "share" / "chatterbox-tts" / "bin" / "python"
CHATTERBOX_REF = Path.home() / ".local" / "share" / "cimcime" / "chatterbox_ref.wav"  # voice-cloning reference clip
CHATTERBOX_TEMPO_ENV = "CIMCIME_CHATTERBOX_TEMPO"
DEFAULT_CHATTERBOX_TEMPO = "1.25"
TELEGRAM_ENV_FILE = Path.home() / ".claude" / "channels" / "telegram" / ".env"
EDGE_TTS_FALLBACK = Path.home() / ".local" / "bin" / "edge-tts"

MAX_AUDIO_BYTES = 20 * 1024 * 1024  # Telegram getFile limit
MAX_AUDIO_SECONDS = 180
MAX_TTS_CHARS = 700  # short summaries only; also bounds what is sent to the TTS provider
STT_TIMEOUT = 180
TTS_TIMEOUT = 60


class VoiceError(RuntimeError):
    pass


def is_enabled() -> bool:
    return os.environ.get(VOICE_DISABLED_ENV, "").lower() != "off" and not VOICE_DISABLED_FLAG.exists()


def _require_enabled() -> None:
    if not is_enabled():
        raise VoiceError("voice is switched off (CIMCIME_VOICE=off or kill-switch file present)")


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True)
    except FileNotFoundError as exc:
        raise VoiceError(f"missing tool: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise VoiceError(f"{cmd[0]} timed out after {timeout}s") from exc
    except subprocess.CalledProcessError as exc:
        raise VoiceError(f"{cmd[0]} failed: {(exc.stderr or '').strip()[-300:]}") from exc


def _find_tool(name: str, fallback: Path | None = None) -> str:
    found = shutil.which(name)
    if found:
        return found
    if fallback and fallback.exists():
        return str(fallback)
    raise VoiceError(f"missing tool: {name}")


def audio_duration_seconds(path: Path) -> float:
    ffprobe = _find_tool("ffprobe")
    out = _run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        timeout=15,
    ).stdout.strip()
    try:
        return float(out)
    except ValueError as exc:
        raise VoiceError("could not read audio duration") from exc


def transcribe(audio_path: Path, language: str | None = None) -> str:
    """Local whisper.cpp transcription, in the owner's language unless `language` is given. A named language is
    forced (no auto-detect) because Turkish misdetected as another language produces confident nonsense."""
    _require_enabled()
    language = language or owner_language()[0]
    audio_path = Path(audio_path)
    if not audio_path.is_file():
        raise VoiceError(f"audio file not found: {audio_path}")
    if audio_path.stat().st_size > MAX_AUDIO_BYTES:
        raise VoiceError("audio file too large (over 20 MB)")
    if audio_duration_seconds(audio_path) > MAX_AUDIO_SECONDS:
        raise VoiceError(f"audio longer than {MAX_AUDIO_SECONDS}s")
    model = Path(os.environ.get(MODEL_ENV) or DEFAULT_MODEL)
    if not model.is_file():
        raise VoiceError(f"whisper model missing: {model}")
    ffmpeg = _find_tool("ffmpeg")
    whisper = _find_tool("whisper-cli")
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "in.wav"
        _run([ffmpeg, "-y", "-i", str(audio_path), "-ar", "16000", "-ac", "1", str(wav)], timeout=60)
        result = _run(
            [whisper, "-m", str(model), "-f", str(wav), "-l", language, "-nt", "-np"],
            timeout=STT_TIMEOUT,
        )
    text = " ".join(result.stdout.split())
    if not text:
        raise VoiceError("empty transcript")
    return text


def _synthesize_edge(text: str, voice: str, mp3: Path, rate: str | None = None, pitch: str | None = None) -> None:
    edge = _find_tool("edge-tts", EDGE_TTS_FALLBACK)
    rate = rate or os.environ.get(TTS_RATE_ENV) or DEFAULT_TTS_RATE
    pitch = pitch or os.environ.get(TTS_PITCH_ENV) or DEFAULT_TTS_PITCH
    # "=" form so a leading "-" in a value is not parsed as a flag
    _run(
        [edge, "--voice", voice, f"--rate={rate}", f"--pitch={pitch}", "--text", text, "--write-media", str(mp3)],
        timeout=TTS_TIMEOUT,
    )


def _shift(value: str, delta: int) -> str:
    """Offset a '+N%' / '+NHz' style value by delta, keeping its unit."""
    unit = "%" if value.endswith("%") else "Hz"
    num = int(value.rstrip("%Hz").replace("+", "") or 0) + delta
    return f"{num:+d}{unit}"


def _clauses(sentence: str) -> list[str]:
    """Split one sentence at commas/semicolons/colons into phrases, keeping the mark with the
    phrase. Phrases under three words are merged forward so the speech is not choppy."""
    raw = [c.strip() for c in re.findall(r"[^,;:]+[,;:]?", sentence) if c.strip()]
    merged: list[str] = []
    carry = ""
    for c in raw:
        c = f"{carry} {c}".strip()
        carry = ""
        if len(c.split()) < 3 and c is not raw[-1]:
            carry = c
            continue
        merged.append(c)
    if carry:
        if merged:
            merged[-1] = f"{merged[-1]} {carry}"
        else:
            merged.append(carry)
    return merged


# Inline emotion tags, e.g. "[happy] Harika!". Each applies to the sentence it opens and shifts
# that sentence's (rate %, pitch Hz) on top of the base voice. edge-tts has no style control for
# Turkish, so emotion is carried by prosody only.
EMOTIONS: dict[str, tuple[int, int]] = {
    "happy": (4, 5),
    "excited": (8, 9),
    "curious": (1, 6),
    "sorry": (-8, -4),
    "worried": (-5, 2),
    "proud": (-2, 4),
    "calm": (-6, -2),
    "whisper": (-10, -6),
}
_EMOTION_TAG = re.compile(r"^\s*\[(" + "|".join(EMOTIONS) + r")\]\s*", re.IGNORECASE)


def strip_emotion_tags(text: str) -> str:
    return re.sub(r"\[(?:" + "|".join(EMOTIONS) + r")\]\s*", "", text, flags=re.IGNORECASE)


def split_segments(text: str) -> list[tuple[str, float, int, int]]:
    """Split speech text into (phrase, pause_after_seconds, rate_delta, pitch_delta).

    Synthesizing phrase by phrase and inserting real silence gives natural breathing. Within a
    sentence, phrases ending in a comma/semicolon keep a slight pitch lift and a short pause
    (the voice is "continuing"); the last phrase settles lower and slower. Questions lift,
    exclamations speed up, a trailing '...' slows and falls, and long sentences get a longer
    pause after them."""
    text = text.replace(" - ", ", ").replace("—", ", ")
    parts = re.findall(r"[^.!?…]+(?:\.\.\.|[.!?…])*", text)
    segments: list[tuple[str, float, int, int]] = []
    for part in parts:
        sent = part.strip()
        emo = _EMOTION_TAG.match(sent)
        emo_rate, emo_pitch = EMOTIONS[emo.group(1).lower()] if emo else (0, 0)
        if emo:
            sent = sent[emo.end():]
        if not sent or not re.search(r"\w", sent):
            continue
        first_of_sentence = len(segments)
        if sent.endswith("?"):
            end = (0.12, 0, 4)
        elif sent.endswith("!"):
            end = (0.08, 4, 3)
        elif sent.endswith(("...", "…")):
            end = (0.2, -8, -2)
        else:
            end = (0.08, -2, -1)  # a plain statement settles down
        if len(sent.split()) > 14:
            end = (end[0] + 0.04, end[1], end[2])
        clauses = _clauses(sent)
        for i, c in enumerate(clauses):
            if i < len(clauses) - 1:
                pause = 0.12 if c.endswith((";", ":")) else 0.03
                segments.append((c, pause, 1, 2))  # continuation: small lift, no slowdown
            else:
                segments.append((c, *end))
        for k in range(first_of_sentence, len(segments)):
            t, p, r, h = segments[k]
            segments[k] = (t, p, r + emo_rate, h + emo_pitch)
    # a very short opener ("Tamam.", "Merhaba!") gets a shorter beat so it flows into the next line
    return [(t, min(p, 0.05) if len(t) < 12 else p, r, h) for t, p, r, h in segments]


def _synthesize_edge_natural(text: str, voice: str, out: Path, tmp: Path,
                             base_rate: str | None = None, base_pitch: str | None = None) -> None:
    segments = split_segments(text)
    if not segments:
        raise VoiceError("nothing to say")
    base_rate = base_rate or os.environ.get(TTS_RATE_ENV) or DEFAULT_TTS_RATE
    base_pitch = base_pitch or os.environ.get(TTS_PITCH_ENV) or DEFAULT_TTS_PITCH
    mp3s: list[Path] = []
    for i, (sent, _pause, rate_delta, pitch_delta) in enumerate(segments):
        mp3 = tmp / f"{out.stem}-seg{i}.mp3"
        _synthesize_edge(sent, voice, mp3, rate=_shift(base_rate, rate_delta), pitch=_shift(base_pitch, pitch_delta))
        mp3s.append(mp3)
    ffmpeg = _find_tool("ffmpeg")
    cmd = [ffmpeg, "-y"]
    for m in mp3s:
        cmd += ["-i", str(m)]
    chains = [
        f"[{i}:a]aresample=48000,aformat=channel_layouts=mono,silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse,apad=pad_dur={pause}[a{i}]"
        for i, (_t, pause, _r, _p) in enumerate(segments)
    ]
    concat = "".join(f"[a{i}]" for i in range(len(segments))) + f"concat=n={len(segments)}:v=0:a=1[out]"
    cmd += ["-filter_complex", ";".join(chains + [concat]), "-map", "[out]", str(out)]
    _run(cmd, timeout=90)


def _prepare_speech_text(text: str) -> str:
    """Keep line breaks as pauses: after a sentence mark a newline stays a break, otherwise it
    becomes a comma, so the voice phrases naturally instead of running lines together."""
    out = ""
    for ln in (ln.strip() for ln in text.splitlines()):
        if not ln:
            continue
        if out:
            out += " " if out[-1] in ".!?:;," else ", "
        out += " ".join(ln.split())
    return out


def _synthesize_yazgi(text: str, out: Path, tmp: Path) -> None:
    """Local open-weights Turkish voice (owner's pick, m1944). Sentence marks carry the emphasis."""
    if not YAZGI_PY.is_file():
        raise VoiceError(f"yazgi engine not installed ({YAZGI_PY})")
    txt, raw = tmp / "yazgi.txt", tmp / "yazgi.wav"
    txt.write_text(strip_emotion_tags(text), encoding="utf-8")
    _run([str(YAZGI_PY), "-I", str(Path(__file__).with_name("yazgi_runner.py")), str(txt), str(raw), YAZGI_VOICE], timeout=300)
    tempo = os.environ.get(YAZGI_TEMPO_ENV) or DEFAULT_YAZGI_TEMPO
    _run([_find_tool("ffmpeg"), "-y", "-i", str(raw), "-filter:a", f"atempo={tempo}", str(out)], timeout=60)


def _synthesize_chatterbox(text: str, out: Path, tmp: Path) -> None:
    """Local Chatterbox multilingual voice (opt-in via CIMCIME_TTS_ENGINE=chatterbox)."""
    if not CHATTERBOX_PY.is_file():
        raise VoiceError(f"chatterbox engine not installed ({CHATTERBOX_PY})")
    if not CHATTERBOX_REF.is_file():
        raise VoiceError(f"chatterbox reference clip missing ({CHATTERBOX_REF})")
    txt, raw = tmp / "chatterbox.txt", tmp / "chatterbox.wav"
    txt.write_text(strip_emotion_tags(text), encoding="utf-8")
    runner = str(Path(__file__).with_name("chatterbox_runner.py"))
    _run([str(CHATTERBOX_PY), "-I", runner, str(txt), str(raw), str(CHATTERBOX_REF)], timeout=300)
    tempo = os.environ.get(CHATTERBOX_TEMPO_ENV) or DEFAULT_CHATTERBOX_TEMPO
    _run([_find_tool("ffmpeg"), "-y", "-i", str(raw), "-filter:a", f"atempo={tempo}", str(out)], timeout=60)


def _synthesize_local(text: str, aiff: Path) -> None:
    _run(["say", "-v", LOCAL_FALLBACK_VOICE, "-o", str(aiff), strip_emotion_tags(text)], timeout=TTS_TIMEOUT)


def _synthesize_turkish(text: str, out: Path, tmp: Path) -> str:
    """Turkish speech into `out` (wav): yazgi (default) / chatterbox / edge Turkish, then macOS say.
    Returns the engine name."""
    voice = os.environ.get(TTS_VOICE_ENV) or DEFAULT_TTS_VOICE
    try:
        chosen = os.environ.get(TTS_ENGINE_ENV) or "yazgi"
        if chosen in ("yazgi", "chatterbox"):
            try:
                if chosen == "chatterbox":
                    try:
                        _synthesize_chatterbox(text, out, tmp)
                        return "chatterbox"
                    except VoiceError:
                        _synthesize_yazgi(text, out, tmp)
                        return "yazgi"
                _synthesize_yazgi(text, out, tmp)
                return "yazgi"
            except VoiceError:
                _synthesize_edge_natural(text, voice, out, tmp)
                return "edge"
        _synthesize_edge_natural(text, voice, out, tmp)
        return "edge"
    except VoiceError:
        aiff = out.with_suffix(".aiff")
        _synthesize_local(text, aiff)
        _run([_find_tool("ffmpeg"), "-y", "-i", str(aiff), str(out)], timeout=60)
        return "macos-say"


def _synthesize_local_voice(text: str, voice_name: str, aiff: Path) -> None:
    _run(["say", "-v", voice_name, "-o", str(aiff), strip_emotion_tags(text)], timeout=TTS_TIMEOUT)


def _synthesize_english(text: str, out: Path, tmp: Path) -> str:
    """English span into `out` (wav): edge-tts en-US neural, then macOS `say -v Samantha`."""
    text = pronounce.apply_english(text)
    voice = os.environ.get(EN_VOICE_ENV) or DEFAULT_EN_VOICE
    try:
        _synthesize_edge_natural(text, voice, out, tmp, base_rate=DEFAULT_EN_RATE, base_pitch=DEFAULT_EN_PITCH)
        return "edge-en"
    except VoiceError:
        aiff = out.with_suffix(".aiff")
        _synthesize_local_voice(text, EN_LOCAL_FALLBACK_VOICE, aiff)
        _run([_find_tool("ffmpeg"), "-y", "-i", str(aiff), str(out)], timeout=60)
        return "macos-say-en"


def _concat_audio(parts: list[Path], out: Path) -> None:
    """Join span files into one wav, each normalised and trimmed, with a short gap between spans."""
    cmd = [_find_tool("ffmpeg"), "-y"]
    for p in parts:
        cmd += ["-i", str(p)]
    chains = [
        f"[{i}:a]aresample=48000,aformat=channel_layouts=mono,silenceremove=start_periods=1:start_threshold=-45dB,"
        f"areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse,apad=pad_dur={SPAN_GAP_SECONDS}[a{i}]"
        for i in range(len(parts))
    ]
    concat = "".join(f"[a{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1[out]"
    cmd += ["-filter_complex", ";".join(chains + [concat]), "-map", "[out]", str(out)]
    _run(cmd, timeout=120)


def _synthesize_mixed(spans: list[tuple[str, str]], out: Path, tmp: Path) -> str:
    """Per-span synthesis: Turkish spans on the Turkish engine, English spans on the English voice."""
    parts: list[Path] = []
    engines: list[str] = []
    for i, (lang, chunk) in enumerate(s for s in spans if re.search(r"\w", s[1])):  # skip punctuation-only
        part = tmp / f"span{i}.wav"
        engine = (_synthesize_english if lang == "en" else _synthesize_turkish)(chunk, part, tmp)
        parts.append(part)
        if engine not in engines:
            engines.append(engine)
    _concat_audio(parts, out)
    return "+".join(engines)


_TURKISH_LETTERS = re.compile("[ğışĞİŞ]")


def _speaks_turkish(text: str) -> bool:
    language = owner_language()[0]
    return language == "tr" or language == "auto" and bool(_TURKISH_LETTERS.search(text))


def _synthesize_owner_language(text: str, out: Path, tmp: Path) -> str:
    """The whole text in one voice, for an owner who does not read Turkish."""
    language = owner_language()[0]
    if language in ("en", "auto"):
        return _synthesize_english(text, out, tmp)
    voice = os.environ.get(TTS_VOICE_ENV)
    if not voice:
        raise VoiceError(f"no voice chosen for language {language}: set {TTS_VOICE_ENV} to one of `edge-tts --list-voices`")
    _synthesize_edge_natural(text, voice, out, tmp)
    return "edge"


def synthesize(text: str, out_ogg: Path) -> str:
    """Text -> ogg/opus voice note. Returns which engine produced it. The neural voice sends
    the text to Microsoft's online service; on any failure it falls back to the local macOS voice.

    Mixed language (owner m2234): English spans, marked {en}...{/en} or found by the conservative
    auto-detector in pronounce.py, are spoken by an English voice; the rest stays Turkish. Text with no
    English span takes the unchanged single-voice path. All of this for Turkish text only: an owner with another
    language hears one voice."""
    _require_enabled()
    text = _prepare_speech_text(text)
    turkish = _speaks_turkish(text)
    spans = pronounce.split_spans(text) if turkish else [("", pronounce.strip_markers(text))]
    spans = [(l, pronounce.apply(t) if l == "tr" else t) for l, t in spans]
    spoken = "".join(t for _l, t in spans)
    if not spoken.strip():
        raise VoiceError("nothing to say")
    if len(spoken) > MAX_TTS_CHARS:
        raise VoiceError(f"text too long for a voice note ({len(spoken)} > {MAX_TTS_CHARS} chars)")
    ffmpeg = _find_tool("ffmpeg")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "speech.wav"
        if not turkish:
            engine = _synthesize_owner_language(spoken, src, Path(tmp))
        elif any(l == "en" for l, _t in spans):
            engine = _synthesize_mixed(spans, src, Path(tmp))
        else:
            engine = _synthesize_turkish(spoken, src, Path(tmp))
        _run(
            [ffmpeg, "-y", "-i", str(src), "-c:a", "libopus", "-b:a", "32k", "-ar", "48000", "-ac", "1", str(out_ogg)],
            timeout=60,
        )
    return engine


def _bot_token() -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token and TELEGRAM_ENV_FILE.is_file():
        for line in TELEGRAM_ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                token = line.split("=", 1)[1].strip().strip("'\"")
    if not token:
        raise VoiceError("telegram bot token not found")
    return token


def send_voice(chat_id: str, ogg_path: Path, caption: str | None = None) -> str:
    """Bot API sendVoice. Reads the token the Telegram plugin already stores; never logs it."""
    _require_enabled()
    token = _bot_token()
    boundary = uuid.uuid4().hex
    parts: list[bytes] = []

    def field(name: str, value: str) -> None:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )

    field("chat_id", str(chat_id))
    if caption:
        field("caption", caption[:1000])
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="voice"; filename="reply.ogg"\r\n'
            "Content-Type: audio/ogg\r\n\r\n"
        ).encode()
        + Path(ogg_path).read_bytes()
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendVoice",
        data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read())
    except urllib.error.URLError as exc:
        # Never include the URL (it contains the token) in the message.
        raise VoiceError(f"sendVoice network error: {type(exc).__name__}") from exc
    if not body.get("ok"):
        raise VoiceError(f"sendVoice rejected: {body.get('description', 'unknown')}")
    return str(body["result"]["message_id"])


def speak(chat_id: str, text: str, caption: str | None = None) -> dict:
    """Synthesize and send. Returns {message_id, engine}. Raises VoiceError - caller falls back to text."""
    with tempfile.TemporaryDirectory() as tmp:
        ogg = Path(tmp) / "reply.ogg"
        engine = synthesize(text, ogg)
        message_id = send_voice(chat_id, ogg, caption=caption if caption is not None else pronounce.strip_markers(strip_emotion_tags(text)))
    return {"message_id": message_id, "engine": engine}


def doctor() -> list[tuple[str, bool, str]]:
    """(name, ok, detail) for each dependency. Run after OS or brew updates."""
    checks: list[tuple[str, bool, str]] = []
    for tool in ("ffmpeg", "ffprobe", "whisper-cli", "say"):
        path = shutil.which(tool)
        checks.append((tool, bool(path), path or "not found"))
    edge = shutil.which("edge-tts") or (str(EDGE_TTS_FALLBACK) if EDGE_TTS_FALLBACK.exists() else None)
    checks.append(("edge-tts", bool(edge), edge or "not found (uv tool install edge-tts)"))
    model = Path(os.environ.get(MODEL_ENV) or DEFAULT_MODEL)
    checks.append(("whisper model", model.is_file(), str(model)))
    checks.append(("telegram token", TELEGRAM_ENV_FILE.is_file() or bool(os.environ.get("TELEGRAM_BOT_TOKEN")), "present or missing (value never shown)"))
    checks.append(("voice enabled", is_enabled(), "off via CIMCIME_VOICE or kill-switch file" if not is_enabled() else "on"))
    return checks
