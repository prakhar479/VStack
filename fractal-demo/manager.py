from __future__ import annotations

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import httpx

LOCAL_START_ORDER = ("metadata", "dashboard", "meta_engine")
LOCAL_STOP_ORDER = tuple(reversed(LOCAL_START_ORDER))

COMPOSE_HEALTH_ENDPOINTS: dict[str, str] = {
    "metadata": "http://127.0.0.1:8000/health",
    "dashboard": "http://127.0.0.1:9000/state",
    "edge-a": "http://127.0.0.1:8081/health",
    "edge-b": "http://127.0.0.1:8082/health",
    "edge-c": "http://127.0.0.1:8083/health",
    "edge-d": "http://127.0.0.1:8084/health",
}


class ManagerError(RuntimeError):
    """Base error for system orchestration operations."""


class ComponentStartError(ManagerError):
    """Raised when a managed component fails to start."""


class ComposeCommandError(ManagerError):
    """Raised when a docker compose command fails."""


@dataclass
class ManagedProcess:
    name: str
    process: subprocess.Popen[str]
    command: list[str]
    env: dict[str, str]
    health_url: str | None
    started_at: float


class SystemManager:
    """Manage local Python services and docker compose stack for FRACTAL demo."""

    def __init__(
        self,
        project_dir: str | os.PathLike[str] | None = None,
        compose_file: str = "docker-compose.yml",
        base_env: Mapping[str, str] | None = None,
        python_executable: str | None = None,
    ) -> None:
        default_dir = Path(__file__).resolve().parent
        self.project_dir = Path(project_dir) if project_dir is not None else default_dir
        self.compose_file = compose_file
        self.python_executable = python_executable or sys.executable
        self._base_env = dict(base_env or {})
        self._local_processes: dict[str, ManagedProcess] = {}

    def _default_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.setdefault("FRACTAL_TOKEN", "change-me")
        env.setdefault("DB_PATH", str(self.project_dir / "fractal.db"))
        env.setdefault("METADATA_URL", "http://127.0.0.1:8000")
        env.setdefault("DASHBOARD_URL", "http://127.0.0.1:9000")
        env.setdefault("NODE_URL", "http://127.0.0.1:8081")
        env.update(self._base_env)

        db_path = Path(env["DB_PATH"]).expanduser().resolve()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        env["DB_PATH"] = str(db_path)
        return env

    def _build_env(self, overrides: Mapping[str, str] | None = None) -> dict[str, str]:
        env = self._default_env()
        if overrides:
            env.update({k: str(v) for k, v in overrides.items()})
        return env

    @staticmethod
    def _normalize_host(host: str) -> str:
        if host in {"0.0.0.0", "::"}:
            return "127.0.0.1"
        return host

    @staticmethod
    def _auth_headers(env: Mapping[str, str]) -> dict[str, str]:
        token = env.get("FRACTAL_TOKEN", "")
        if not token:
            return {}
        return {"X-Fractal-Token": token}

    def _spawn_local(
        self,
        name: str,
        command: list[str],
        env: dict[str, str],
        health_url: str | None,
        restart: bool,
    ) -> int:
        if name in self._local_processes and self.is_running(name):
            if not restart:
                return int(self._local_processes[name].process.pid)
            self.stop_component(name)

        process = subprocess.Popen(
            command,
            cwd=str(self.project_dir),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )

        time.sleep(0.1)
        return_code = process.poll()
        if return_code is not None:
            raise ComponentStartError(f"{name} exited immediately with code {return_code}")

        self._local_processes[name] = ManagedProcess(
            name=name,
            process=process,
            command=command,
            env=env,
            health_url=health_url,
            started_at=time.time(),
        )
        return int(process.pid)

    def start_metadata(
        self,
        host: str = "127.0.0.1",
        port: int = 8000,
        env_overrides: Mapping[str, str] | None = None,
        restart: bool = False,
    ) -> int:
        public_host = self._normalize_host(host)
        metadata_url = f"http://{public_host}:{port}"

        overrides = dict(env_overrides or {})
        overrides["METADATA_URL"] = metadata_url
        env = self._build_env(overrides)

        command = [
            self.python_executable,
            "-m",
            "uvicorn",
            "metadata.main:app",
            "--host",
            host,
            "--port",
            str(port),
        ]
        return self._spawn_local(
            "metadata",
            command,
            env,
            f"{metadata_url}/health",
            restart,
        )

    def start_dashboard(
        self,
        host: str = "127.0.0.1",
        port: int = 9000,
        env_overrides: Mapping[str, str] | None = None,
        restart: bool = False,
    ) -> int:
        public_host = self._normalize_host(host)
        dashboard_url = f"http://{public_host}:{port}"

        overrides = dict(env_overrides or {})
        overrides["DASHBOARD_URL"] = dashboard_url
        env = self._build_env(overrides)

        command = [
            self.python_executable,
            "-m",
            "uvicorn",
            "dashboard.main:app",
            "--host",
            host,
            "--port",
            str(port),
        ]
        return self._spawn_local(
            "dashboard",
            command,
            env,
            f"{dashboard_url}/state",
            restart,
        )

    def start_meta_engine(
        self,
        metadata_url: str = "http://127.0.0.1:8000",
        dashboard_url: str = "http://127.0.0.1:9000",
        env_overrides: Mapping[str, str] | None = None,
        restart: bool = False,
    ) -> int:
        overrides = dict(env_overrides or {})
        overrides["METADATA_URL"] = metadata_url
        overrides["DASHBOARD_URL"] = dashboard_url
        env = self._build_env(overrides)

        command = [self.python_executable, "-m", "meta_engine.main"]
        return self._spawn_local("meta_engine", command, env, None, restart)

    def start_python_stack(
        self,
        host: str = "127.0.0.1",
        metadata_port: int = 8000,
        dashboard_port: int = 9000,
        wait_ready: bool = True,
        timeout_s: float = 60.0,
        env_overrides: Mapping[str, str] | None = None,
    ) -> dict[str, int]:
        public_host = self._normalize_host(host)
        metadata_url = f"http://{public_host}:{metadata_port}"
        dashboard_url = f"http://{public_host}:{dashboard_port}"

        pids = {
            "metadata": self.start_metadata(
                host=host,
                port=metadata_port,
                env_overrides=env_overrides,
            ),
            "dashboard": self.start_dashboard(
                host=host,
                port=dashboard_port,
                env_overrides=env_overrides,
            ),
            "meta_engine": self.start_meta_engine(
                metadata_url=metadata_url,
                dashboard_url=dashboard_url,
                env_overrides=env_overrides,
            ),
        }

        if wait_ready:
            self.wait_ready(components=("metadata", "dashboard", "meta_engine"), timeout_s=timeout_s)

        return pids

    def is_running(self, component: str) -> bool:
        managed = self._local_processes.get(component)
        if managed is None:
            return False
        return managed.process.poll() is None

    def _stop_managed_process(self, managed: ManagedProcess, timeout_s: float) -> bool:
        process = managed.process
        if process.poll() is not None:
            return False

        process.terminate()
        try:
            process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=timeout_s)
        return True

    def stop_component(self, component: str, timeout_s: float = 10.0) -> bool:
        managed = self._local_processes.pop(component, None)
        if managed is None:
            return False
        return self._stop_managed_process(managed, timeout_s)

    def stop_python_stack(self, timeout_s: float = 10.0) -> None:
        for component in LOCAL_STOP_ORDER:
            if component in self._local_processes:
                self.stop_component(component, timeout_s=timeout_s)

    def restart_component(self, component: str) -> int:
        self.stop_component(component)

        if component == "metadata":
            return self.start_metadata(restart=True)
        if component == "dashboard":
            return self.start_dashboard(restart=True)
        if component == "meta_engine":
            return self.start_meta_engine(restart=True)

        raise ManagerError(f"Unknown component: {component}")

    def _http_ready(self, url: str, env: Mapping[str, str]) -> bool:
        try:
            response = httpx.get(
                url,
                headers=self._auth_headers(env),
                timeout=1.0,
            )
            return 200 <= response.status_code < 400
        except Exception:
            return False

    def _check_component_ready(self, component: str) -> bool:
        if component in self._local_processes:
            managed = self._local_processes[component]
            if managed.process.poll() is not None:
                raise ComponentStartError(f"{component} stopped before becoming ready")
            if managed.health_url is None:
                return True
            return self._http_ready(managed.health_url, managed.env)

        compose_url = COMPOSE_HEALTH_ENDPOINTS.get(component)
        if compose_url is None:
            raise ManagerError(f"Unknown component for readiness check: {component}")
        return self._http_ready(compose_url, self._default_env())

    def wait_ready(
        self,
        components: Iterable[str] | None = None,
        timeout_s: float = 60.0,
        poll_interval_s: float = 0.5,
    ) -> bool:
        target = tuple(components or LOCAL_START_ORDER)
        deadline = time.monotonic() + timeout_s
        last_error: str | None = None

        while time.monotonic() < deadline:
            all_ready = True
            for component in target:
                try:
                    if not self._check_component_ready(component):
                        all_ready = False
                        break
                except ManagerError as exc:
                    all_ready = False
                    last_error = str(exc)
                    break

            if all_ready:
                return True

            time.sleep(poll_interval_s)

        if last_error:
            raise ManagerError(f"Timed out waiting for components ({', '.join(target)}): {last_error}")
        raise ManagerError(f"Timed out waiting for components: {', '.join(target)}")

    def _run_compose_command(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            list(args),
            cwd=str(self.project_dir),
            env=self._default_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            stderr = result.stderr.strip()
            stdout = result.stdout.strip()
            message = stderr or stdout or "compose command failed"
            raise ComposeCommandError(message)
        return result

    def compose_up(
        self,
        services: Iterable[str] | None = None,
        detached: bool = True,
        build: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        command: list[str] = ["docker", "compose", "-f", self.compose_file, "up"]
        if detached:
            command.append("-d")
        if build:
            command.append("--build")
        if services:
            command.extend(list(services))
        return self._run_compose_command(command)

    def compose_down(
        self,
        remove_volumes: bool = False,
        remove_orphans: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        command: list[str] = ["docker", "compose", "-f", self.compose_file, "down"]
        if remove_volumes:
            command.append("-v")
        if remove_orphans:
            command.append("--remove-orphans")
        return self._run_compose_command(command)

    def compose_ps(self) -> str:
        result = self._run_compose_command(["docker", "compose", "-f", self.compose_file, "ps"])
        return result.stdout.strip()

    def start_compose(
        self,
        services: Iterable[str] | None = None,
        build: bool = False,
        wait_ready: bool = False,
        timeout_s: float = 90.0,
    ) -> None:
        self.compose_up(services=services, detached=True, build=build)
        if wait_ready:
            component_list = tuple(services) if services else tuple(COMPOSE_HEALTH_ENDPOINTS.keys())
            self.wait_ready(components=component_list, timeout_s=timeout_s)

    def stop_compose(
        self,
        remove_volumes: bool = False,
        remove_orphans: bool = False,
    ) -> None:
        self.compose_down(remove_volumes=remove_volumes, remove_orphans=remove_orphans)

    def status(self, include_compose: bool = False) -> dict[str, Any]:
        local_status: dict[str, dict[str, Any]] = {}
        for name, managed in self._local_processes.items():
            return_code = managed.process.poll()
            local_status[name] = {
                "running": return_code is None,
                "pid": int(managed.process.pid),
                "return_code": return_code,
                "health_url": managed.health_url,
                "started_at": managed.started_at,
                "command": list(managed.command),
            }

        status: dict[str, Any] = {"local": local_status}
        if include_compose:
            try:
                status["compose_ps"] = self.compose_ps()
            except ComposeCommandError as exc:
                status["compose_ps_error"] = str(exc)
        return status

    def close(self) -> None:
        self.stop_python_stack()

    def __enter__(self) -> "SystemManager":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


@contextmanager
def managed_system(
    project_dir: str | os.PathLike[str] | None = None,
    wait_ready: bool = True,
    timeout_s: float = 60.0,
    env_overrides: Mapping[str, str] | None = None,
):
    manager = SystemManager(project_dir=project_dir, base_env=env_overrides)
    manager.start_python_stack(wait_ready=wait_ready, timeout_s=timeout_s, env_overrides=env_overrides)
    try:
        yield manager
    finally:
        manager.close()
