"""Position and size through the AmigaOS 4 packets 8001-8004.

They go out with DP64_INIT in dp_Res0, which a handler with them leaves, and
it answers ACTION_CHANGE_FILE_POSITION64 and ACTION_CHANGE_FILE_SIZE64 with
DOSTRUE, not the old position or the new size. One without them answers
DOSFALSE and ERROR_ACTION_NOT_KNOWN in a DosPacket's dp_Res1 and dp_Res2, at
offset 12, over DP64_INIT.
"""

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

from amitools.vamos.machine.mock.mem import MockMemory

from amifuse import fuse_fs as fs
from amitools.vamos.handler.dospkt import DP64_INIT

from amifuse.startup_runner import OFFSET_BEGINNING, OFFSET_CURRENT, OFFSET_END

CHANGE_POS, GET_POS, CHANGE_SIZE, GET_SIZE = 8001, 8002, 8003, 8004
FH, FH_ARG = 0x100, 0x2000
BIG = (5 << 30) + 123


class File64:
    """A handler with the 64 bit packets and one file of size bytes."""

    def __init__(self, size=BIG, knows64=True):
        self.size, self.pos, self.knows64 = size, 0, knows64
        self.sent = []
        self.full = False

    def answer(self, ptype, arg1, arg2, arg3):
        self.sent.append(ptype)
        if self.knows64 is None:
            return None
        if not self.knows64:
            return (0, 0, 209)
        if arg1 != FH_ARG:
            return (DP64_INIT, -1 if ptype in (GET_POS, GET_SIZE) else 0, 114)
        if ptype == GET_POS:
            return (DP64_INIT, self.pos, 0)
        if ptype == GET_SIZE:
            return (DP64_INIT, self.size, 0)
        base = {OFFSET_BEGINNING: 0, OFFSET_CURRENT: self.pos,
                OFFSET_END: self.size}[arg3]
        if ptype == CHANGE_POS:
            if not 0 <= base + arg2 <= self.size:
                return (DP64_INIT, 0, fs.ERROR_SEEK_ERROR)
            self.pos = base + arg2
            return (DP64_INIT, -1, 0)
        if self.full and base + arg2 > self.size:
            return (DP64_INIT, 0, 221)
        self.size = base + arg2
        self.pos = min(self.pos, self.size)
        return (DP64_INIT, -1, 0)


def _bridge(handler, pos64=None, examine64=True):
    b = object.__new__(fs.HandlerBridge)
    b._lock = threading.RLock()
    b._debug = False
    b.state = SimpleNamespace(crashed=False)
    b.mem = MockMemory(size_kib=64)
    b.mem.w32(FH + 36, FH_ARG)  # fh_Args
    b._pos64 = pos64
    b._examine64 = examine64

    def packet(action, args, label, attempts=1, dp64=False, **limits):
        assert dp64, f"classic {label}"
        return handler.answer(action, *args)

    b._packet = packet
    return b


def test_the_first_need_asks_once():
    handler = File64()
    b = _bridge(handler)
    assert b.max_file_size() == fs._MAX_FILE_SIZE64
    assert b.max_file_size() == fs._MAX_FILE_SIZE64
    assert handler.sent == [GET_POS]


def test_without_the_64_bit_examine_the_limit_stays_in_32_bits():
    """Position packets without the 64 bit Examine stay in 32 bits."""
    b = _bridge(File64(), examine64=False)
    assert b.max_file_size() == fs._MAX_FILE_SIZE4G == 0xFFFEFFFD


def test_the_examine_probe_runs_on_the_root():
    for answers, limit in ((True, fs._MAX_FILE_SIZE64), (False, fs._MAX_FILE_SIZE4G),
                           (None, fs._MAX_FILE_SIZE4G)):
        b = _bridge(File64(), examine64=None)
        b.locate = MagicMock(return_value=(0x300, 0))
        b.free_lock = MagicMock()

        def examine(lock, answers=answers, b=b):
            b._examine64 = answers
            return {}

        b._examine_lock = MagicMock(side_effect=examine)
        assert b.max_file_size() == limit
        assert b.max_file_size() == limit
        b.locate.assert_called_with(0, "")
        b.free_lock.assert_called_with(0x300)
        # an Examine that decides nothing is tried again next time
        assert b._examine_lock.call_count == (2 if answers is None else 1)


def test_no_root_lock_asks_no_examine():
    b = _bridge(File64(), examine64=None)
    b.locate = MagicMock(return_value=(0, -1))
    b.free_lock = MagicMock()
    b._examine_lock = MagicMock()
    assert b.max_file_size() == fs._MAX_FILE_SIZE4G
    b._examine_lock.assert_not_called()
    b.free_lock.assert_not_called()


def test_a_failing_examine_frees_the_root_lock():
    b = _bridge(File64(), examine64=None)
    b.locate = MagicMock(return_value=(0x300, 0))
    b.free_lock = MagicMock()
    b._examine_lock = MagicMock(side_effect=RuntimeError("handler"))
    try:
        b.max_file_size()
    except RuntimeError:
        pass
    b.free_lock.assert_called_once_with(0x300)


def test_a_handler_without_them_keeps_the_long_limit():
    for knows64 in (False, None):  # refused, or no reply
        b = _bridge(File64(knows64=knows64))
        assert b.max_file_size() == fs._MAX_FILE_SIZE
        assert b._pos64 is False


def test_seek_past_4_gib_answers_the_old_position():
    b = _bridge(File64(), pos64=True)
    assert b.seek_handle(FH, BIG - 10) == (fs.SeekResult.OK, 0)
    assert b.seek_handle(FH, 0, OFFSET_CURRENT) == (fs.SeekResult.OK, BIG - 10)
    assert b.seek_handle(FH, BIG + 1) == (fs.SeekResult.PAST_END, None)
    assert b.handle_position(FH) == (True, BIG - 10)


def test_end_and_extent_above_4_gib():
    handler = File64()
    b = _bridge(handler, pos64=True)
    b.seek_handle(FH, 7)
    assert b._handle_extent(FH) == (7, BIG)
    assert handler.pos == 7
    assert b._handle_end(FH) == BIG
    assert handler.pos == BIG


def test_set_size_answers_the_size_the_handler_reports():
    handler = File64()
    b = _bridge(handler, pos64=True)
    assert b.set_handle_size_reply(FH, BIG + 4096) == (BIG + 4096, 0)
    assert handler.sent[-2:] == [CHANGE_SIZE, GET_SIZE]
    assert b.set_handle_size_reply(FH, -1) == (-1, 0)
    handler.full = True
    assert b.set_handle_size_reply(FH, BIG + 8192) == (-1, 221)


class RefusesPosition(File64):
    """A handler with the packets that fails GET_FILE_POSITION64 on the file."""

    def answer(self, ptype, arg1, arg2, arg3):
        if ptype == GET_POS and arg1 == FH_ARG:
            self.sent.append(ptype)
            return (DP64_INIT, -1, 211)
        return super().answer(ptype, arg1, arg2, arg3)


def test_a_refused_position_is_no_position():
    """dp_Res1 -1 of a failed GET_FILE_POSITION64 reads as -1, not 2**64 - 1."""
    b = _bridge(RefusesPosition(), pos64=True)
    assert b.seek_handle(FH, 10) == (fs.SeekResult.FAILED, None)
    assert b.handle_position(FH) == (True, None)
