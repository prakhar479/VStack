import os
import shutil
import subprocess
import time

import pytest


@pytest.mark.phase6
@pytest.mark.integration
def test_compose_stack_health():
    if shutil.which("docker") is None:
        pytest.skip("docker not available")

    env = os.environ.copy()
    env.setdefault("FRACTAL_TOKEN", "change-me")

    subprocess.run(["docker", "compose", "up", "-d"], cwd=".", env=env, check=False)

    try:
        deadline = time.time() + 60
        ports = [8081, 8082, 8083, 8084]
        healthy = set()

        import httpx

        while time.time() < deadline and len(healthy) < len(ports):
            for port in ports:
                if port in healthy:
                    continue
                try:
                    r = httpx.get(
                        f"http://localhost:{port}/health",
                        headers={"X-Fractal-Token": env["FRACTAL_TOKEN"]},
                        timeout=1.0,
                    )
                    if r.status_code == 200:
                        healthy.add(port)
                except Exception:
                    continue
            time.sleep(1)

        assert healthy == set(ports)
    finally:
        subprocess.run(["docker", "compose", "down", "-v"], cwd=".", env=env, check=False)
