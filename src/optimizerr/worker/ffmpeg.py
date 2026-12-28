from __future__ import annotations

import asyncio
import logging
import subprocess
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path

from optimizerr.media import DETACHED, MediaInfo

log = logging.getLogger(f"optimizerr.{__name__}")

SDR_FILTER = "scale=1920:-2,format=yuv420p"
HDR_FILTER = (
    "scale=1920:-2,zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
)


@dataclass(frozen=True)
class Encoder:
    name: str
    options: tuple[str, ...] = ()
    # Only VAAPI needs these: its frames have to be uploaded to the GPU explicitly.
    device_options: tuple[str, ...] = ()
    upload_filter: str = ""


SOFTWARE_ENCODER = Encoder("libx264", ("-preset", "slow"))
HARDWARE_ENCODERS = (
    Encoder("h264_nvenc", ("-preset", "p7")),
    Encoder("h264_qsv", ("-preset", "veryslow")),
    Encoder("h264_amf", ("-quality", "quality")),
    Encoder("h264_videotoolbox"),
    Encoder(
        "h264_vaapi",
        device_options=("-vaapi_device", "/dev/dri/renderD128"),
        upload_filter=",format=nv12,hwupload",
    ),
)


def detect_encoder() -> Encoder:
    """Return the first hardware encoder that can encode a test clip, else libx264."""
    for encoder in HARDWARE_ENCODERS:
        if encoder_works(encoder):
            log.info(f"Using hardware encoder {encoder.name}")
            return encoder
    log.info(f"No hardware encoder available, using {SOFTWARE_ENCODER.name}")
    return SOFTWARE_ENCODER


def encoder_works(encoder: Encoder) -> bool:
    command = [
        "ffmpeg", "-v", "error", *encoder.device_options,
        "-f", "lavfi", "-i", "color=size=1920x1080:duration=0.2",
        "-vf", f"format=yuv420p{encoder.upload_filter}",
        "-c:v", encoder.name, *encoder.options,
        "-f", "null", "-",
    ]  # fmt: skip
    try:
        return subprocess.run(command, capture_output=True, timeout=30).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def build_command(
    source: Path | str, result: Path, encoder: Encoder, media: MediaInfo
) -> list[str]:
    video_filter = HDR_FILTER if media.is_hdr else SDR_FILTER
    return [
        "ffmpeg", "-v", "error", "-nostats", "-progress", "pipe:1", "-y",
        *encoder.device_options,
        "-i", str(source),
        "-map", "0:V:0", "-map", "0:a?",  # The video without cover art, and all audio.
        "-vf", f"{video_filter}{encoder.upload_filter}",
        "-c:v", encoder.name, *encoder.options, "-b:v", "2M",
        "-c:a", "aac", "-ac", "2",
        "-disposition:a", "-default", f"-disposition:a:{media.best_audio}", "+default",
        "-f", "mp4", str(result),
    ]  # fmt: skip


async def transcode(
    source: Path,
    result: Path,
    encoder: Encoder,
    media: MediaInfo,
    report: Callable[[float], Awaitable[None]],
    stream: AsyncGenerator[bytes] | None = None,
) -> None:
    """Transcode `source` to `result`. Cancelling this stops ffmpeg.

    With a `stream`, ffmpeg gets the source from there, and waits whenever it is slower.
    """
    process = await asyncio.create_subprocess_exec(
        *build_command("pipe:0" if stream else source, result, encoder, media),
        stdin=asyncio.subprocess.PIPE if stream else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **DETACHED,
    )
    assert process.stdout is not None and process.stderr is not None
    errors = asyncio.create_task(process.stderr.read())
    feeder = None
    if stream is not None:
        assert process.stdin is not None
        feeder = asyncio.create_task(_feed(stream, process.stdin))
    try:
        async for line in process.stdout:
            key, _, value = line.decode().strip().partition("=")
            if key == "out_time_us" and value.isdigit() and media.duration_seconds > 0:
                await report(min(1.0, int(value) / 1_000_000 / media.duration_seconds))
        if await process.wait() != 0:
            message = (await errors).decode(errors="replace").strip()
            raise RuntimeError(f"ffmpeg failed: {message[-2000:]}")
        if feeder is not None and feeder.done():
            feeder.result()  # Raises if the stream broke, which looks like a normal end to ffmpeg.
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if feeder is not None:
            feeder.cancel()
            await asyncio.wait([feeder])


async def _feed(stream: AsyncGenerator[bytes], stdin: asyncio.StreamWriter) -> None:
    try:
        async with aclosing(stream):
            async for piece in stream:
                try:
                    stdin.write(piece)
                    await stdin.drain()
                except ConnectionError:
                    return  # ffmpeg stopped, and its exit code tells why.
    finally:
        stdin.close()
