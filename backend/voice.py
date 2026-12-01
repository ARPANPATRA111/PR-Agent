"""Voice note validation, download, and transcription.

Audio is held in memory only: it is downloaded from Telegram, streamed to the
transcription provider, and discarded. It is never written to disk.
"""

from __future__ import annotations

import asyncio
import logging
from math import ceil
from pathlib import PurePosixPath

import httpx

from config import settings

logger = logging.getLogger(__name__)

ALLOWED_VOICE_SUFFIXES = {".ogg", ".oga", ".opus", ".mp3", ".m4a", ".wav", ".webm"}
GROQ_UPLOAD_SUFFIXES = {
    ".oga": ".ogg",
}
GROQ_AUDIO_CONTENT_TYPES = {
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
}
ALLOWED_VOICE_MIME_TYPES = {
    "audio/ogg",
    "audio/opus",
    "audio/mpeg",
    "audio/mp4",
    "audio/x-m4a",
    "audio/wav",
    "audio/webm",
}

# Spoken input for this bot is mostly Indian English and Hinglish about money,
# food, work, and reminders. Priming the decoder with that vocabulary reduces
# mistranscribed amounts and dish names, which are exactly the words the intent
# extractor cannot recover from once they are wrong.
TRANSCRIPTION_VOCABULARY_PROMPT = (
    "Personal tracking notes in Indian English and Hinglish. "
    "Money: rupees, INR, paisa, lakh, crore, EMI, UPI, salary, expense, income. "
    "Food: roti, paratha, dal, sabzi, paneer, curd, dahi, idli, dosa, chai, "
    "calories, protein. "
    "Work: standup, sprint, deploy, review, blocker, meeting, log. "
    "Reminders: today, tomorrow, morning, evening, daily, weekly, remind me."
)

# Voice is billed in short blocks rather than whole minutes. Rounding a
# five-second "note: call mum" up to a full minute exhausted the daily
# allowance after about thirty ordinary notes.
VOICE_QUOTA_UNIT_SECONDS = 15
VOICE_UNITS_PER_MINUTE = 60 // VOICE_QUOTA_UNIT_SECONDS

_TOO_LARGE = "That voice note is larger than the supported limit."
_UNSUPPORTED = "That voice file type is not supported."


def voice_quota_units(duration_seconds: int) -> int:
    """Convert a clip length into billable units, always charging at least one."""
    return max(1, ceil(max(0, duration_seconds) / VOICE_QUOTA_UNIT_SECONDS))


def daily_voice_unit_limit() -> int:
    """Express the configured per-day voice minutes in billable units."""
    return settings.per_user_daily_voice_minutes * VOICE_UNITS_PER_MINUTE


def validate_voice_metadata(
    *,
    duration_seconds: int,
    file_size: int | None,
    mime_type: str | None,
) -> None:
    if duration_seconds <= 0 or duration_seconds > settings.max_voice_duration_seconds:
        raise ValueError(
            f"Voice notes must be between 1 and "
            f"{settings.max_voice_duration_seconds} seconds."
        )
    if file_size is not None and file_size > settings.max_voice_file_size:
        raise ValueError(_TOO_LARGE)
    if mime_type and mime_type.lower() not in ALLOWED_VOICE_MIME_TYPES:
        raise ValueError(_UNSUPPORTED)


def groq_audio_upload_descriptor(file_name: str) -> tuple[str, str]:
    """Return a provider-supported filename and content type.

    Telegram commonly names Ogg/Opus voice notes with an ``.oga`` suffix,
    while Groq accepts the same container only when uploaded as ``.ogg``.
    """
    source_suffix = PurePosixPath(file_name).suffix.lower()
    upload_suffix = GROQ_UPLOAD_SUFFIXES.get(source_suffix, source_suffix)
    if upload_suffix not in GROQ_AUDIO_CONTENT_TYPES:
        raise ValueError(_UNSUPPORTED)
    return f"voice{upload_suffix}", GROQ_AUDIO_CONTENT_TYPES[upload_suffix]


async def download_telegram_audio(file_id: str, bot_token: str) -> tuple[str, bytes]:
    timeout = httpx.Timeout(settings.voice_download_timeout_seconds)
    last_error: Exception | None = None
    for attempt in range(settings.voice_provider_max_attempts):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.get(
                    f"https://api.telegram.org/bot{bot_token}/getFile",
                    params={"file_id": file_id},
                )
                response.raise_for_status()
                file_info = response.json()
                result = file_info.get("result") if file_info.get("ok") else None
                file_path = (
                    result.get("file_path") if isinstance(result, dict) else None
                )
                if not isinstance(file_path, str):
                    raise RuntimeError("Telegram did not return a voice file.")
                suffix = PurePosixPath(file_path).suffix.lower()
                if suffix not in ALLOWED_VOICE_SUFFIXES:
                    raise ValueError(_UNSUPPORTED)

                content = bytearray()
                async with client.stream(
                    "GET",
                    f"https://api.telegram.org/file/bot{bot_token}/{file_path}",
                ) as audio_response:
                    audio_response.raise_for_status()
                    declared_size = audio_response.headers.get("content-length")
                    if (
                        declared_size
                        and int(declared_size) > settings.max_voice_file_size
                    ):
                        raise ValueError(_TOO_LARGE)
                    async for chunk in audio_response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > settings.max_voice_file_size:
                            raise ValueError(_TOO_LARGE)
                return suffix, bytes(content)
        except ValueError:
            raise
        except (httpx.HTTPError, RuntimeError) as exc:
            last_error = exc
            if attempt + 1 < settings.voice_provider_max_attempts:
                await asyncio.sleep(0.25 * (attempt + 1))
    raise RuntimeError("Telegram voice download failed.") from last_error


async def transcribe_audio_bytes(audio_bytes: bytes, suffix: str) -> str:
    """Transcribe one bounded in-memory audio clip."""
    if len(audio_bytes) > settings.max_voice_file_size:
        raise ValueError(_TOO_LARGE)
    upload_name, content_type = groq_audio_upload_descriptor(f"voice{suffix}")
    last_error: Exception | None = None
    from groq_keys import get_groq_key_pool

    pool = get_groq_key_pool()
    for attempt in range(settings.voice_provider_max_attempts):
        # Rotate per attempt so a rate-limited credential does not fail the
        # whole note when another one is free.
        api_key = pool.acquire()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(settings.transcription_timeout_seconds)
            ) as client:
                response = await asyncio.wait_for(
                    client.post(
                        "https://api.groq.com/openai/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        files={
                            "file": (upload_name, audio_bytes, content_type),
                            "model": (None, settings.whisper_model),
                            # Whisper uses the prompt as a decoding prior.
                            "prompt": (None, TRANSCRIPTION_VOCABULARY_PROMPT),
                            "temperature": (None, "0"),
                        },
                    ),
                    timeout=settings.transcription_timeout_seconds,
                )
                response.raise_for_status()
                transcript = response.json().get("text", "").strip()
                if not transcript:
                    raise RuntimeError("Transcription returned no text.")
                logger.info(
                    "Voice transcription completed",
                    extra={"transcript_length": len(transcript)},
                )
                return transcript
        except (httpx.HTTPError, asyncio.TimeoutError, RuntimeError) as exc:
            last_error = exc
            provider_status = (
                exc.response.status_code
                if isinstance(exc, httpx.HTTPStatusError)
                else None
            )
            if provider_status == 429:
                pool.penalise(api_key)
            logger.warning(
                "Voice transcription attempt failed",
                extra={
                    "attempt": attempt + 1,
                    "exception_type": type(exc).__name__,
                    "provider_status_code": provider_status,
                    "upload_suffix": PurePosixPath(upload_name).suffix,
                },
            )
            if attempt + 1 < settings.voice_provider_max_attempts:
                await asyncio.sleep(0.5 * (attempt + 1))
    raise RuntimeError("Voice transcription failed.") from last_error


async def transcribe_telegram_voice(file_id: str, bot_token: str) -> str:
    suffix, audio_bytes = await download_telegram_audio(file_id, bot_token)
    return await transcribe_audio_bytes(audio_bytes, suffix)
