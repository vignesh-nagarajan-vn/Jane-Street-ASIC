"""Random protocols (docs/random-protocols) in cocotb: the same frames and the same
judge as tools/chameleon/protogen/bench.py, in another simulator. Its purpose is the
routed netlist, where the workflow `random protocols` runs it. It is in no list of the
Makefile, because each run needs a key and a number:

    RANDOM_KEY=dev RANDOM_INDEX=3 make COCOTB_TEST_MODULES=test_random_protocols_chip
"""
import os
import random

import cocotb
from cocotb.triggers import ClockCycles, Timer, ValueChange
from cocotb.utils import get_sim_time

from chameleon import host
from chameleon.protogen import bench, compiler, draw, sheet as sheets
from test import CLOCK_PS, reset

KEY, INDEX = os.environ.get('RANDOM_KEY', 'dev'), int(os.environ.get('RANDOM_INDEX', '3'))


@cocotb.test()
async def chip_random_protocol(dut):
    sheet, _ = draw.draw(KEY, INDEX)
    dut._log.info('\n' + sheets.text(sheet, 'Protocol %d of %s' % (INDEX, KEY)))
    build, rng = compiler.build(sheet), random.Random('%s/%d/values' % (KEY, INDEX))
    frames = [bench.values(sheet, rng) for _ in range(4)]
    edges, want, unseen = bench.stimulus(sheet, rng)
    spi = await reset(dut)
    spi._pin(0, sheet['idle'])
    for address, words in build.writes:
        await spi.write(address, words)
    await ClockCycles(dut.clk, 200)

    zero, wave, done = get_sim_time('ps'), [], []
    clock = lambda: round((get_sim_time('ps') - zero) / CLOCK_PS)

    def level():
        return int(str(dut.uo_out.value)[-1])           # MISO may be unknown, this pin not

    async def listen():
        while True:
            await ValueChange(dut.uo_out)
            if level() != wave[-1][1]:
                wave.append((clock(), level()))

    async def speak():
        for at, value in edges[1:]:
            await Timer(max(1, zero + at * CLOCK_PS - get_sim_time('ps')), unit='ps')
            spi._pin(0, value)
        await ClockCycles(dut.clk, round(20 * bench.CLOCK / sheet['chip_rate']))
        done.append(True)

    async def fifo(engine):
        status, = await spi.read(host.engine_addr(engine, host.FIFO_STATUS))
        if status >> 2 & 3:
            return (await spi.read(host.engine_addr(engine, host.RX_FIFO)))[0]
        return None

    wave.append((0, level()))
    tasks = [cocotb.start_soon(listen()), cocotb.start_soon(speak())]
    received, sent, begun = [], 0, 0
    while not done or sent < 4:
        assert clock() < 4_000_000, 'the chip does not finish'
        word = await fifo(1)
        if word is not None:
            received.append(await spi.read(word & 0xFFFF, (word >> 16) - (word & 0xFFFF)))
        sent += await fifo(0) is not None
        if begun == sent < 4:
            words = sheets.host_words(sheet, *frames[begun])
            await spi.write(build.txin, words)
            await spi.write(host.engine_addr(0, host.TX_FIFO), [len(words) - build.users])
            begun += 1
    word = await fifo(1)
    if word is not None:
        received.append(await spi.read(word & 0xFFFF, (word >> 16) - (word & 0xFFFF)))
    for t in tasks:
        t.cancel()
    assert bench.judge_sent(sheet, wave, frames) is None, bench.judge_sent(sheet, wave, frames)
    assert received == want, (received, want)
    dut._log.info('%d clocks, 4 frames sent, %d received, %d damaged and refused' % (clock(), len(want), 1 - unseen))
