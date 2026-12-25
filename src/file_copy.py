from __future__ import annotations

import time
from pathlib import Path

from progress import ProgressCallback, compute_eta

BUFFER_SIZE_BYTES = 1024 * 1024


def copy_with_progress(
    source: Path,
    destination: Path,
    *,
    bwlimit_kbps: int,
    on_progress: ProgressCallback,
) -> None:
    """Copy a file in chunks, enforcing a bandwidth limit and reporting progress."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    total_bytes = source.stat().st_size
    started = time.monotonic()
    copied_bytes = 0

    with source.open("rb") as source_file, destination.open("wb") as destination_file:
        while True:
            chunk = source_file.read(BUFFER_SIZE_BYTES)
            if not chunk:
                break

            destination_file.write(chunk)
            copied_bytes += len(chunk)

            if bwlimit_kbps > 0:
                target_elapsed = copied_bytes / (bwlimit_kbps * 1024)
                elapsed = time.monotonic() - started
                if target_elapsed > elapsed:
                    time.sleep(target_elapsed - elapsed)

            elapsed = time.monotonic() - started
            eta_seconds = compute_eta(float(copied_bytes), float(total_bytes), elapsed)
            on_progress(float(copied_bytes), float(total_bytes), eta_seconds)

    if copied_bytes != total_bytes:
        raise OSError(
            f"Source size changed during copy of {source}: "
            f"expected {total_bytes} bytes, copied {copied_bytes} bytes"
        )
    on_progress(float(copied_bytes), float(total_bytes), 0.0)
