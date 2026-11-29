"""The thread the emulation runs on.

vamos runs its tasks as greenlets, and a greenlet can only be switched to
from the thread that created it. So the machine, the scheduler and every
call that may run or wake a task live on one thread, and a caller on any
other thread (a FUSE operation, the CLI's main thread) hands its call over
and waits for the result. Exceptions, SystemExit among them, come back to
the caller.

While no call is pending the thread runs an idle hook: the bridge replies
to timer.device requests there and runs the handler on, which the mount's
own timer thread did before. The hook returns how long to wait for the
next call before it runs again, or None to wait for a call. With calls
queued the hook runs only once that time has passed, so that the calls
are not held up by it; after the last queued call it runs in any case.

A caller waits in short slices, so that it notices when the thread has
ended (its call then fails with RuntimeError), and so that Ctrl+C reaches
it on Windows, where a wait without a timeout cannot be interrupted.

It waits on a plain lock that the thread releases, not on an Event. A
lock's acquire() is one call that a signal interrupts cleanly. An Event
waits in Condition.wait(), and a Ctrl+C that lands just after a slice
times out, while it takes its lock back, turns into "RuntimeError:
release unlocked lock" instead of KeyboardInterrupt.

The call is handed over through a SimpleQueue for the same reason: its
put() is one C call. queue.Queue.put() is Python code that holds the
queue's lock across bytecodes, and a Ctrl+C that lands there leaves the
lock held or the thread's wakeup lost, so the next call hangs.

A new idle hook goes over the same queue, and only the thread itself
sets it, so that no lock is taken on a caller's side. On Python 3.14 a
Ctrl+C handled just after "with lock:" has taken a lock raises before
the with statement protects the block, and leaves the lock held.

Whether the thread runs is a flag of its own, not Thread.is_alive(). On
Python 3.11 and 3.12 is_alive() and join() run Python code whose own
exception handler, on a Ctrl+C, marks a running thread stopped
(python/cpython#90882).
"""

import functools
import math
import queue
import threading
import time
from typing import Any, Callable, Optional


class _Done(Exception):
    """Posted to end the thread."""


class _SetIdle:
    """Posted to set the idle hook."""

    __slots__ = ("hook",)

    def __init__(self, hook):
        self.hook = hook


class EmuThread:
    # The longest the thread waits for a call at once; it only bounds a
    # sleep with nothing pending.
    MAX_IDLE_WAIT = 3600.0
    # How long a caller waits at once before it looks whether the thread
    # still lives.
    WAIT_SLICE = 0.1

    def __init__(self, name: str = "amifuse-emu"):
        self._queue: "queue.SimpleQueue" = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._loop, name=name, daemon=True)
        # Only the thread sets the idle hook and its due time.
        self._idle: Optional[Callable[[], Optional[float]]] = None
        # When the idle hook asked to run again; -inf runs it next.
        self._idle_due = -math.inf
        self._stopped = False
        # From start() until the loop ends.
        self._running = False

    def start(self):
        if self._thread.ident is None:  # not started before
            # set first, so that a call made as soon as start() returns finds it
            self._running = True
        try:
            self._thread.start()
        except BaseException:
            if self._thread.ident is None:
                # Not started, or start() was interrupted waiting for it,
                # and it may run without its ident set yet. Clearing the
                # flag for a running thread is harmless: nothing uses an
                # EmuThread whose start() failed (HandlerBridge.__init__
                # calls start() outside its try:).
                self._running = False
            raise

    @property
    def owns_current_thread(self) -> bool:
        return threading.current_thread() is self._thread

    @property
    def alive(self) -> bool:
        return self._running

    def call(self, fn: Callable, *args, **kwargs) -> Any:
        """Run fn(*args, **kwargs) on the thread and return its result.

        On the thread itself the call runs directly. An exception fn raises
        is raised here instead, SystemExit included. A call the thread
        ends without serving raises RuntimeError.
        """
        if self.owns_current_thread:
            return fn(*args, **kwargs)
        if self._stopped or not self._running:
            raise RuntimeError("the emulation thread has stopped")
        # held until the thread has put the result in box
        done = threading.Lock()
        done.acquire()
        box: list = []
        self._queue.put((fn, args, kwargs, done, box))
        while not done.acquire(timeout=self.WAIT_SLICE):
            if not self._running and not box:
                raise RuntimeError("the emulation thread has stopped")
        ok, value = box[0]
        if ok:
            return value
        raise value

    def set_idle(self, hook: Optional[Callable[[], Optional[float]]]):
        """Set the idle hook, or None for none; wakes the thread to use it.

        From another thread the hook is queued. It replaces the old one
        once the calls queued before it are served; the old one may run
        until then.
        """
        if self.owns_current_thread:
            self._set_idle(hook)
        else:
            self._queue.put(_SetIdle(hook))

    def _set_idle(self, hook):
        self._idle = hook
        self._idle_due = -math.inf

    def stop(self, timeout: Optional[float] = 5.0):
        """End the thread once the calls queued so far are done.

        From the thread itself, it ends after the current call returns.
        A call queued after this fails.
        """
        self._stopped = True
        self._queue.put(_Done)
        if not self.owns_current_thread and self._running:
            # On Python 3.11 and 3.12 a Ctrl+C inside join() can mark the
            # Thread stopped while it runs. _running stays right, but a
            # later stop() returns without waiting, as if join() timed out.
            self._thread.join(timeout)

    def _loop(self):
        timeout = None
        try:
            while True:
                try:
                    item = self._get(timeout)
                except queue.Empty:
                    item = None
                if item is _Done:
                    return
                if isinstance(item, _SetIdle):
                    self._set_idle(item.hook)
                elif item is not None:
                    self._serve(item)
                hook = self._idle
                due = self._idle_due
                if hook is None:
                    timeout = None
                    continue
                if not self._queue.empty() and time.monotonic() < due:
                    # calls are waiting and the hook is not due: serve them
                    timeout = 0
                    continue
                try:
                    timeout = hook()
                except Exception:
                    timeout = None
                if timeout is not None:
                    timeout = min(max(timeout, 0.0), self.MAX_IDLE_WAIT)
                self._idle_due = (
                    math.inf if timeout is None else time.monotonic() + timeout
                )
        finally:
            # whatever ended the thread: callers see it stopped, and the
            # calls still queued fail
            self._running = False
            self._fail_queued()

    def _get(self, timeout: Optional[float]):
        """The next item, waiting up to timeout seconds (None: no limit).

        Raises queue.Empty once the time is up. SimpleQueue's timed get()
        can give up before time.monotonic() has advanced by its timeout (on
        Windows); this waits out the rest, as Queue.get() did, so that the
        idle hook runs no sooner than it asked.
        """
        if timeout is None:
            return self._queue.get()
        deadline = time.monotonic() + timeout
        while True:
            try:
                return self._queue.get(timeout=timeout)
            except queue.Empty:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    raise

    @staticmethod
    def _serve(item):
        fn, args, kwargs, done, box = item
        try:
            box.append((True, fn(*args, **kwargs)))
        except BaseException as exc:  # handed to the caller
            box.append((False, exc))
        done.release()

    def _fail_queued(self):
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return
            if item is _Done or isinstance(item, _SetIdle):
                continue
            _, _, _, done, box = item
            box.append((False, RuntimeError("the emulation thread has stopped")))
            done.release()


def on_emu_thread(method):
    """Run a method on its object's emulation thread (self._emu), if it has one."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        emu = getattr(self, "_emu", None)
        if emu is None or emu.owns_current_thread or not emu.alive:
            return method(self, *args, **kwargs)
        return emu.call(method, self, *args, **kwargs)

    return wrapper


def route_methods_through_emu(cls, exclude=()):
    """Wrap every method of cls defined on cls itself with on_emu_thread.

    Dunder methods, properties and the names in exclude stay as they are.
    """
    for name, value in list(vars(cls).items()):
        if name.startswith("__") or name in exclude:
            continue
        if isinstance(value, (staticmethod, classmethod, property)):
            continue
        if callable(value):
            setattr(cls, name, on_emu_thread(value))
