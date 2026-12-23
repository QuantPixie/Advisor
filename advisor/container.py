"""Image entry point. A published container port always requires a fixed password."""

import os

from .__main__ import configure_logging, listen_and_serve
from .access import MIN_PASSWORD_CHARS
from .config import Config


def main() -> None:
    configure_logging()
    config = Config.from_env()
    os.environ.pop("ADVISOR_PASSWORD", None)
    if len(config.password) < MIN_PASSWORD_CHARS:
        raise SystemExit(f"Set ADVISOR_PASSWORD to at least {MIN_PASSWORD_CHARS} characters.")
    listen_and_serve(config)


if __name__ == "__main__":
    main()
