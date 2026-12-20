"""Sign and publish one verified projection from stdin. No dashboard or database access."""

import argparse
import base64
import json
import os
import stat
import sys
import time
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from public_research.projection import valid

URL = "https://quantpixie.com/_publish/research"


def deliver(client: httpx.Client, key: Ed25519PrivateKey, data: dict) -> None:
    if not valid(data, int(time.time())):
        raise ValueError("invalid research projection")
    body = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("ascii")
    if len(body) > 16384:
        raise ValueError("unexpected snapshot size")
    signature = base64.b64encode(key.sign(body)).decode("ascii")
    response = client.put(
        URL, content=body, headers={"X-Demo-Signature": signature, "Content-Type": "application/json"}
    )
    if response.status_code != 204:
        raise RuntimeError("publication refused")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    key_file = args.state / "publish.key"
    info = key_file.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("a private signing key is required")
    key = Ed25519PrivateKey.from_private_bytes(key_file.read_bytes())
    if (args.state / "PAUSE").exists():
        data = {"v": 1, "asof": int(time.time()), "stocks": []}
    else:
        raw = sys.stdin.buffer.read(16385)
        if len(raw) > 16384:
            raise ValueError("unexpected input size")
        data = json.loads(raw)
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=12) as client:
        deliver(client, key, data)
    print("Published", len(data["stocks"]), "research cards")


if __name__ == "__main__":
    main()
