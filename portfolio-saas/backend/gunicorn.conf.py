"""Read by gunicorn at start-up, because it runs in this directory.

The app is loaded once, before the workers are forked, so they share that memory
instead of each loading its own copy. It also makes replacing a worker
(`--max-requests`) instant for the visitor who comes next.

A file and not a flag in the Dockerfile: the server builds each release by
copying this directory onto an existing image (ops/host/app-release), so a
changed CMD never reaches it.
"""
import gc
import sys

# The development stack restarts on every edit, which preloading would prevent.
preload_app = "--reload" not in sys.argv


def when_ready(server):
    # Same reason as share_memory_with_children in config/celery.py.
    gc.freeze()
