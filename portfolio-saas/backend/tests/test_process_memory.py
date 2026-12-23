"""What each process loads at start-up. One stray top-level import puts a library
into every Celery process at once, and nothing else would notice."""
import subprocess
import sys
from pathlib import Path

import pytest

from config.celery import app

HEAVY = ("cvxpy", "pypfopt", "sklearn", "scipy")


def loaded(argv, modules):
    """Which of `modules` a Celery process started with `argv` has loaded when it is ready."""
    code = (
        f"import sys; sys.argv = {['celery', '-A', 'config', *argv]!r}\n"
        "from config.celery import app\n"
        "app.loader.import_default_modules(); app.finalize()\n"  # what `worker` and `beat` both do
        f"print('loaded', *[m for m in {modules!r} if m in sys.modules])"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
        cwd=Path(__file__).resolve().parent.parent,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[-1].split()[1:]


def test_workers_do_not_load_the_optimizer():
    assert loaded(["worker", "-Q", "archive"], (*HEAVY, "marketdata.tasks")) == ["marketdata.tasks"]


def test_beat_loads_no_tasks():
    assert loaded(["beat"], (*HEAVY, "pandas", "marketdata.tasks", "config.urls")) == []


@pytest.mark.parametrize("name", sorted({e["task"] for e in app.conf.beat_schedule.values()}))
def test_beat_loses_nothing_by_not_knowing_the_task(name):
    """Beat sends by name, so it cannot read options from the task's decorator."""
    app.loader.import_default_modules()
    task = app.tasks[name]  # a misspelt name would be sent and never run
    # The worker applies the time limits itself, and json is the default everywhere.
    # Any other option must be repeated in the schedule, or beat sends without it.
    sent = {option for option, value in task._get_exec_options().items() if value is not None}
    assert sent <= {"time_limit", "soft_time_limit", "serializer"} and task.serializer == "json"
    entries = [e for e in app.conf.beat_schedule.values() if e["task"] == name]
    assert all(e["options"] == {"ignore_result": True} for e in entries)
