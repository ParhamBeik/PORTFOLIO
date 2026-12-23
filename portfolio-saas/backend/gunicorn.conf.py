"""Read by gunicorn at start-up, because it runs in this directory.

The app is loaded once, before the workers are forked, so they share that memory
instead of each loading its own copy. It also makes replacing a worker
(`--max-requests`) instant for the visitor who comes next.

A file and not a flag in the Dockerfile: the server builds each release by
copying this directory onto an existing image (ops/host/app-release), so a
changed CMD never reaches it.
"""
import asyncio
import gc
import sys

from uvicorn.server import Server

# The development stack restarts on every edit, which preloading would prevent.
preload_app = "--reload" not in sys.argv


def when_ready(server):
    # Same reason as share_memory_with_children in config/celery.py.
    gc.freeze()


# A worker being replaced closed every connection it had accepted but not yet read
# a request from, so that visitor got a 502: 38 of 40,000 requests over 317
# replacements (PORTFOLIO#189). Now it stops accepting, gives those connections
# half a second to send their request, and only then shuts down as before.
_shutdown = Server.shutdown


async def shutdown_after_last_requests(self, sockets=None):
    for server in self.servers:
        server.close()
    # Short naps, not one long one: each turn of the event loop reads what arrived,
    # so a busy machine cannot spend the whole wait before reading anything.
    for _ in range(5):
        await asyncio.sleep(0.1)
    await _shutdown(self, sockets)


Server.shutdown = shutdown_after_last_requests
