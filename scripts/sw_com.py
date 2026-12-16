"""Short synchronous bursts on an already verified SolidWorks proxy.

Never keep a COM proxy across requests or await while the application flag is set.
"""
from contextlib import contextmanager
import os
from threading import local


_thread = local()


class CommandRestoreError(RuntimeError):
    code = "SW_COM_RESTORE_FAILED"


@contextmanager
def command_batch(sw):
    """Coalesce host updates without changing sketch inference, visibility or rebuilds."""
    previous = getattr(_thread, "application", None)
    if sw is None or sw is previous or os.environ.get("SW_COM_BATCH") == "0":
        yield
        return
    try:
        prior = sw.CommandInProgress
    except AttributeError:  # Older proxies and offline document doubles.
        prior = None
    if prior is not False:
        # A command belonging to another caller is never ours to reset.
        yield
        return
    _thread.application = sw
    try:
        sw.CommandInProgress = True
        yield
    finally:
        _thread.application = previous
        try:
            sw.CommandInProgress = prior
            if sw.CommandInProgress is not prior:
                raise RuntimeError("read-back mismatch")
        except Exception as exc:
            raise CommandRestoreError(f"Cannot restore SolidWorks CommandInProgress: {exc}") from exc
