"""异步事件总线。

每个订阅者（一个 SSE 连接）一个有界队列；队列满时丢弃最旧的事件，慢订阅者不会拖住发布方。
``publish`` 可以在任意线程调用：不在事件循环线程时通过 ``call_soon_threadsafe`` 投递。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger("bureau.bus")


@dataclass
class Event:
    type: str
    data: Any
    ts: str = ""
    confidential: int = 0


@dataclass
class Subscription:
    queue: asyncio.Queue[Event]
    loop: asyncio.AbstractEventLoop
    dropped: int = 0
    closed: bool = False
    allow_confidential: bool = False
    _bus: "EventBus | None" = field(default=None, repr=False)

    async def get(self, timeout: float | None = None) -> Event | None:
        try:
            if timeout is None:
                return await self.queue.get()
            return await asyncio.wait_for(self.queue.get(), timeout)
        except asyncio.TimeoutError:
            return None

    def close(self) -> None:
        if self._bus is not None:
            self._bus.unsubscribe(self)


def _is_confidential_payload(data: Any, confidential: int | bool = 0) -> bool:
    if bool(confidential):
        return True
    if isinstance(data, dict):
        if bool(data.get("confidential")):
            return True
        nested = data.get("report") or data.get("group") or data.get("stage")
        if isinstance(nested, dict) and bool(nested.get("confidential")):
            return True
    return False


class EventBus:
    def __init__(self, maxsize: int = 256, tz: str = "Asia/Shanghai") -> None:
        self.maxsize = maxsize
        self.tz = ZoneInfo(tz)
        self._subs: list[Subscription] = []
        self._lock = threading.Lock()
        self.published = 0

    def subscribe(self, maxsize: int | None = None, *, allow_confidential: bool = False) -> Subscription:
        loop = asyncio.get_running_loop()
        sub = Subscription(
            queue=asyncio.Queue(maxsize or self.maxsize),
            loop=loop,
            allow_confidential=bool(allow_confidential),
            _bus=self,
        )
        with self._lock:
            self._subs.append(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        sub.closed = True
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def publish(self, type_: str, data: Any = None, *, confidential: int | bool = 0) -> None:
        payload = data if data is not None else {}
        is_conf = 1 if _is_confidential_payload(payload, confidential) else 0
        event = Event(type=type_, data=payload,
                      ts=datetime.now(self.tz).isoformat(timespec="seconds"),
                      confidential=is_conf)
        self.published += 1
        with self._lock:
            subs = list(self._subs)
        for sub in subs:
            if sub.closed:
                continue
            # 闸 3（SSE 推送流强隔离）：涉密事件严禁投递给任何公开 SSE 订阅者
            if event.confidential and not sub.allow_confidential:
                continue
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is sub.loop:
                self._put(sub, event)
            else:
                try:
                    sub.loop.call_soon_threadsafe(self._put, sub, event)
                except RuntimeError:          # 订阅者的事件循环已关闭
                    self.unsubscribe(sub)

    def _put(self, sub: Subscription, event: Event) -> None:
        if sub.closed:
            return
        while True:
            try:
                sub.queue.put_nowait(event)
                return
            except asyncio.QueueFull:
                try:
                    sub.queue.get_nowait()          # 丢弃最旧的事件
                    sub.dropped += 1
                except asyncio.QueueEmpty:
                    return
