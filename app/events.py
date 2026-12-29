"""事件总线 + 后台任务（启动器所有耗时操作都走 Job，进度经 SSE 推送到界面）。"""
from __future__ import annotations

import queue
import threading
import time
import traceback
import uuid


class Cancelled(Exception):
    """用户取消了任务。"""


class EventBus:
    """进程内发布订阅，SSE 连接各自持有一个队列。"""

    def __init__(self):
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=512)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, event: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                # 消费太慢：丢弃最旧的事件，保持实时性
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:
                    pass

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)


class Job:
    def __init__(self, kind: str, title: str, job_id: str = ""):
        self.id = job_id or uuid.uuid4().hex[:8]
        self.kind = kind
        self.title = title
        self.state = "pending"  # pending | running | success | error | cancelled
        self.step = ""
        self.message = ""
        self.percent = 0.0  # 0-100，None 表示不确定进度
        self.result = None
        self.error = None
        self.error_code = ""
        self.started_at = time.time()
        self.finished_at = None
        self.logs: list[dict] = []
        self.cancel_event = threading.Event()
        self.cancelable = False
        self._emit = None
        self._last_emit = 0.0

    # ---------------------------------------------------------- 任务内调用的 API

    def set(self, *, step: str | None = None, percent: float | None = ..., message: str | None = None,
            force: bool = False) -> None:
        if step is not None:
            self.step = step
        if percent is not ...:
            self.percent = percent
        if message is not None:
            self.message = message
        self._publish(force)

    def advance(self, percent: float, message: str | None = None) -> None:
        if percent is not None:
            p = max(0.0, min(100.0, float(percent)))
            if self.percent is None or p > self.percent:
                self.percent = p
        if message is not None:
            self.message = message
        self._publish(False)

    def log(self, line: str) -> None:
        line = str(line).rstrip("\r\n")
        if not line:
            return
        self.logs.append({"t": time.time(), "line": line})
        if len(self.logs) > 600:
            del self.logs[:-600]
        self._publish(True)

    def check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise Cancelled()

    def cancel(self) -> bool:
        if self.state == "running" and self.cancelable:
            self.cancel_event.set()
            return True
        return False

    def _publish(self, force: bool) -> None:
        now = time.time()
        if not force and now - self._last_emit < 0.12:
            return
        self._last_emit = now
        if self._emit:
            self._emit()

    def to_dict(self, with_logs: bool = True) -> dict:
        d = {
            "id": self.id, "kind": self.kind, "title": self.title, "state": self.state,
            "step": self.step, "message": self.message, "percent": self.percent,
            "result": self.result, "error": self.error, "error_code": self.error_code,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "cancelable": self.cancelable and self.state == "running",
        }
        if with_logs:
            d["logs"] = self.logs[-160:]
        return d


class JobManager:
    """同一时间只跑一个任务（更新/同步都需要独占内核目录）。"""

    def __init__(self, bus: EventBus):
        self.bus = bus
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._lock = threading.RLock()

    def _emit(self, job: Job) -> None:
        self.bus.publish({"type": "job", "job": job.to_dict()})

    def active(self) -> Job | None:
        with self._lock:
            for jid in reversed(self._order):
                j = self._jobs.get(jid)
                if j and j.state in ("pending", "running"):
                    return j
        return None

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def recent(self) -> list[dict]:
        with self._lock:
            return [self._jobs[i].to_dict(with_logs=False) for i in self._order[-6:] if i in self._jobs]

    def start(self, kind: str, title: str, fn, *, on_done=None, on_error=None) -> Job:
        with self._lock:
            if self.active() is not None:
                raise RuntimeError("已有任务正在运行，请等待完成")
            job = Job(kind, title)
            job.cancelable = kind in ("kernel_update", "ui_update", "model_download")
            self._jobs[job.id] = job
            self._order.append(job.id)
            if len(self._order) > 20:
                for old in self._order[:-20]:
                    self._jobs.pop(old, None)
                self._order = self._order[-20:]
        job._emit = lambda: self._emit(job)

        def runner():
            job.state = "running"
            job._emit()
            try:
                result = fn(job)
                if job.cancel_event.is_set() and result is None:
                    raise Cancelled()
                job.result = result
                job.state = "success"
                job.percent = 100.0
                job.step = "完成"
                job.message = ""
            except Cancelled:
                job.state = "cancelled"
                job.error = "任务已取消"
            except Exception as exc:  # noqa: BLE001
                job.state = "error"
                job.error = str(exc) or exc.__class__.__name__
                job.error_code = getattr(exc, "code", "") or ""
                job._log_traceback()
            finally:
                job.finished_at = time.time()
                job.cancelable = False
                job._emit()
                try:
                    if job.state == "success" and on_done:
                        on_done(job)
                    elif job.state != "success" and on_error:
                        on_error(job)
                except Exception:
                    traceback.print_exc()
                self.bus.publish({"type": "jobs_changed"})

        threading.Thread(target=runner, name=f"job-{job.id}", daemon=True).start()
        return job

    # 给 Job 用：错误时把 traceback 收进 job 日志，便于排查
    def _noop(self):
        pass


def _job_log_traceback(self: Job) -> None:
    tb = traceback.format_exc()
    for line in tb.strip().splitlines()[-6:]:
        self.log(line)


Job._log_traceback = _job_log_traceback  # type: ignore[attr-defined]
