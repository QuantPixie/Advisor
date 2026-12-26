"""Private llama.cpp process shared by the two isolated, offline Qwen4 workers.

Each worker starts its own process and Unix socket. They share only read-only
runtime files and weights. The reviewer always uses a single inference slot.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

WEIGHTS = "Qwen4-35B-A3B-Q4_K_M"
RUNTIME = ("llama-b13699", "cudart-llama-b13699-bin-ubuntu-cuda-12.8-x64")


class LocalQwen:
    def __init__(self, model: Path, *, device: str = "cuda", slots: int = 1, reserve: int = 1536):
        if device not in {"cpu", "cuda"} or not 1 <= slots <= 8 or reserve < 1536:
            raise ValueError("invalid Qwen4 runtime parameters")
        self.device, self.slots, self.reserve = device, slots, reserve
        root = model.resolve()
        run = [root / "run" / name for name in (RUNTIME if device == "cuda" else RUNTIME[:1])]
        self.bin = run[0] / "llama-server"
        self.libs = os.pathsep.join(map(str, run))
        parts = [root / "model" / f"{WEIGHTS}-{i:05d}-of-00003.gguf" for i in range(1, 4)]
        self.weights = parts[0]
        # The server is a small program around the libraries beside it. A review decision
        # belongs to all of them, to the weights and to how they are run.
        libraries = [sorted(folder.glob("*")) for folder in run]
        identity = []
        for path in [self.bin, *parts, *(f for files in libraries for f in files)]:
            if not all(libraries) or not path.is_file() or not path.stat().st_size:
                raise ValueError("missing local Qwen4 runtime or weights")
            info = path.stat()
            identity.append((str(path.relative_to(root)), info.st_size, info.st_mtime_ns))
        self.identity = identity

    def _options(self) -> list[str]:
        options = (
            f"-c {4096 * self.slots} -np {self.slots} -ub 1024 -b 2048 "
            "--load-mode dio --cache-ram 0 --jinja --no-ui -t 12"
        )
        return [
            *options.split(),
            *(("--fit", "on", "--fit-target", str(self.reserve)) if self.device == "cuda" else ("-ngl", "0")),
        ]

    @contextmanager
    def server(self):
        with tempfile.TemporaryDirectory() as work:
            sock = Path(work) / "qwen.sock"
            args = [str(self.bin), "-m", str(self.weights), "--host", str(sock), *self._options()]
            # No inherited dashboard environment, network endpoint or prompt logs.
            env = {"LD_LIBRARY_PATH": self.libs, "HOME": work, "PATH": "/usr/bin:/usr/sbin"}
            if "CUDA_VISIBLE_DEVICES" in os.environ:
                env["CUDA_VISIBLE_DEVICES"] = os.environ["CUDA_VISIBLE_DEVICES"]
            with subprocess.Popen(
                args,
                env=env,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as child:
                try:
                    with httpx.Client(
                        base_url="http://localhost",
                        transport=httpx.HTTPTransport(uds=str(sock)),
                        trust_env=False,
                        timeout=180,
                    ) as client:
                        deadline = time.monotonic() + 180
                        while time.monotonic() < deadline:
                            if child.poll() is not None:
                                raise RuntimeError("Qwen4 exited during startup")
                            try:
                                if sock.is_socket() and client.get("/health", timeout=2).status_code == 200:
                                    break
                            except httpx.TransportError:
                                pass
                            time.sleep(0.2)
                        else:
                            raise TimeoutError("Qwen4 startup timed out")
                        yield client
                finally:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
