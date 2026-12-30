"""Build, install and launch each artifact outside the source checkout."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import re
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ["/template/" + name + "-request" for name in ("get", "post", "id")]
ASSETS += ["/static/" + p.relative_to(ROOT / "src/static").as_posix()
           for p in (ROOT / "src/static").rglob("*") if p.is_file()]
URL = build_opener(ProxyHandler({}))


@contextmanager
def launcher(command, cwd, port, local):
    hosts = "tester.example.org" if local else "127.0.0.1,tester.example.org"
    env = {**os.environ, "OAT_LOCAL_PORT": str(port), "ALLOWED_HOSTS": hosts}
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


def check(label, command, folder, *, local=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    if local:
        command = [*command, "web", "--local", "--port", str(port)]
    with launcher(command, folder, port, local) as child:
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
        # Send only to loopback. The ordinary launcher accepts the configured
        # host, while local capture must ignore deployment aliases.
        for host, expected in [("tester.example.org", 400 if local else 200), ("unlisted.invalid", 400)]:
            request = Request(base + "/", headers={"Host": host, "X-Forwarded-Host": "127.0.0.1"})
            try:
                with URL.open(request, timeout=5) as response:
                    assert response.status == expected, (label, host, response.status)
            except HTTPError as exc:
                with exc:
                    assert exc.code == expected, (label, host, exc.code)
        references = re.findall(r'(?:src|href|data-template)="(/[^"]+)"', html)
        assert any(p.startswith("/static/") for p in references)
        paths = set(ASSETS).union(references)
        for path in sorted(paths):
            with URL.open(base + path, timeout=5) as response:
                assert response.status == 200 and response.read(), path
        if local:
            assert "start_capture" in html
            request = Request(base + "/capture", data=b'{"example":"collision"}',
                              headers={"Origin": base, "HX-Request": "true", "Content-Type": "application/json"})
            with URL.open(request, timeout=5) as response:
                sample = json.load(response)
            assert sample["report"]["finding"]["rule"] == "index.collision"
            assert sample["report"]["finding"]["at"]["event"] == 4
            assert sample["share"]["case"]["expect"]["previous"] == 3
        else:
            assert "start_capture" not in html
        print(f"PASS {label} · home and {len(paths)} referenced paths", flush=True)


def offline(label, command, folder, python):
    """Use actual installed entry points with an audit hook that forbids sockets."""
    guard = folder / "offline"
    guard.mkdir(exist_ok=True)
    (guard / "sitecustomize.py").write_text(
        "import os, sys\n"
        "def guard(event, args):\n"
        "    if event.startswith('socket.'):\n"
        "        os.write(2, ('Offline check blocked ' + event).encode('ascii', 'replace'))\n"
        "        os._exit(79)\n"
        "sys.addaudithook(guard)\n"
        "open(os.environ['OAT_AUDIT'], 'w').close()\n"
    )
    marker = guard / "checked"
    env = {**os.environ, "PYTHONPATH": str(guard), "OAT_AUDIT": str(marker)}

    def run(*args, expected=0, data=b"", executable=command):
        marker.unlink(missing_ok=True)
        result = subprocess.run([*executable, *args], input=data, capture_output=True,
                                env=env, cwd=folder, timeout=15)
        assert marker.exists(), "missing socket guard"
        assert result.returncode == expected, (result.returncode, args, result.stderr[:160], result.stdout[:160])
        assert not result.stderr, result.stderr[:160]
        return result.stdout

    raw = folder / (label + ".sse")
    case = folder / (label + ".json")
    for example, code in [("control", 0), ("cut", 3), ("collision", 1)]:
        data = run("sample", example)
        raw.write_bytes(data)
        flags = ["--json", "--at", "client-input"]
        result = run("inspect", str(raw), *flags, expected=code)
        assert result == run("inspect", "-", *flags, expected=code, data=data)
        assert json.loads(result)["outcome"] == {0: "pass", 3: "inconclusive", 1: "fail"}[code]
    text = run("inspect", str(raw), "--at", "client-input", "--case-out", str(case), expected=1)
    assert b"event 4" in text and b"event 3" in text
    shared = folder / (label + "-shared")
    preview = json.loads(run("report", str(raw), "--json", "--save", str(shared), expected=1))
    assert preview["markdown"].encode() == (shared / "report.md").read_bytes()
    assert preview["case"] == json.loads((shared / "case.json").read_bytes())
    control = run("sample", "control")
    difference = json.loads(run("compare", "-", str(raw), "--json", expected=1, data=control))
    assert difference["first_difference"]["kind"] == "index.collision"
    assert difference["first_difference"]["right"]["event"] == 4
    chat = run("sample", "chat")
    flags = ("--json", "--profile", "chat-sse/1")
    assert json.loads(run("rules", *flags))["ruleset"] == "chat/1"
    assert json.loads(run("inspect", "-", *flags, data=chat))["outcome"] == "pass"
    assert b"unsupported" in run("inspect", "-", "--json", expected=4, data=chat)
    raw.write_bytes(chat)
    assert json.loads(run("compare", str(raw), "-", *flags, data=chat))["wire"] == "equal"
    demo = ROOT / "examples/verify"
    expected = demo / "expected.json"
    assert json.loads(run("replay", str(demo / "archive.json"), "--json"))["outcome"] == "pass"
    for variant, code in [("collision", 1), ("lost", 1), ("swapped", 1), ("cut", 3), ("fixed", 0)]:
        candidate = subprocess.check_output([sys.executable, demo / "convert.py", variant],
                                            env=env, cwd=folder, timeout=15)
        result = run("verify", "-", "--expect", str(expected), "--json", data=candidate, expected=code)
        raw.write_bytes(candidate)
        assert result == run("verify", str(raw), "--expect", str(expected), "--json", expected=code)
        assert json.loads(result)["inspection"]["capture"]["point"] == "unknown"
        located = run("verify", str(raw), "--expect", str(expected), "--at", "gateway-output",
                      "--json", expected=code)
        assert json.loads(located)["inspection"]["capture"]["point"] == "gateway-output"
        assert json.loads(result)["outcome"] == {0: "pass", 1: "fail", 3: "inconclusive"}[code]
    options = ["live", "--target", "https://service.invalid/v1", "--scenario", "models", "--json"]
    assert json.loads(run(*options))["mode"] == "preview"
    observed = folder / (label + ".run")
    zero = json.loads(run(*options, "--requests", "0", "--execute", "--save-private", str(observed),
                          expected=3))
    assert zero["attempts"] == []
    assert json.loads(run(*options, "--bytes", "0", "--execute", expected=3))["stop"] == "byte_budget"
    assert zero == json.loads(run("inspect-run", str(observed), "--json", expected=3))
    session = ROOT / "examples/session"
    timeline = folder / (label + ".html")
    result = run("session", str(session / "fixed.json"), "--json", "--timeline", str(timeline))
    assert json.loads(result)["operations"][0]["repeated_delivery"]
    assert 'id="event-13"' in timeline.read_text(encoding="utf-8")
    for name, code in [("lost", 1), ("fixed", 0)]:
        candidate = (session / (name + ".json")).read_bytes()
        destination = folder / (label + "-" + name + ".html")
        reply = run("verify-session", "-", "--expect", str(session / "expected.json"),
                    "--timeline", str(destination), "--json", data=candidate, expected=code)
        check = json.loads(reply)
        assert check["outcome"] == ("fail" if code else "pass")
        view = destination.read_text(encoding="utf-8")
        assert "analyzer " + check["analyzer"] in view
        assert "Session evidence · " + check["outcome"] in view
        if code:
            assert check["finding"]["event"] == 13 and check["finding"]["previous"] == 12
            assert 'First conflict <a href="#event-13">#13</a> · earlier <a href="#event-12">#12</a>' in view
    marker.unlink(missing_ok=True)
    scored = subprocess.run([python, ROOT / "tests" / "qualification.py", "--installed", "--repeat", "1"],
                            cwd=folder, env=env, capture_output=True, timeout=60)
    assert scored.returncode == 0, (label, scored.returncode, scored.stderr[:160])
    assert marker.exists() and not scored.stderr
    scores = json.loads(scored.stdout)
    assert scores["qualified"] and scores["analyzer"] == "0.9.0"
    assert scores["observed"]["failure"] == {"fail": 15}
    print(f"PASS {label} · full qualification with sockets blocked", flush=True)
    for name, code, events in [("occupied-slot-failure", 1, 13), ("parallel", 0, 13),
                               ("occupied-slot-uncertain", 3, 4)]:
        fixture = ROOT / "examples/qualification" / (name + ".json")
        dest = folder / (label + "-" + name + ".sse")
        run(fixture, dest, executable=[python, ROOT / "examples/encode_frames.py"])
        report = json.loads(run("inspect", dest, "--at", "gateway-output", "--json", expected=code))
        assert report["events"] == events and report["capture"]["point"] == "gateway-output"
        if code == 1:
            assert report["finding"]["rule"] == "index.collision"
            assert report["finding"]["at"]["event"] == 4 and report["finding"]["previous"]["event"] == 3
        if code == 3:
            assert "unknown_boundary" in report["gaps"] and not report["finding"]
    print(f"PASS {label} · contributor guide with sockets blocked", flush=True)
    raw.unlink()
    assert json.loads(run("replay", str(shared / "case.json"), "--json"))["outcome"] == "pass"
    assert b"index.collision" in run("rules", "index.collision")
    assert b"unsupported" in run("rules", "unknown", "--json", expected=4)
    assert b'"error"' in run("inspect", "-", "--json", expected=2, data=b"data: {\n\n")
    assert json.loads(run("replay", str(case), "--json"))["outcome"] == "pass"
    if os.name != "nt":
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        with os.fdopen(write_fd, "wb") as stream:
            broken = subprocess.run([*command, "rules"], stdout=stream, stderr=subprocess.PIPE,
                                    env=env, cwd=folder, timeout=15)
            assert broken.returncode == 2 and not broken.stderr
    print(f"PASS {label} · offline commands with sockets blocked", flush=True)


def check_sources(source):
    """The unpacked distribution must contain the same examples as the checkout."""
    extensions = {".py", ".md", ".json", ".mjs", ".sse"}
    paths = [p for d in ("examples", "docs", "tests") for p in (ROOT / d).rglob("*")
             if p.is_file() and p.suffix in extensions]
    with tarfile.open(source, "r:gz") as archive:
        for path in paths:
            name = path.relative_to(ROOT).as_posix()
            member = archive.getmember(source.name.removesuffix(".tar.gz") + "/" + name)
            assert member.isfile(), name
            with archive.extractfile(member) as saved:
                assert saved.read() == path.read_bytes(), name
    print(f"PASS source · {len(paths)} matching examples, guides, schemas and tests", flush=True)


def exercise(directory):
    wheel, = directory.glob("*.whl")
    source, = directory.glob("*.tar.gz")
    check_sources(source)
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        for label, pkg in [("wheel", wheel), ("source", source)]:
            venv = folder / label
            subprocess.run(["uv", "venv", "--python", sys.executable, venv], cwd=folder, check=True)
            scripts = venv / ("Scripts" if os.name == "nt" else "bin")
            suffix = ".exe" if os.name == "nt" else ""
            python = scripts / ("python" + suffix)
            subprocess.run(["uv", "pip", "install", "--python", python, pkg], cwd=folder, check=True)
            command = [scripts / ("openai-api-tester" + suffix)]
            offline(label, command, folder, python)
            check(label, command, folder)
            check(label + " local capture", command, folder, local=True)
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
