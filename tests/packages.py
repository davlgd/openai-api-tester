"""Build, install and launch each artifact outside the source checkout."""

from contextlib import contextmanager
import os
from pathlib import Path
import platform
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ["/template/" + name + "-request" for name in ("get", "post", "id")]
ASSETS += ["/static/" + p.relative_to(ROOT / "src/static").as_posix()
           for p in (ROOT / "src/static").rglob("*") if p.is_file()]
URL = build_opener(ProxyHandler({}))


@contextmanager
def launcher(command, cwd, port):
    env = {**os.environ, "OAT_LOCAL_PORT": str(port), "ALLOWED_HOSTS": "127.0.0.1"}
    for key in ("PYTHONPATH", "VIRTUAL_ENV", "CLIENT_CERT_PATH", "CLIENT_KEY_PATH"):
        env.pop(key, None)
    with subprocess.Popen(command, cwd=cwd, env=env, start_new_session=os.name != "nt") as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(child.pid)], check=False)
                else:
                    os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    child.kill()


def check(label, command, folder):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with launcher(command, folder, port) as child:
        deadline = time.monotonic() + 60
        while child.poll() is None and time.monotonic() < deadline:
            try:
                with URL.open(base + "/", timeout=2) as page:
                    html = page.read().decode()
                    assert "OpenAI API Tester" in html
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError(f"{label} failed to launch")
        references = re.findall(r'(?:src|href|data-template)="(/[^"]+)"', html)
        assert any(p.startswith("/static/") for p in references)
        paths = set(ASSETS).union(references)
        for path in sorted(paths):
            with URL.open(base + path, timeout=5) as response:
                assert response.status == 200 and response.read(), path
        print(f"PASS {label} · home and {len(paths)} referenced paths", flush=True)


def exercise(directory):
    wheel, = directory.glob("*.whl")
    source, = directory.glob("*.tar.gz")
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        for label, pkg in [("wheel", wheel), ("source", source)]:
            venv = folder / label
            subprocess.run(["uv", "venv", "--python", sys.executable, venv], cwd=folder, check=True)
            scripts = venv / ("Scripts" if os.name == "nt" else "bin")
            suffix = ".exe" if os.name == "nt" else ""
            python = scripts / ("python" + suffix)
            subprocess.run(["uv", "pip", "install", "--python", python, pkg], cwd=folder, check=True)
            check(label, [scripts / ("openai-api-tester" + suffix)], folder)
        check("one-shot", ["uvx", "--python", sys.executable, "--from", wheel.as_uri(),
                           "openai-api-tester"], folder)
        check("checkout launcher", ["uv", "run", "--project", ROOT, "--locked",
                                    "openai-api-tester"], folder)
        check("development", ["uv", "run", "--project", ROOT, "--locked", ROOT / "dev.py"], folder)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run this test without -O")
    print(platform.system(), platform.machine(), platform.python_version(), flush=True)
    if len(sys.argv) == 2:
        exercise(Path(sys.argv[1]).resolve())
    else:
        with tempfile.TemporaryDirectory() as dest:
            subprocess.run(["uv", "build", "--out-dir", dest], cwd=ROOT, check=True)
            exercise(Path(dest))
