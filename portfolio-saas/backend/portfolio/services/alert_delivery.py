"""Where an alert leaves the app. Today it does not: people read alerts inside it.

To add email or SMS, write a function that takes the list of new `AlertEvent`
rows and add it to `CHANNELS`. It runs once per batch, after the messages are
committed, inside the `check_alerts` worker task, so a slow provider belongs in
its own Celery task. It must also check what does not exist yet: that the person
asked for that channel, and how many messages they may be sent a day.
"""
import logging

logger = logging.getLogger(__name__)

CHANNELS = ()


def deliver(events) -> None:
    """Hand new messages to every channel. A broken channel loses nothing in the app."""
    if not events:
        return
    for channel in CHANNELS:
        try:
            channel(events)
        except Exception:
            logger.exception("Alert channel %s failed", getattr(channel, "__name__", channel))
