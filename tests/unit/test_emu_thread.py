"""The emulation thread: calls handed over, exceptions back, an idle hook."""

import sys
import threading
import time

import pytest

from amifuse.emu_thread import EmuThread, on_emu_thread, route_methods_through_emu


@pytest.fixture
def emu():
    emu = EmuThread(name="test-emu")
    emu.start()
    yield emu
    emu.stop()


def test_call_runs_on_the_thread_and_returns_the_result(emu):
    seen = []

    def fn(a, b=0):
        seen.append(threading.current_thread().name)
        return a + b

    assert emu.call(fn, 1, b=2) == 3
    assert seen == ["test-emu"]
    assert not emu.owns_current_thread


@pytest.mark.parametrize("error", [ValueError("bad"), SystemExit("exit 2")])
def test_an_exception_comes_back_to_the_caller(emu, error):
    def fn():
        raise error

    with pytest.raises(type(error)) as caught:
        emu.call(fn)
    assert caught.value is error
    # the thread goes on
    assert emu.call(lambda: 7) == 7


def test_a_call_from_the_thread_runs_directly(emu):
    def outer():
        assert emu.owns_current_thread
        return emu.call(lambda: threading.current_thread().name)

    assert emu.call(outer) == "test-emu"


def test_idle_hook_runs_while_no_call_is_pending(emu):
    ticks = []

    def idle():
        ticks.append(time.monotonic())
        return 0.02

    emu.set_idle(idle)
    # Wait for the ticks rather than count what a fixed sleep gave: a CI
    # runner can stall the process for most of a short sleep (#369).
    deadline = time.monotonic() + 10
    while len(ticks) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    emu.set_idle(None)
    # A call is served only after a hook run in progress returns.
    emu.call(lambda: None)
    count = len(ticks)
    assert count >= 3
    # the thread waits the 0.02 s the hook asked for between runs; a
    # stall can only make a gap longer
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert min(gaps) >= 0.015
    time.sleep(0.1)
    # none after the hook is taken away
    assert len(ticks) == count


def test_idle_hook_waits_its_time_when_a_wait_ends_early(emu):
    """A timed wait on the queue can end early (Windows); the thread waits out the rest."""
    real = emu._queue

    class EarlyQueue:
        def get(self, timeout=None):
            # ends at a tenth of the time asked
            return real.get(timeout=None if timeout is None else timeout / 10)

        def __getattr__(self, name):
            return getattr(real, name)

    ticks = []

    def idle():
        ticks.append(time.monotonic())
        return 0.05

    emu._queue = EarlyQueue()
    emu.set_idle(idle)
    deadline = time.monotonic() + 10
    while len(ticks) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    emu.set_idle(None)
    emu.call(lambda: None)
    assert len(ticks) >= 3
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert min(gaps) >= 0.045


def test_idle_hook_returning_none_waits_for_a_call(emu):
    ticks = []

    def idle():
        ticks.append(1)
        return None

    emu.set_idle(idle)
    time.sleep(0.2)
    # set_idle woke the thread once; with None it waits for a call
    assert len(ticks) == 1
    emu.call(lambda: None)
    time.sleep(0.05)
    assert len(ticks) == 2


def test_stop_ends_the_thread_and_later_calls_fail():
    emu = EmuThread()
    emu.start()
    emu.stop()
    assert not emu.alive
    with pytest.raises(RuntimeError):
        emu.call(lambda: 1)


def test_a_call_queued_behind_stop_fails_instead_of_hanging():
    """A call that passed the stopped check as stop() ran is failed by the thread."""
    emu = EmuThread()
    emu.start()
    gate = threading.Event()
    busy = threading.Thread(target=lambda: emu.call(gate.wait, 5))
    busy.start()
    # stop() posts its end marker while the thread is busy, and a call
    # that passed the stopped check just before lands behind it
    emu._queue.put(emu_thread_done())
    errors = []

    def late():
        try:
            emu.call(lambda: 1)
        except RuntimeError as exc:
            errors.append(exc)

    late_thread = threading.Thread(target=late)
    late_thread.start()
    deadline = time.monotonic() + 2
    while emu._queue.qsize() < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    gate.set()
    late_thread.join(3)
    busy.join(3)
    assert not late_thread.is_alive()
    assert len(errors) == 1
    assert "stopped" in str(errors[0])
    assert not emu.alive


def emu_thread_done():
    from amifuse.emu_thread import _Done

    return _Done


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_call_waiting_on_a_dead_thread_fails():
    """A thread that dies with a call queued fails the call."""
    emu = EmuThread()
    emu.start()
    gate = threading.Event()
    busy = threading.Thread(target=lambda: emu.call(gate.wait, 5))
    busy.start()

    class Die(BaseException):
        pass

    def die():
        raise Die()

    emu.set_idle(die)  # a BaseException the loop does not catch ends it
    errors = []

    def late():
        try:
            emu.call(lambda: 1)
        except RuntimeError as exc:
            errors.append(exc)

    late_thread = threading.Thread(target=late)
    late_thread.start()
    deadline = time.monotonic() + 2
    while emu._queue.qsize() < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    gate.set()
    late_thread.join(3)
    busy.join(3)
    assert not late_thread.is_alive()
    assert len(errors) == 1
    emu._thread.join(3)
    assert not emu.alive


def test_ctrl_c_reaches_a_waiting_caller_soon(emu):
    """The caller waits in slices, so a SIGINT interrupts it within one."""
    import signal

    # Python's own handler, whatever another test or plugin installed
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    gate = threading.Event()
    start = time.monotonic()
    threading.Timer(0.05, signal.raise_signal, [signal.SIGINT]).start()
    try:
        with pytest.raises(KeyboardInterrupt):
            emu.call(gate.wait, 5)
        assert time.monotonic() - start < 1.0
    finally:
        gate.set()
        signal.signal(signal.SIGINT, previous)


def test_ctrl_c_anywhere_in_a_call_leaves_the_thread_usable():
    """A KeyboardInterrupt anywhere in the hand-over leaves the next call working.

    A trace function raises KeyboardInterrupt at each function entry and
    each bytecode of a call in turn, so every point of the hand-over where
    a Ctrl+C can be handled is covered without depending on a signal's
    timing. The call is answered within the first wait slice, so the wait
    loop's body is not reached; test_ctrl_c_reaches_a_waiting_caller_soon
    covers the wait. A Ctrl+C inside a queue.Queue put() left the queue's
    lock held or the thread's wakeup lost (#483). On Python 3.11 and 3.12
    one inside Thread.is_alive(), which call() asked, marked the running
    thread stopped, and the next call failed (#488).
    """

    def trial(k):
        """Raise at the k-th point; return where, or None if the call had fewer."""
        emu = EmuThread(name="test-emu")
        emu.start()
        state = {"armed": False, "count": 0, "where": None}

        def trace(frame, event, arg):
            if not state["armed"]:
                if event != "call" or frame.f_code is not EmuThread.call.__code__:
                    return None
                state["armed"] = True
            if state["where"] is not None:
                return None
            # on 3.13+ opcode events need f_trace set first; on 3.12 they
            # start at the next sys.settrace(), which each trial calls
            frame.f_trace = trace
            frame.f_trace_lines = False
            frame.f_trace_opcodes = True
            if event in ("call", "opcode"):
                state["count"] += 1
                if state["count"] == k:
                    code = frame.f_code
                    state["where"] = f"{code.co_name} line {frame.f_lineno}"
                    raise KeyboardInterrupt
            return trace

        previous = sys.gettrace()
        sys.settrace(trace)
        try:
            assert emu.call(int, "1") == 1
        except KeyboardInterrupt:
            assert state["where"] is not None
        finally:
            sys.settrace(previous)
        # On another thread, so that a call that hangs fails the test
        # instead of hanging it
        follow = []

        def follow_up():
            try:
                follow.append(emu.call(int, "2"))
            except Exception as exc:
                follow.append(exc)

        helper = threading.Thread(target=follow_up, daemon=True)
        helper.start()
        helper.join(5)
        assert follow == [2], (
            f"after a Ctrl+C at {k}, {state['where']}, the next call gave "
            f"{follow or 'nothing: it hung'}")
        # only once the next call worked: with the queue's lock held by this
        # thread, stop() would hang as well
        emu.stop()
        assert not emu.alive
        return state["where"]

    for k in range(1, 1000):
        if trial(k) is None:
            break
    else:
        pytest.fail("call() has more points than the test covers")
    # the trials got past the call's last point, and counted its opcodes,
    # not just function entries (call() alone has about 50)
    assert k > 50


@pytest.mark.skipif(sys.version_info < (3, 12), reason="needs sys.monitoring")
def test_ctrl_c_after_any_c_call_in_set_idle_leaves_the_thread_usable():
    """A KeyboardInterrupt as any C call in set_idle() returns leaves the thread usable.

    A Ctrl+C is handled as a C call returns; on Python 3.14 that includes
    a lock's __enter__ in "with lock:", before the with statement protects
    its block. A sys.monitoring C_RETURN callback raises KeyboardInterrupt
    there, after each C call set_idle() makes in turn. A trace function
    cannot: it raises at the next bytecode, inside the protected block. A
    Ctrl+C just after set_idle() took its own lock left the lock held, and
    the thread stopped answering (#487).
    """
    mon = sys.monitoring
    code = EmuThread.set_idle.__code__
    tool = next((i for i in range(6) if mon.get_tool(i) is None), None)
    if tool is None:
        pytest.skip("no free sys.monitoring tool id")

    def trial(k):
        """Raise after the k-th C call; return which, or None if there were fewer."""
        emu = EmuThread(name="test-emu")
        emu.start()
        state = {"count": 0, "where": None}

        def on_c_return(c, offset, fn, arg0):
            if state["where"] is None:
                state["count"] += 1
                if state["count"] == k:
                    state["where"] = getattr(fn, "__qualname__", repr(fn))
                    raise KeyboardInterrupt

        mon.use_tool_id(tool, "test_emu_thread")
        try:
            mon.register_callback(tool, mon.events.CALL, lambda *args: None)
            mon.register_callback(tool, mon.events.C_RETURN, on_c_return)
            mon.set_local_events(
                tool, code, mon.events.CALL | mon.events.C_RETURN | mon.events.C_RAISE)
            try:
                emu.set_idle(None)  # what HandlerBridge.close() does first
            except KeyboardInterrupt:
                assert state["where"] is not None
        finally:
            mon.set_local_events(tool, code, 0)
            mon.register_callback(tool, mon.events.CALL, None)
            mon.register_callback(tool, mon.events.C_RETURN, None)
            mon.free_tool_id(tool)
        follow = []

        def follow_up():
            try:
                follow.append(emu.call(int, "2"))
                follow.append(emu.call(int, "3"))
                emu.set_idle(None)
                follow.append(emu.call(int, "4"))
            except Exception as exc:
                follow.append(exc)

        helper = threading.Thread(target=follow_up, daemon=True)
        helper.start()
        helper.join(5)
        assert follow == [2, 3, 4], (
            f"after a Ctrl+C at {k}, {state['where']}, the calls that "
            f"followed gave {follow} where [2, 3, 4] was due: one hung")
        emu.stop()
        assert not emu.alive
        return state["where"]

    covered = []
    for k in range(1, 100):
        where = trial(k)
        if where is None:
            break
        covered.append(where)
    else:
        pytest.fail("set_idle() makes more C calls than the test covers")
    # it raised after the queue's put(), the hand-over itself
    assert "SimpleQueue.put" in covered, covered


def test_idle_hook_waits_while_calls_are_queued(emu):
    """With calls queued the hook runs only once its own delay has passed."""
    ticks = []

    def idle():
        ticks.append(1)
        return 3600.0

    emu.set_idle(idle)
    deadline = time.monotonic() + 2
    while not ticks and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ticks == [1]
    gate = threading.Event()
    started = threading.Event()
    threads = [threading.Thread(
        target=lambda: emu.call(lambda: (started.set(), gate.wait(5))))]
    threads += [threading.Thread(target=lambda: emu.call(lambda: None)) for _ in range(5)]
    threads[0].start()
    assert started.wait(2)
    for thread in threads[1:]:
        thread.start()
    deadline = time.monotonic() + 2
    while emu._queue.qsize() < 5 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert emu._queue.qsize() == 5
    gate.set()
    for thread in threads:
        thread.join(3)
    time.sleep(0.05)
    # once after the last call, not after each of the six
    assert ticks == [1, 1]


def test_a_call_queued_after_set_idle_none_runs_with_no_hook(emu):
    """From another thread, set_idle(None) takes effect before the calls queued after it."""
    log = []
    running = threading.Event()
    gate = threading.Event()

    def idle():
        log.append("hook")
        running.set()
        gate.wait(5)  # holds the thread while the rest is queued
        return 0  # due again at once, should it run again

    emu.set_idle(idle)
    assert running.wait(2)
    emu.set_idle(None)
    caller = threading.Thread(target=lambda: emu.call(lambda: log.append(("call", emu._idle))))
    caller.start()
    deadline = time.monotonic() + 2
    while emu._queue.qsize() < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert emu._queue.qsize() == 2
    gate.set()
    caller.join(3)
    emu.call(lambda: None)
    # the hook did not run again once set_idle(None) was taken, and the
    # call after it found no hook
    assert log == ["hook", ("call", None)]


def test_stop_from_the_thread_ends_it_after_the_call():
    emu = EmuThread()
    emu.start()
    assert emu.call(lambda: (emu.stop(), 5)[1]) == 5
    emu._thread.join(2)
    assert not emu.alive


class Thing:
    def __init__(self, emu):
        self._emu = emu

    def where(self):
        return threading.current_thread().name

    @property
    def prop(self):
        return "prop"


route_methods_through_emu(Thing, exclude={"skipped"})


def test_routed_methods_run_on_the_thread(emu):
    thing = Thing(emu)
    assert thing.where() == "test-emu"
    assert thing.prop == "prop"


def test_routed_method_runs_directly_without_a_thread():
    thing = Thing(None)
    assert thing.where() == threading.current_thread().name
    stopped = EmuThread()
    stopped.start()
    stopped.stop()
    assert Thing(stopped).where() == threading.current_thread().name
