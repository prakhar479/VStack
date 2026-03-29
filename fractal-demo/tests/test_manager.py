import subprocess
import sys

import pytest

import manager as manager_mod
from manager import ComposeCommandError, ManagerError, SystemManager


class DummyProcess:
    def __init__(self, pid: int = 1001, return_code: int | None = None) -> None:
        self.pid = pid
        self._return_code = return_code
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._return_code

    def terminate(self) -> None:
        self.terminated = True
        self._return_code = 0

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self._return_code is None:
            self._return_code = 0
        return self._return_code

    def kill(self) -> None:
        self.killed = True
        self._return_code = -9


class DummyResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


def test_start_python_stack_builds_expected_commands(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    commands: list[list[str]] = []

    def fake_popen(command, cwd, env, stdout, stderr, text):
        del cwd, env, stdout, stderr, text
        commands.append(list(command))
        return DummyProcess(pid=2000 + len(commands))

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(SystemManager, "wait_ready", lambda self, components, timeout_s: True)

    manager = SystemManager(project_dir=tmp_path)
    pids = manager.start_python_stack(wait_ready=True)

    assert set(pids) == {"metadata", "dashboard", "meta_engine"}
    assert commands[0][:3] == [sys.executable, "-m", "uvicorn"]
    assert commands[1][:3] == [sys.executable, "-m", "uvicorn"]
    assert commands[2] == [sys.executable, "-m", "meta_engine.main"]

    manager.stop_python_stack()


def test_wait_ready_uses_health_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    def fake_popen(command, cwd, env, stdout, stderr, text):
        del command, cwd, env, stdout, stderr, text
        return DummyProcess(pid=3001)

    seen_headers: list[dict[str, str]] = []

    def fake_get(url: str, headers: dict[str, str], timeout: float):
        del url, timeout
        seen_headers.append(headers)
        return DummyResponse(status_code=200)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(manager_mod.httpx, "get", fake_get)

    manager = SystemManager(project_dir=tmp_path, base_env={"FRACTAL_TOKEN": "unit-token"})
    manager.start_metadata()

    assert manager.wait_ready(components=("metadata",), timeout_s=1.0, poll_interval_s=0.01)
    assert seen_headers[-1] == {"X-Fractal-Token": "unit-token"}

    manager.stop_python_stack()


def test_wait_ready_times_out(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    def fake_popen(command, cwd, env, stdout, stderr, text):
        del command, cwd, env, stdout, stderr, text
        return DummyProcess(pid=3002)

    def fake_get(url: str, headers: dict[str, str], timeout: float):
        del url, headers, timeout
        raise RuntimeError("connection refused")

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(manager_mod.httpx, "get", fake_get)

    manager = SystemManager(project_dir=tmp_path)
    manager.start_metadata()

    with pytest.raises(ManagerError):
        manager.wait_ready(components=("metadata",), timeout_s=0.05, poll_interval_s=0.01)

    manager.stop_python_stack()


def test_compose_commands(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    invocations: list[list[str]] = []

    def fake_run(command, cwd, env, capture_output, text, check):
        del cwd, env, capture_output, text, check
        invocations.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    manager = SystemManager(project_dir=tmp_path)
    manager.compose_up(services=("edge-a",), detached=True, build=True)
    manager.compose_down(remove_volumes=True, remove_orphans=True)

    assert invocations[0] == [
        "docker",
        "compose",
        "-f",
        "docker-compose.yml",
        "up",
        "-d",
        "--build",
        "edge-a",
    ]
    assert invocations[1] == [
        "docker",
        "compose",
        "-f",
        "docker-compose.yml",
        "down",
        "-v",
        "--remove-orphans",
    ]


def test_compose_command_error(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    def fake_run(command, cwd, env, capture_output, text, check):
        del cwd, env, capture_output, text, check
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="compose failed")

    monkeypatch.setattr(subprocess, "run", fake_run)

    manager = SystemManager(project_dir=tmp_path)

    with pytest.raises(ComposeCommandError):
        manager.compose_up()
