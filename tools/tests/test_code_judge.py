"""The judge of demos/wire-to-code on call stacks that GDB printed. No chip here."""

import os
import sys

import pytest

pytest.importorskip('sigrokdecode')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'demos', 'wire-to-code'))
import judge  # noqa: E402

DRIVER = 'drivers/i2c/i2c_bitbang.c'
REST = f"""\
#1  0x0000036a in i2c_read_bit (context=context@entry=0x5b4 <bitbang>) at {DRIVER}:171
#2  0x000003d4 in i2c_read_byte (context=context@entry=0x5b4 <bitbang>) at {DRIVER}:199
#3  0x00000494 in i2c_bitbang_transfer (context=0x5b4 <bitbang>, msgs=0x3f94) at {DRIVER}:256
#4  0x00000204 in transfer (dev=<optimized out>) at shim/board.c:31
"""


def judged(inner):
    return judge.reads_a_bit(judge.stacks(inner + REST)[0])


def test_the_halt_lands_anywhere_in_the_wait():
    # Both from runs. The second is from GitHub: an inlined line of kernel.h
    assert judged(f'#0  0x00000250 in i2c_set_scl (state=1) at {DRIVER}:86\n')
    assert judged('#0  0x0000025a in i2c_set_scl (state=1) at shim/zephyr/kernel.h:17\n')


def test_the_wait_has_to_be_there():
    assert not judged('#0  0x000001ec in i2c_set_sda (state=1) at shim/board.c:21\n')
    assert not judged(f'#0  0x00000250 in i2c_get_sda (state=1) at {DRIVER}:102\n')
    stack = judge.stacks(f'#0  0x00000250 in i2c_set_scl (state=1) at {DRIVER}:86\n' + REST)[0]
    assert not judge.reads_a_bit([f for f in stack if f[0] != 'i2c_read_byte'])
    assert not judge.reads_a_bit([])
