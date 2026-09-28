from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
import database


# ---------------------------------------------------------------------------
# Supervisor configuration
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent

HEALTH_CHECK_INTERVAL = 5.0

RESTART_BACKOFFS: tuple[int, ...] = (
    2,
    5,
    10,
    30,
    60,
)

MAX_BACKOFF = 60

# After this much uninterrupted runtime, a previous crash history is
# considered stale and restart backoff returns to the initial 2 seconds.
STABLE_RESET_SECONDS = 180.0

SHUTDOWN_GRACE_SECONDS = 8.0


PROCESS_SCRIPTS: dict[str, str] = {
    "scraper_aukro": "scraper_aukro.py",
    "scraper_bazos": "scraper_bazos.py",
    "scraper_sbazar": "scraper_sbazar.py",
    "arbitrage_engine": "arbitrage_engine.py",
    "auction_watcher": "auction_watcher.py",
    "notifier_bot": "notifier_bot.py",
    "market_builder": "market_builder.py",
}


shutdown_event = threading.Event()


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

class ProcessNameFilter(logging.Filter):
    """
    Ensure every log record has a logical `service` field.

    Logs generated directly by the supervisor can override it through a
    LoggerAdapter. Logs from database.init_db(), config, etc. fall back
    to "supervisor".
    """

    def filter(
        self,
        record: logging.LogRecord,
    ) -> bool:
        if not hasattr(
            record,
            "service",
        ):
            record.service = "supervisor"

        return True


def configure_logging() -> None:
    level = getattr(
        logging,
        config.LOG_LEVEL,
        logging.INFO,
    )

    logging.basicConfig(
        level=level,
        format=(
            "%(asctime)s "
            "%(levelname)s "
            "[%(service)s] "
            "%(message)s"
        ),
        force=True,
    )

    config.add_file_logging(
        "main",
        "%(asctime)s %(levelname)s [%(service)s] %(message)s",
    )

    for handler in logging.getLogger().handlers:
        handler.addFilter(
            ProcessNameFilter()
        )


base_logger = logging.getLogger(
    "market_arbitrage.supervisor"
)


def process_logger(
    process_name: str,
) -> logging.LoggerAdapter:
    return logging.LoggerAdapter(
        base_logger,
        {
            "service": process_name,
        },
    )


supervisor_logger = process_logger(
    "supervisor"
)


# ---------------------------------------------------------------------------
# Child process state
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class ProcessState:
    name: str
    script_path: Path

    process: subprocess.Popen[Any] | None = None

    restart_count: int = 0

    # Index into RESTART_BACKOFFS for the NEXT crash.
    backoff_index: int = 0

    current_backoff: int = 0

    last_start_monotonic: float | None = None
    last_start_at: datetime | None = None

    next_restart_monotonic: float = 0.0

    stable_reset_done: bool = False

    stopping: bool = False

    # Set when the child exits with config.EXIT_CONFIG_ERROR: restarting
    # cannot fix a bad .env, so the service stays stopped.
    disabled: bool = False

    def is_running(self) -> bool:
        return (
            self.process is not None
            and self.process.poll() is None
        )

    def runtime_seconds(
        self,
        *,
        now: float | None = None,
    ) -> float:
        if self.last_start_monotonic is None:
            return 0.0

        current = (
            time.monotonic()
            if now is None
            else now
        )

        return max(
            0.0,
            current - self.last_start_monotonic,
        )


# ---------------------------------------------------------------------------
# Backoff
# ---------------------------------------------------------------------------

def _next_backoff(
    state: ProcessState,
) -> int:
    index = min(
        state.backoff_index,
        len(RESTART_BACKOFFS) - 1,
    )

    delay = min(
        RESTART_BACKOFFS[index],
        MAX_BACKOFF,
    )

    if (
        state.backoff_index
        < len(RESTART_BACKOFFS) - 1
    ):
        state.backoff_index += 1

    state.current_backoff = delay

    return delay


def _reset_backoff(
    state: ProcessState,
) -> None:
    state.backoff_index = 0
    state.current_backoff = 0
    state.stable_reset_done = True


def schedule_restart(
    state: ProcessState,
) -> None:
    if shutdown_event.is_set():
        return

    delay = _next_backoff(
        state
    )

    state.next_restart_monotonic = (
        time.monotonic()
        + delay
    )

    logger = process_logger(
        state.name
    )

    logger.warning(
        "Restart scheduled in %d seconds",
        delay,
    )


# ---------------------------------------------------------------------------
# Starting child processes
# ---------------------------------------------------------------------------

def _child_environment(
    state: ProcessState,
) -> dict[str, str]:
    env = os.environ.copy()

    env["PYTHONUNBUFFERED"] = "1"

    # Not required by current children, but useful for future logging
    # without changing how they are launched.
    env["MARKET_ARBITRAGE_PROCESS"] = (
        state.name
    )

    return env


def start_process(
    state: ProcessState,
    *,
    is_restart: bool = False,
) -> bool:
    logger = process_logger(
        state.name
    )

    if shutdown_event.is_set():
        return False

    if state.is_running():
        return True

    if is_restart:
        state.restart_count += 1

    if not state.script_path.is_file():
        logger.error(
            "Script does not exist: %s",
            state.script_path,
        )

        state.process = None

        schedule_restart(
            state
        )

        return False

    command = [
        sys.executable,
        str(state.script_path),
    ]

    try:
        process = subprocess.Popen(
            command,
            cwd=str(BASE_DIR),
            env=_child_environment(
                state
            ),
            shell=False,
        )

    except (
        OSError,
        subprocess.SubprocessError,
    ):
        logger.exception(
            "Failed to start process"
        )

        state.process = None

        schedule_restart(
            state
        )

        return False

    state.process = process

    state.last_start_monotonic = (
        time.monotonic()
    )

    state.last_start_at = (
        datetime.now(
            timezone.utc
        )
    )

    state.next_restart_monotonic = 0.0
    state.stable_reset_done = False
    state.stopping = False

    logger.info(
        (
            "Started pid=%d "
            "restart_count=%d"
        ),
        process.pid,
        state.restart_count,
    )

    return True


# ---------------------------------------------------------------------------
# Health monitoring
# ---------------------------------------------------------------------------

def _check_stable_runtime(
    state: ProcessState,
    now: float,
) -> None:
    if not state.is_running():
        return

    if state.stable_reset_done:
        return

    runtime = state.runtime_seconds(
        now=now
    )

    if runtime < STABLE_RESET_SECONDS:
        return

    # Only log a reset if there was actually some previous crash/backoff.
    had_backoff = (
        state.backoff_index > 0
        or state.current_backoff > 0
    )

    _reset_backoff(
        state
    )

    if had_backoff:
        process_logger(
            state.name
        ).info(
            (
                "Process stable for %.0f seconds; "
                "restart backoff reset"
            ),
            runtime,
        )


def _handle_dead_process(
    state: ProcessState,
    now: float,
) -> None:
    process = state.process

    if process is None:
        return

    exit_code = process.poll()

    if exit_code is None:
        return

    logger = process_logger(
        state.name
    )

    runtime = state.runtime_seconds(
        now=now
    )

    logger.error(
        (
            "Process exited "
            "pid=%s exit_code=%s runtime=%.1fs"
        ),
        process.pid,
        exit_code,
        runtime,
    )

    state.process = None

    if shutdown_event.is_set():
        return

    if exit_code == config.EXIT_CONFIG_ERROR:
        state.disabled = True
        state.next_restart_monotonic = 0.0
        logger.error(
            "Configuration error in this service; it will NOT be "
            "restarted. Fix .env and restart main.py."
        )
        return

    # If it had run for several minutes, treat this as a fresh failure.
    if runtime >= STABLE_RESET_SECONDS:
        _reset_backoff(
            state
        )

    schedule_restart(
        state
    )


def _restart_if_due(
    state: ProcessState,
    now: float,
) -> None:
    if shutdown_event.is_set():
        return

    if state.disabled:
        return

    if state.is_running():
        return

    if state.next_restart_monotonic <= 0:
        return

    if now < state.next_restart_monotonic:
        return

    start_process(
        state,
        is_restart=True,
    )


def health_check(
    states: list[ProcessState],
) -> None:
    now = time.monotonic()

    for state in states:
        try:
            if state.is_running():
                _check_stable_runtime(
                    state,
                    now,
                )

            else:
                _handle_dead_process(
                    state,
                    now,
                )

                _restart_if_due(
                    state,
                    now,
                )

        except Exception:
            process_logger(
                state.name
            ).exception(
                "Health check failed"
            )


# ---------------------------------------------------------------------------
# Shutdown
# ---------------------------------------------------------------------------

def _signal_handler(
    signum: int,
    frame: object,
) -> None:
    del frame

    if shutdown_event.is_set():
        return

    supervisor_logger.info(
        "Received signal %s; shutting down",
        signum,
    )

    shutdown_event.set()


def install_signal_handlers() -> None:
    signal.signal(
        signal.SIGINT,
        _signal_handler,
    )

    signal.signal(
        signal.SIGTERM,
        _signal_handler,
    )


def terminate_children(
    states: list[ProcessState],
) -> None:
    supervisor_logger.info(
        "Stopping child processes"
    )

    # ---------------------------------------------------------------
    # Phase 1: terminate everyone still alive
    # ---------------------------------------------------------------

    for state in states:
        process = state.process

        if (
            process is None
            or process.poll() is not None
        ):
            continue

        state.stopping = True

        logger = process_logger(
            state.name
        )

        try:
            logger.info(
                "Sending terminate to pid=%d",
                process.pid,
            )

            process.terminate()

        except OSError:
            logger.exception(
                "Failed to terminate pid=%d",
                process.pid,
            )

    # ---------------------------------------------------------------
    # Phase 2: wait for graceful exit
    # ---------------------------------------------------------------

    deadline = (
        time.monotonic()
        + SHUTDOWN_GRACE_SECONDS
    )

    while (
        time.monotonic() < deadline
    ):
        alive = [
            state
            for state in states
            if (
                state.process is not None
                and state.process.poll()
                is None
            )
        ]

        if not alive:
            break

        time.sleep(
            0.2
        )

    # ---------------------------------------------------------------
    # Phase 3: kill only stuck children
    # ---------------------------------------------------------------

    for state in states:
        process = state.process

        if (
            process is None
            or process.poll() is not None
        ):
            continue

        logger = process_logger(
            state.name
        )

        try:
            logger.warning(
                (
                    "Process pid=%d did not stop "
                    "within %.1fs; killing"
                ),
                process.pid,
                SHUTDOWN_GRACE_SECONDS,
            )

            process.kill()

        except OSError:
            logger.exception(
                "Failed to kill pid=%d",
                process.pid,
            )

    # ---------------------------------------------------------------
    # Phase 4: reap every child
    # ---------------------------------------------------------------

    for state in states:
        process = state.process

        if process is None:
            continue

        logger = process_logger(
            state.name
        )

        try:
            exit_code = process.wait(
                timeout=5
            )

            logger.info(
                (
                    "Process pid=%d stopped "
                    "with exit_code=%s"
                ),
                process.pid,
                exit_code,
            )

        except subprocess.TimeoutExpired:
            logger.error(
                (
                    "Process pid=%d could not "
                    "be reaped after kill"
                ),
                process.pid,
            )

        except OSError:
            logger.exception(
                "Failed while waiting for child"
            )

        finally:
            state.process = None


# ---------------------------------------------------------------------------
# State construction
# ---------------------------------------------------------------------------

def enabled_process_scripts() -> dict[str, str]:
    """Services that make sense for the current configuration.

    A scraper without configured URLs is skipped with a warning instead of
    being started into a crash/restart loop.
    """
    scripts = dict(PROCESS_SCRIPTS)

    if not config.AUKRO_URLS:
        supervisor_logger.warning(
            "AUKRO_URLS is empty; Aukro scraper is not started"
        )
        scripts.pop("scraper_aukro", None)

    if not config.BAZOS_URLS:
        supervisor_logger.warning(
            "BAZOS_URLS is empty; Bazos scraper is not started"
        )
        scripts.pop("scraper_bazos", None)

    if not getattr(config, "SBAZAR_URLS", None):
        # Optional third site: no warning, most setups do not use it.
        scripts.pop("scraper_sbazar", None)

    if not getattr(config, "MARKET_BUILDER_ENABLED", True):
        scripts.pop("market_builder", None)

    return scripts


def validate_startup_config() -> None:
    """Fail fast with a readable message instead of child crash loops."""
    config.require_telegram_config()

    if (
        not config.AUKRO_URLS
        and not config.BAZOS_URLS
        and not getattr(config, "SBAZAR_URLS", None)
    ):
        raise config.ConfigError(
            "None of AUKRO_URLS, BAZOS_URLS, SBAZAR_URLS is configured in .env"
        )


def build_process_states() -> list[ProcessState]:
    return [
        ProcessState(
            name=name,
            script_path=(
                BASE_DIR / filename
            ),
        )
        for name, filename
        in enabled_process_scripts().items()
    ]


# ---------------------------------------------------------------------------
# Supervisor
# ---------------------------------------------------------------------------

def start_all(
    states: list[ProcessState],
) -> None:
    for state in states:
        try:
            start_process(
                state
            )

        except Exception:
            # Failure of one child must not stop startup of the others.
            process_logger(
                state.name
            ).exception(
                "Unexpected startup failure"
            )

            schedule_restart(
                state
            )


def supervisor_loop(
    states: list[ProcessState],
) -> None:
    while not shutdown_event.is_set():
        health_check(
            states
        )

        if states and all(state.disabled for state in states):
            supervisor_logger.error(
                "All services are disabled by configuration errors; "
                "stopping supervisor"
            )
            shutdown_event.set()
            break

        shutdown_event.wait(
            HEALTH_CHECK_INTERVAL
        )


def main() -> None:
    configure_logging()

    supervisor_logger.info(
        "Market arbitrage supervisor starting"
    )

    install_signal_handlers()

    try:
        validate_startup_config()
    except config.ConfigError as exc:
        supervisor_logger.error(
            "Configuration error: %s", exc
        )
        sys.exit(config.EXIT_CONFIG_ERROR)

    try:
        database.init_db()

    except Exception:
        supervisor_logger.exception(
            "Database initialization failed"
        )

        raise

    states = build_process_states()

    start_all(
        states
    )

    try:
        supervisor_loop(
            states
        )

    except KeyboardInterrupt:
        # Normally SIGINT handler already sets the event, but this keeps
        # shutdown correct on platforms/interpreters where it propagates.
        supervisor_logger.info(
            "KeyboardInterrupt received"
        )

        shutdown_event.set()

    except Exception:
        supervisor_logger.exception(
            "Supervisor loop failed"
        )

        shutdown_event.set()

        raise

    finally:
        terminate_children(
            states
        )

        supervisor_logger.info(
            "Supervisor stopped"
        )


if __name__ == "__main__":
    main()