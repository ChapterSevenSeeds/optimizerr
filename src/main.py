from __future__ import annotations

import argparse
import json
import sys


def parse_cli_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Optimizerr media optimizer")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("server", help="Run the optimizer and HTTP stats server")
    subparsers.add_parser("openapi", help="Print the OpenAPI document and exit")
    return parser.parse_args(argv)


def main() -> None:
    args = parse_cli_args(sys.argv[1:])

    if args.command == "openapi":
        from openapi import build_openapi_document

        print(json.dumps(build_openapi_document(), indent=2, sort_keys=True))
        return

    import logging
    import time
    from pathlib import Path

    import humanize

    from config import settings
    from file_scanner import VideoFileScanner
    from http_stats import StatsServer, start_stats_server
    from job_processor import JobProcessor
    from jobs import EnqueueOutcome, FailedState, FinishedState, JobStore, ProcessingState, StartingState
    from media import MediaSourceInfo, purge_temp_artifacts
    from notifications import send_notification

    FORMAT = "%(asctime)s %(levelname)s %(message)s"
    logging.basicConfig(level=logging.INFO, format=FORMAT, datefmt="[%X]", force=True)
    log = logging.getLogger("optimizerr")
    log.handlers = [logging.StreamHandler()]
    log.handlers[0].setFormatter(logging.Formatter(FORMAT, datefmt="[%X]"))
    log.setLevel(logging.INFO)
    log.propagate = False
    logging.getLogger("apprise").setLevel(logging.INFO)
    logging.getLogger("asyncio").setLevel(logging.INFO)

    settings.log_summary(log)
    purge_temp_artifacts()

    expected_files: set[Path] = set()
    first_scan = True

    def handle_job_update(media_file: MediaSourceInfo, state: ProcessingState) -> None:
        if isinstance(state, StartingState):
            size_bytes = media_file.source.stat().st_size
            size_description = f"{humanize.naturalsize(size_bytes, binary=True)} ({size_bytes} bytes)"
            send_notification(
                "Optimization started",
                f"Started optimizing {media_file.source} ({size_description}) to {media_file.optimized_path}",
            )
        elif isinstance(state, FinishedState):
            send_notification(
                "Optimization finished",
                f"Finished optimizing {media_file.source} to {media_file.optimized_path}",
            )
        elif isinstance(state, FailedState):
            send_notification(
                "Optimization failed",
                f"Failed to optimize {media_file.source}: {state.error_string}",
            )

    store = JobStore(
        notify_update=handle_job_update,
        retry_delay_seconds=float(settings.scan_interval_seconds),
    )

    def handle_scanned_file(media_file: MediaSourceInfo) -> bool:
        if first_scan:
            expected_files.add(media_file.optimized_path)
        # A busy rejection must stay uncached so the next scan re-emits this version.
        return store.enqueue(media_file) is not EnqueueOutcome.BUSY

    def handle_scan_complete() -> None:
        nonlocal first_scan
        if not first_scan:
            return
        first_scan = False
        try:
            for path in settings.output_dir.rglob("*"):
                try:
                    if path.is_file() and path not in expected_files:
                        log.warning(f"Orphaned file in output directory: {path}")
                except OSError as e:
                    log.warning(f"Failed to inspect output path {path}: {e}")
        except OSError as e:
            log.error(f"Failed to scan output directory {settings.output_dir}: {e}")

    scanner = VideoFileScanner(
        settings.libraries,
        settings.scan_interval_seconds,
        handle_scanned_file,
        on_scan_complete=handle_scan_complete,
    )
    processor = JobProcessor(store, settings.copy_bwlimit_kbps)

    stats_server: StatsServer | None = None
    try:
        stats_server = start_stats_server(settings.http_host, settings.http_port, store)
        log.info(f"HTTP stats server listening on http://{settings.http_host}:{stats_server.port}")
    except OSError as e:
        log.error(f"Failed to start HTTP stats server: {e}")

    send_notification(
        "Optimizerr Started",
        f"Optimizerr has started with libraries: {settings.libraries} and output directory: {settings.output_dir}",
    )

    scanner.start()
    processor.start()

    try:
        while True:
            if not scanner.is_alive():
                raise RuntimeError("Scanner thread stopped unexpectedly")
            if not processor.is_alive():
                raise RuntimeError("Processor thread stopped unexpectedly")
            time.sleep(1.0)
    except KeyboardInterrupt:
        log.info("Shutting down")
    finally:
        scanner.stop()
        processor.stop()
        if stats_server is not None:
            stats_server.stop()


if __name__ == "__main__":
    main()
