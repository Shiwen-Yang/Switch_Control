"""NXBT webapp: aiohttp + Socket.IO on the same asyncio loop as Bumble."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import ssl
from pathlib import Path
from socket import gethostname

import socketio
from aiohttp import web

from ..core import InputState, MacroError
from ..radio import new_event_loop, state_dir
from ..runtime import Console, RadioBusy, Runtime

logger = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


def create_app(runtime: Runtime, token: str | None = None) -> web.Application:
    """Build the web application. When ``token`` is set, the page and the
    socket both require it (``/?token=...``)."""
    sio = socketio.AsyncServer(async_mode="aiohttp")
    app = web.Application()
    sio.attach(app)
    owners: dict[str, int] = {}  # socket id -> controller index it created

    def token_ok(value: str | None) -> bool:
        return token is None or (value is not None and hmac.compare_digest(value, token))

    async def index(request: web.Request) -> web.StreamResponse:
        if not token_ok(request.query.get("token")):
            return web.Response(status=401, text="Missing or wrong token. Use the URL printed "
                                                 "by 'nxbt serve'.")
        return web.FileResponse(STATIC / "index.html")

    app.router.add_get("/", index)
    app.router.add_static("/", STATIC, show_index=False)

    @sio.event
    async def connect(sid, environ, auth):
        if not token_ok((auth or {}).get("token")):
            raise socketio.exceptions.ConnectionRefusedError("unauthorized")

    @sio.event
    async def disconnect(sid, *_):
        # Closing the page shuts its controller down, as in NXBT 0.x.
        index = owners.pop(sid, None)
        if index is not None:
            await runtime.shutdown(index)

    # Push state to every page when it changes. Coalesced: a burst of
    # changes in one loop iteration sends one message with the latest state.
    push_pending = False

    async def push_state():
        nonlocal push_pending
        push_pending = False
        await sio.emit("state", runtime.state())

    def on_change():
        nonlocal push_pending
        if not push_pending:
            push_pending = True
            asyncio.get_running_loop().create_task(push_state())

    runtime.on_change = on_change

    @sio.on("state")
    async def on_state(sid):
        await sio.emit("state", runtime.state(), to=sid)

    async def create(sid, console=None):
        try:
            index = await runtime.create(console or Console.SWITCH2)
        except (RadioBusy, ValueError) as e:
            await sio.emit("error", str(e), to=sid)
            return
        owners[sid] = index
        await sio.emit("create_pro_controller", index, to=sid)

    sio.on("web_create_pro_controller", create)
    sio.on("create_pro_controller", create)

    @sio.on("shutdown")
    async def on_shutdown(sid, index):
        await runtime.shutdown(int(index))
        if owners.get(sid) == int(index):
            owners.pop(sid)

    @sio.on("input")
    async def on_input(sid, message):
        index, packet = _unpack(message)
        try:
            runtime.controller(index).set_direct_input(InputState.from_web_packet(packet))
        except KeyError:
            pass

    @sio.on("macro")
    async def on_macro(sid, message):
        index, macro = _unpack(message)
        try:
            runtime.controller(index).queue_macro(macro)
        except MacroError as e:
            await sio.emit("error", f"Macro error: {e}", to=sid)
        except KeyError:
            await sio.emit("error", "No such controller", to=sid)

    async def on_cleanup(_app):
        await runtime.close()

    app.on_cleanup.append(on_cleanup)
    return app


def _unpack(message):
    """``[index, payload]`` as a native array, or JSON-encoded (NXBT 0.x clients)."""
    if isinstance(message, str):
        message = json.loads(message)
    index, payload = message
    return index, payload


def ssl_context(cert_dir: Path | None = None) -> ssl.SSLContext:
    from .cert import generate_cert
    cert_dir = cert_dir or state_dir()
    cert_path, key_path = cert_dir / "cert.pem", cert_dir / "key.pem"
    if not cert_path.is_file() or not key_path.is_file():
        logger.warning("Generating a self-signed certificate (%s). Fine for your own "
                       "network, not for anything public.", cert_path)
        cert, key = generate_cert(gethostname())
        cert_path.write_bytes(cert)
        key_path.write_bytes(key)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert_path, key_path)
    return ctx


def serve(runtime: Runtime, host: str = "127.0.0.1", port: int = 8000,
          use_ssl: bool = False, token: str | None = None) -> None:
    exposed = host not in ("127.0.0.1", "localhost", "::1")
    if exposed and token is None:
        token = secrets.token_urlsafe(16)
    app = create_app(runtime, token)
    scheme = "https" if use_ssl else "http"
    shown_host = gethostname() if host in ("0.0.0.0", "::") else host
    url = f"{scheme}://{shown_host}:{port}/" + (f"?token={token}" if token else "")
    print(f"\nNXBT webapp: {url}\n")
    if exposed:
        print("Anyone with this URL can control your console. Keep the token private.\n")
    web.run_app(app, host=host, port=port, ssl_context=ssl_context() if use_ssl else None,
                print=None, loop=new_event_loop())
