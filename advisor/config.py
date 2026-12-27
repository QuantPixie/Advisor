"""Deployment configuration, read once from the environment.

Anything a user tunes while the service runs (keys, alert rules, channels) lives in
``settings.py`` instead; this module only holds what is fixed for the process lifetime.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from dotenv import load_dotenv

DEMO_DIR = "demo"  # the demo's own directory, inside the configured one
PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent / "web"


# The loopback address of each family, and the addresses that, listened on, make it answer.
LOOPBACK = {"127.0.0.1": {"127.0.0.1", "localhost", "0.0.0.0"}, "::1": {"::1", "::"}}


def _origin(host: str, port: int) -> str:
    return f"http://{f'[{host}]' if ':' in host else host}:{port}"


def _on(variable: str) -> bool:
    return os.environ.get(variable, "0").strip().lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class Config:
    host: str  # as ``ADVISOR_HOST`` gives it: one address, or several separated by commas
    port: int
    data_dir: Path
    password: str
    public_url: str
    demo: bool
    # The demo answers from fixed samples and asks no model, unless ADVISOR_DEMO_MODELS=1 says it may.
    sample_answers: bool = False
    backup_dir: Path | None = None  # where the daily snapshots arrive, watched for the day they stop
    desktop: bool = False  # run by the desktop app, which installs its own tools and has no terminal

    @property
    def hosts(self) -> tuple[str, ...]:
        """Every address the dashboard answers on, and it answers nowhere else."""
        listed = dict.fromkeys(part.strip() for part in self.host.split(","))
        return tuple(host for host in listed if host) or ("127.0.0.1",)

    @property
    def local_url(self) -> str:
        """Where a program on this machine reaches the service, as Claude Code does for a tool of ours."""
        for loopback, listened in LOOPBACK.items():
            if listened & set(self.hosts):
                return _origin(loopback, self.port)
        return _origin(self.hosts[0], self.port)

    @classmethod
    def from_env(cls) -> Config:
        load_dotenv(PROJECT_ROOT / ".env")
        host = os.environ.get("ADVISOR_HOST", "127.0.0.1").strip() or "127.0.0.1"
        port = int(os.environ.get("ADVISOR_PORT", "8600") or 8600)
        data_dir = Path(os.environ.get("ADVISOR_DATA_DIR", "") or PROJECT_ROOT / "data")
        public_url = os.environ.get("ADVISOR_PUBLIC_URL", "").strip().rstrip("/")
        backup_dir = os.environ.get("ADVISOR_BACKUP_DIR", "").strip()
        demo = _on("ADVISOR_DEMO")
        if demo:  # its own database, sign-ins and no backups: nothing real is read, changed or added to
            data_dir, backup_dir = data_dir / DEMO_DIR, ""
        config = cls(
            host=host,
            port=port,
            data_dir=data_dir.expanduser().resolve(),
            password=os.environ.get("ADVISOR_PASSWORD", "").strip(),
            public_url=public_url,
            demo=demo,
            sample_answers=demo and not _on("ADVISOR_DEMO_MODELS"),
            backup_dir=Path(backup_dir).expanduser() if backup_dir else None,
        )
        # Alert links point at the first address listed: put the one other devices can reach first.
        return config if public_url else replace(config, public_url=_origin(config.hosts[0], port))
