from __future__ import annotations

import argparse
import json
import logging

import structlog
import uvicorn


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="[%X]"))
    logger = logging.getLogger("optimizerr")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    # ChanX logs every connection.
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))


def run_server() -> None:
    from optimizerr.config import ServerSettings
    from optimizerr.server.app import create_server_app

    settings = ServerSettings()  # type: ignore[call-arg]
    app = create_server_app(settings)
    uvicorn.run(app, host=settings.http_host, port=settings.http_port, log_level="warning")


def run_worker() -> None:
    from optimizerr.config import WorkerSettings
    from optimizerr.worker.app import create_worker_app

    settings = WorkerSettings()  # type: ignore[call-arg]
    app = create_worker_app(settings)
    uvicorn.run(app, host=settings.worker_host, port=settings.worker_port, log_level="warning")


def print_openapi() -> None:
    from optimizerr.server.app import create_server_app

    print(json.dumps(create_server_app(None).openapi(), indent=2))


COMMANDS = {
    "server": (run_server, "Run the server: scanning, scheduling and the web UI"),
    "worker": (run_worker, "Run a transcoding worker"),
    "openapi": (print_openapi, "Print the server's OpenAPI document"),
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Optimizerr media optimizer")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, (_, help_text) in COMMANDS.items():
        subparsers.add_parser(name, help=help_text)
    command, _ = COMMANDS[parser.parse_args().command]
    setup_logging()
    command()


if __name__ == "__main__":
    main()
