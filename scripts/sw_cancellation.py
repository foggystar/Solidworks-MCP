"""Cooperative cancellation for the current operation, including nested geometry readers."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic


class OperationStopped(RuntimeError):
    def __init__(self, *, timed_out):
        self.code = "SW_GEOMETRY_TIMEOUT" if timed_out else "SW_GEOMETRY_CANCELLED"
        super().__init__("几何操作超时，请缩小 geometry_scope 并核对文档后再试。" if timed_out
                         else "客户端已取消操作。请核对文档状态。")


_budget = ContextVar("solidworks_operation_budget", default=None)


@contextmanager
def operation_budget(deadline, cancelled):
    token = _budget.set((deadline, cancelled))
    try:
        checkpoint()
        yield
    finally:
        _budget.reset(token)


def checkpoint():
    budget = _budget.get()
    if budget is not None:
        deadline, cancelled = budget
        expired = monotonic() >= deadline
        if expired or cancelled.is_set():
            raise OperationStopped(timed_out=expired)
