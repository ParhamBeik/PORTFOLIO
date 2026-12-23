"""A worker being replaced must still answer the connections it has accepted."""
import asyncio
import runpy
import socket
from pathlib import Path

from uvicorn import Config
from uvicorn.server import Server


async def app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
    await send({"type": "http.response.body", "body": b"ok"})


async def ask_a_worker_that_is_stopping():
    listener = socket.create_server(("127.0.0.1", 0))
    server = Server(Config(app, lifespan="off", log_config=None))
    serving = asyncio.create_task(server._serve([listener]))
    while not server.started:
        await asyncio.sleep(0.01)
    reader, writer = await asyncio.open_connection(*listener.getsockname())
    while not server.server_state.connections:  # accepted, nothing sent yet
        await asyncio.sleep(0.01)
    server.should_exit = True
    await asyncio.sleep(0.2)  # the worker notices within 0.1 s
    writer.write(b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    answer = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    await asyncio.wait_for(serving, 5)
    return answer


def test_a_stopping_worker_answers_a_connection_it_accepted(monkeypatch):
    monkeypatch.setattr(Server, "shutdown", Server.shutdown)  # put back afterwards
    runpy.run_path(str(Path(__file__).resolve().parent.parent / "gunicorn.conf.py"))
    assert asyncio.run(ask_a_worker_that_is_stopping()).startswith(b"HTTP/1.1 200")
