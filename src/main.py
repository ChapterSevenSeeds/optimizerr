from __future__ import annotations

import argparse
import json
import logging
import sys


def parse_cli_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Optimizerr media optimizer")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("server", help="Run the master controller, database and web UI")
    subparsers.add_parser("worker", help="Run a transcoding worker HTTP server")
    subparsers.add_parser("openapi", help="Print the OpenAPI document and exit")
    return parser.parse_args(argv)


def setup_logging() -> logging.Logger:
    fmt = "%(asctime)s %(levelname)s %(message)s"
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(fmt, datefmt="[%X]"))
    root = logging.getLogger("optimizerr")
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    root.propagate = False
    logging.getLogger("apprise").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    return root


def main(argv: list[str] | None = None) -> None:
    args = parse_cli_args(sys.argv[1:] if argv is None else argv)

    if args.command == "openapi":
        from optimizerr.server.openapi import build_openapi_document

        print(json.dumps(build_openapi_document(), indent=2, sort_keys=True))
        return

    import uvicorn

    log = setup_logging()

    if args.command == "server":
        from optimizerr.config import ServerSettings
        from optimizerr.server.app import create_server_app

        settings = ServerSettings()  # type: ignore[call-arg]
        settings.log_summary(log)
        app = create_server_app(settings)
        log.info(f"Server starting on http://{settings.http_host}:{settings.http_port}")
        uvicorn.run(app, host=settings.http_host, port=settings.http_port, log_level="warning", access_log=False)
        log.info("Shutting down")
        return

    if args.command == "worker":
        from optimizerr.config import WorkerSettings
        from optimizerr.worker.app import create_worker_app

        worker_settings = WorkerSettings()  # type: ignore[call-arg]
        log.info(f"Worker name: {worker_settings.worker_name}")
        log.info(f"Worker work directory: {worker_settings.worker_work_dir}")
        log.info("Worker API key: configured (redacted)")
        log.info(f"Worker HTTP server: {worker_settings.worker_host}:{worker_settings.worker_port}")
        app = create_worker_app(worker_settings)
        uvicorn.run(
            app,
            host=worker_settings.worker_host,
            port=worker_settings.worker_port,
            log_level="warning",
            access_log=False,
        )
        log.info("Shutting down")
        return

    raise RuntimeError(f"Unknown command: {args.command}")


if __name__ == "__main__":
    main()
