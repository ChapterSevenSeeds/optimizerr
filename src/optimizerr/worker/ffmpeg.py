from __future__ import annotations

import asyncio
import logging
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from optimizerr.media import DETACHED, probe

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


def build_command(source: Path, result: Path, encoder: Encoder, is_hdr: bool) -> list[str]:
    video_filter = HDR_FILTER if is_hdr else SDR_FILTER
    return [
        "ffmpeg", "-v", "error", "-nostats", "-progress", "pipe:1", "-y",
        *encoder.device_options,
        "-i", str(source),
        "-vf", f"{video_filter}{encoder.upload_filter}",
        "-c:v", encoder.name, *encoder.options, "-b:v", "2M",
        "-c:a", "aac", "-ac", "2",
        "-f", "mp4", str(result),
    ]  # fmt: skip


async def transcode(
    source: Path,
    result: Path,
    encoder: Encoder,
    report: Callable[[float], Awaitable[None]],
) -> None:
    """Transcode `source` to `result`. Cancelling this stops ffmpeg."""
    media = await asyncio.to_thread(probe, source)
    process = await asyncio.create_subprocess_exec(
        *build_command(source, result, encoder, media.is_hdr),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **DETACHED,
    )
    assert process.stdout is not None and process.stderr is not None
    errors = asyncio.create_task(process.stderr.read())
    try:
        async for line in process.stdout:
            key, _, value = line.decode().strip().partition("=")
            if key == "out_time_us" and value.isdigit() and media.duration_seconds > 0:
                await report(min(1.0, int(value) / 1_000_000 / media.duration_seconds))
        if await process.wait() != 0:
            message = (await errors).decode(errors="replace").strip()
            raise RuntimeError(f"ffmpeg failed: {message[-2000:]}")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
