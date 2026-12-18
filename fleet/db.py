import logging
import sqlite3
import threading
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from fleet.data import seed
from fleet.logging_setup import REPO_ROOT

DB_PATH = REPO_ROOT / "data" / "fleet.sqlite"
POOL_SIZE = 3
WAIT_S = 2.0


class PoolTimeoutError(Exception):
    pass


@dataclass
class _Held:
    number: int
    conn: sqlite3.Connection
    stack: str
    since: float
    agent: str
    noted: bool = False


def _agent_name(stack: str) -> str:
    if "agents/scraper.py" in stack or "agents\\scraper.py" in stack:
        return "scraper-agent"
    if "agents/research.py" in stack or "agents\\research.py" in stack:
        return "research-agent"
    if any(
        token in stack
        for token in (
            "agents/support.py",
            "agents\\support.py",
            "tools/inventory.py",
            "tools\\inventory.py",
            "tools/crm.py",
            "tools\\crm.py",
        )
    ):
        return "support-agent"
    return "fleet"


class Pool:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._available: list[sqlite3.Connection] = []
        self._held: dict[int, _Held] = {}
        self._seq = 0
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            if candidate.exists():
                candidate.unlink()
        for _ in range(POOL_SIZE):
            self._available.append(self._connect())
        conn = self.acquire()
        try:
            seed(conn)
        finally:
            self.release(conn)
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch, name="fleet-pool", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        self._thread = None
        with self._cond:
            conns = list(self._available) + [slot.conn for slot in self._held.values()]
            self._available.clear()
            self._held.clear()
        for conn in conns:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=WAIT_S, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=2000")
        return conn

    def has_free(self) -> bool:
        with self._cond:
            return bool(self._available)

    def acquire(self) -> sqlite3.Connection:
        stack = "".join(traceback.format_stack(limit=8))
        agent = _agent_name(stack)
        deadline = time.monotonic() + WAIT_S
        with self._cond:
            while not self._available:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PoolTimeoutError("connection pool exhausted (3/3 in use, waited 2.0s)")
                self._cond.wait(remaining)
            conn = self._available.pop()
            self._seq += 1
            self._held[id(conn)] = _Held(
                number=self._seq,
                conn=conn,
                stack=stack,
                since=time.monotonic(),
                agent=agent,
            )
            return conn

    def release(self, conn: sqlite3.Connection) -> None:
        with self._cond:
            self._held.pop(id(conn), None)
            self._available.append(conn)
            self._cond.notify()

    def release_all(self) -> int:
        with self._cond:
            count = len(self._held)
            for slot in self._held.values():
                self._available.append(slot.conn)
            self._held.clear()
            self._cond.notify_all()
            return count

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.acquire()
        try:
            yield conn
        finally:
            self.release(conn)

    def reseed(self) -> None:
        conn = self.acquire()
        try:
            seed(conn)
        finally:
            self.release(conn)

    def _watch(self) -> None:
        log = logging.getLogger("fleet.db")
        while not self._stop.wait(0.2):
            now = time.monotonic()
            pending: list[_Held] = []
            with self._cond:
                for slot in self._held.values():
                    if slot.noted or now - slot.since < WAIT_S:
                        continue
                    slot.noted = True
                    pending.append(slot)
            for slot in pending:
                message = (
                    f"Connection leak detection triggered for conn-{slot.number} "
                    f"held by {slot.agent} for 2.0s\n"
                    f"Stack (most recent call last):\n"
                    f"{slot.stack.rstrip()}"
                )
                log.warning("%s", message)


_pool: Pool | None = None


def init_pool() -> Pool:
    global _pool
    if _pool is not None:
        _pool.close()
    _pool = Pool(DB_PATH)
    _pool.open()
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_pool() -> Pool:
    if _pool is None:
        raise RuntimeError("pool is not open")
    return _pool
