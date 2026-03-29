import socket
from contextlib import closing

from aiohttp import web

from .shard_cache import ShardCache
from .telemetry import TelemetryClient

TELEMETRY = TelemetryClient(component="client")


def get_local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def pick_free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        s.bind(("", 0))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return int(s.getsockname()[1])


class P2PServer:
    def __init__(self, shard_cache: ShardCache, port: int) -> None:
        self.cache = shard_cache
        self.port = port
        self.listen_addr = f"http://{get_local_ip()}:{port}"
        self._runner: web.AppRunner | None = None

    async def handle_get_shard(self, request: web.Request) -> web.Response:
        shard_id = request.match_info["shard_id"]
        result = await self.cache.get(shard_id)
        if result is None:
            return web.Response(status=404)

        data, shard_hash = result
        TELEMETRY.post("p2p_serve", shard_id=shard_id, requester_addr=request.remote)
        return web.Response(
            body=data,
            status=200,
            headers={"ETag": f'"{shard_hash}"', "Content-Type": "application/octet-stream"},
        )

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/shard/{shard_id}", self.handle_get_shard)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", self.port)
        await site.start()

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
