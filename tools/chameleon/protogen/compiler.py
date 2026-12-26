"""A data sheet to two programs for the chip: a sender and a receiver.

    build(sheet) -> Build, or raises DoesNotFit with the reason

    python3 -m chameleon.protogen.compiler KEY INDEX        # prints the program
    python3 -m chameleon.protogen.compiler my_protocol.json

Engine 0 and lane 0 send, engine 1 and lane 1 receive, both at the same time. The
host gives and takes field values. Everything else happens on the chip: head, line
code, stuffing, bit order, whitening, length, parity, checks.

  Sender     reads the values from memory, makes the whole frame there, one word
             for each unit, then feeds the lane. So its speed does not depend on
             the work for each bit.
  Receiver   works while the frame arrives. The lane finds the head, recovers the
             clock and holds up to 32 chips. budget() follows the slowest path of
             the program and refuses a protocol that would overrun them.

A line code with one chip for each bit runs in the lane itself (NRZ or NRZI, with
its stuffing). Any other code runs as a table: the lane carries bare chips and
the engine looks up each symbol.

In the comments, RA is a unit in the low bits of a register with its first bit on
the wire highest, and LA the same in the high bits.
"""
import copy
import json
import sys

from .. import asm, host
from . import sheet as sheets
from .wire import white

TX, RX = 0, 1                       # engine and lane of each direction
CLOCK = 60e6
TICK = 4                            # clocks
LANE_ROOM = 30                      # chips that may wait in the lane, of its 32


class DoesNotFit(Exception):
    """The chip cannot speak the protocol. The first word is the kind of reason."""


class Build:
    """words at address 0, writes: (address, words) for the host, and where the
    host's values go."""


def reverse(value, width):
    return int(format(value, '0%db' % width)[::-1], 2)


def flip(chips):
    return chips.translate(str.maketrans('01', '10'))


def low_first(chips):
    return int(chips[::-1], 2) if chips else 0


class Code:
    """Instructions of both programs, with {NAMES} for places in memory."""

    def __init__(self):
        self.lines, self.data, self.labels = [], [], 0
        self.events = None          # the receiver's path, for budget()

    def e(self, *lines):
        for line in lines:
            self.lines.append('    ' + line)
            self.spend(2 if line[:3] in ('ld ', 'st ') else 1)

    def spend(self, ticks):
        if self.events is not None:
            if self.events and self.events[-1][0] == 'work':
                self.events[-1][1] += ticks
            else:
                self.events.append(['work', ticks])

    def read(self, chips):
        """in lane: waits for the chips."""
        self.lines.append('    in lane, %d' % chips)
        if self.events is not None:
            self.events.append(['in', chips])

    def label(self, name=None):
        if name is None:
            self.labels += 1
            name = 'l%d' % self.labels
        self.lines.append(name + ':')
        return name

    def new(self):
        self.labels += 1
        return 'l%d' % self.labels

    def words(self, name, values):
        self.data.append((name, list(values)))

    def assemble(self):
        size = sum(line.startswith(' ') for line in self.lines)
        places, words = {}, []
        for name, values in self.data:
            places[name] = size + len(words)
            words += values
        if size + len(words) > host.PM_WORDS:
            raise DoesNotFit('memory: %d words' % (size + len(words)))
        text = '\n'.join(self.lines)
        for name, place in places.items():
            text = text.replace('{%s}' % name, str(place))
        program = asm.assemble_one('.program protocol\n' + text + '\n')
        return program, places, words, size


class Compiler:
    def __init__(self, sheet, inline=False, step=1):
        self.s = s = copy.deepcopy(sheet)
        self.inline, self.step = inline, step   # step: symbols that one look decodes
        self.c = Code()
        self.start = sheets.start_state(s)
        self.idle_chips = sheets.max_run(s) + 2         # so long without an edge: no frame
        self.before = max(0, s['mark'] - len(s['head']))    # idle chips in the mark
        # Could the last stuff bit of a frame and the idle after it look like the mark?
        line = s['head'][0] + str(s['idle']) * 20 + s['head']
        self.after = 'rx_drop' if s['stuff'] and line.find(sheets.mark(s)) != len(line) - s['mark'] \
            else 'rx_frame'
        self.head_bit = sheets.head_bit(s)
        self.inverted = not s['idle']
        if self.inverted:           # a lane idles at 1. Turn the line over at the pin
            s['head'] = flip(s['head'])
            for row in s['code']['table']:
                for symbol in row:
                    symbol[0] = flip(symbol[0])
        self.k = s['code']['bits']
        self.table = s['code']['table']
        lengths = {len(c) for row in self.table for c, _ in row}
        self.native = sheets.one_chip(s['code'])
        self.fixed = len(lengths) == 1
        self.n = max(lengths)       # chips in a symbol
        self.tree = not self.fixed or self.n > 6    # the receiver goes chip by chip
        self.payload = sheets.payload(s)
        self.most = self.payload['max']
        self.users = sum(f['type'] == 'user' for f in s['fields'])
        self.check = next((f for f in s['fields'] if f['type'] in sheets.CHECKS), None)
        self.ldiv = round(CLOCK / s['chip_rate'] * 256)
        self.chip_ticks = self.ldiv / 256 / TICK
        if self.native:
            nrzi = len(self.table) == 2
            high = int(nrzi and not self.inverted)      # the state in which the lane is at 1
            one = next(v for v in (0, 1) if self.table[high][v][0] == '1')
            self.negate = one == 0  # the lane's 1 is the sheet's 0
            self.codec = int(nrzi)
        else:
            self.negate, self.codec = False, 0

    # ------------------------------------------------------------ shared parts
    def covered(self, i, field):
        """Which check looks at this field: 'crc', 'sum', 'xor' or None."""
        c = self.check
        return c['type'] if c and field is not c and c['start'] <= i < self.s['fields'].index(c) else None

    def wide(self):
        return self.check and self.check['type'] == 'crc' and self.check['bits'] > 16

    def constants(self):
        """The CRC's numbers with their highest bit in bit 15, or in bit 31."""
        c, size = self.check, 32 if self.wide() else 16
        return [c[name] << (size - c['bits']) for name in ('poly', 'init', 'xorout')]

    def crc_step(self):
        """call crc_N feeds the N bits in the high end of the register, which the
        caller has XORed with the data. Y, or Y and X for more than 16 bits."""
        if not self.check or self.check['type'] != 'crc':
            return
        c, poly = self.c, self.constants()[0]
        for left in range(16, 0, -1):
            c.label('crc_%d' % left)
            if not self.wide():
                skip = c.new()
                c.e('shl y, 1', 'jmp !c, ' + skip, 'xor y, 0x%X' % poly)
                c.label(skip)
                continue
            one, two, end = c.new(), c.new(), c.new()
            c.e('shl y, 1', 'jmp c, ' + one, 'shl x, 1', 'jmp !c, ' + end, 'or y, 1', 'jmp ' + end)
            c.label(one)
            c.e('shl x, 1', 'jmp !c, ' + two, 'or y, 1')
            c.label(two)
            c.e('xor y, 0x%X' % (poly >> 16), 'xor x, 0x%X' % (poly & 0xFFFF))
            c.label(end)
        c.e('ret')

    def feed(self, width, var):
        """The LA data in X goes into the CRC. X and Y are lost."""
        c = self.c
        if self.wide():
            c.e('ld y, [{%sH}]' % var, 'xor y, x', 'ld x, [{%sL}]' % var, 'call crc_%d' % width,
                'st y, [{%sH}]' % var, 'st x, [{%sL}]' % var)
            c.spend(7 * width + 1)
        else:
            c.e('ld y, [{%s}]' % var, 'xor y, x', 'call crc_%d' % width, 'st y, [{%s}]' % var)
            c.spend(3 * width + 1)

    def parity_step(self):
        """call parity: bit 0 of Y is the parity of X. X is lost."""
        if self.s['wrap'] and self.s['wrap']['parity']:
            c = self.c
            c.label('parity')
            c.e('mov y, x', 'shr y, 8', 'xor y, x', 'mov x, y', 'shr y, 4', 'xor y, x', 'mov x, y',
                'shr y, 2', 'xor y, x', 'mov x, y', 'shr y, 1', 'xor y, x', 'ret')

    def reset_check(self, d):
        c, k = self.c, self.check
        if not k:
            return
        if k['type'] != 'crc':
            c.e('set x, %d' % k['init'], 'st x, [{%sSUM}]' % d)
        elif self.wide():
            init = self.constants()[1]
            c.e('set x, 0x%X' % (init >> 16), 'st x, [{%sCRCH}]' % d,
                'set x, 0x%X' % (init & 0xFFFF), 'st x, [{%sCRCL}]' % d)
        else:
            c.e('set x, 0x%X' % self.constants()[1], 'st x, [{%sCRC}]' % d)

    def total(self, kind, d):
        """X, a value, goes into the sum."""
        self.c.e('ld y, [{%sSUM}]' % d, ('add' if kind == 'sum' else 'xor') + ' y, x',
                 'st y, [{%sSUM}]' % d)

    def finish_check(self, d):
        """The check as the wire carries it: one unit RA in X, or, for a wide CRC,
        two in {dEXP0} and {dEXP1}."""
        c, k = self.c, self.check
        w = k['bits']
        if k['type'] != 'crc':
            c.e('ld x, [{%sSUM}]' % d, 'xor x, 0x%X' % k['xorout'])
            if k['order'] == 'lsb':
                c.e('mov x, ::x', *(['shr x, %d' % (16 - w)] if w < 16 else []))
            elif w < 16:
                c.e('and x, 0x%X' % ((1 << w) - 1))
            return
        out = self.constants()[2]
        if not self.wide():
            c.e('ld x, [{%sCRC}]' % d, 'xor x, 0x%X' % out)
            if k['order'] == 'lsb':
                c.e('mov x, ::x')
            elif w < 16:
                c.e('shr x, %d' % (16 - w))
            return
        c.e('ld y, [{%sCRCH}]' % d, 'ld x, [{%sCRCL}]' % d, 'xor y, 0x%X' % (out >> 16),
            'xor x, 0x%X' % (out & 0xFFFF), 'in y, 16', 'in x, 16')
        parts = sheets.split(w, self.k)
        right = d == 'T'                                # the sender's OSR goes right
        turned = (k['order'] == 'lsb') != right
        c.e('mov osr, ::isr' if turned else 'mov osr, isr')
        if k['order'] == 'lsb' and w < 32:
            c.e('out null, %d' % (32 - w))
        for i, part in enumerate(parts):
            c.e('out x, %d' % part)
            if right:
                c.e('mov x, ::x', *(['shr x, %d' % (16 - part)] if part < 16 else []))
            c.e('st x, [{%sEXP%d}]' % (d, i))

    # ------------------------------------------------------------ the sender
    def chips_of(self, b):
        """The chips of a unit of b bits, cut into words of at most 32."""
        if self.native:
            return [b]
        symbols, most = b // self.k, 32 // self.n
        return [self.n * min(most, symbols - i) for i in range(0, symbols, most)]

    def encoder(self, b):
        """call enc_B: the RA unit in ISR becomes words at {TPTR}."""
        c, k, n = self.c, self.k, self.n
        c.label('enc_%d' % b)

        def keep():
            c.e('ld x, [{TPTR}]', 'st osr, [x++]', 'st x, [{TPTR}]')

        if self.native:
            if self.negate:
                c.e('mov isr, ~isr')
            c.e('mov osr, ::isr', 'out null, %d' % (32 - b))
            keep()
        elif not self.fixed:                            # LA, encoded while it is sent
            c.e('mov x, isr', *(['shl x, %d' % (16 - b)] if b < 16 else []))
            c.e('mov osr, x')
            keep()
        else:
            parts = self.chips_of(b)
            if len(parts) > 1:
                c.e('st isr, [{TUNIT}]')
            left = b
            for chips in parts:
                bits = chips // n * k
                left -= bits
                if len(parts) > 1:
                    if left:
                        c.e('ld x, [{TUNIT}]', 'shr x, %d' % left, 'mov isr, null', 'in x, %d' % bits)
                    else:
                        c.e('ld isr, [{TUNIT}]')
                c.e('mov osr, ::isr', 'out null, %d' % (32 - bits), 'mov isr, null', 'ld y, [{TSTATE}]')
                loop = c.label()
                c.e('out x, %d' % k, 'add x, y', 'ld xy, [x + {ENC}]', 'in x, %d' % n, 'jmp !osre, ' + loop,
                    'st y, [{TSTATE}]', 'mov osr, ::isr')
                if chips < 32:
                    c.e('out null, %d' % (32 - chips))
                keep()
        c.e('ret')

    def tx_unit(self, i, f, w, ready=False):
        """X is the value of the unit, or, if ready, the unit itself, RA."""
        c, wrap = self.c, self.s['wrap']
        kind = None if ready else self.covered(i, f)
        white_it = f['type'] == 'payload' and self.s['whiten']
        if not ready:
            if kind in ('sum', 'xor'):
                self.total(kind, 'T')
            shift = 16 - w
            if f['order'] == 'lsb':
                c.e('mov x, ::x')
            elif shift:
                c.e('shl x, %d' % shift)
            if kind == 'crc':
                c.e('st x, [{TKEEP}]')
                self.feed(w, 'TCRC')
                c.e('ld x, [{TKEEP}]')
            if shift:
                c.e('shr x, %d' % shift)
            if white_it:
                c.e('ld y, [{TWP}]', 'ld y, [y + 0]', 'xor x, y', 'ld y, [{TWP}]', 'add y, 1', 'st y, [{TWP}]')
        c.e('mov isr, null')
        if wrap and wrap['before']:
            c.e('set y, %d' % int(wrap['before'], 2), 'in y, %d' % len(wrap['before']))
        c.e('in x, %d' % w)
        if wrap and wrap['parity']:
            c.e('call parity')
            if wrap['parity'] == 'odd':
                c.e('xor y, 1')
            c.e('in y, 1')
        if wrap and wrap['after']:
            c.e('set y, %d' % int(wrap['after'], 2), 'in y, %d' % len(wrap['after']))
        c.e('call enc_%d' % sheets.unit_bits(self.s, w))

    def feed_lane(self, chips):
        for i in range(0, chips, 16):
            self.c.e('out lane, %d' % min(16, chips - i))

    def sender(self):
        c, s = self.c, self.s
        mode = 1 | self.codec << 5 | self.inverted << 11
        c.label('tx')
        c.e('lane sel %d' % TX, 'lane mode %d' % (mode & ~1), 'lane mode %d' % mode)
        c.label('tx_next')
        c.e('pull block', 'mov x, osr', 'st x, [{TN}]', 'st x, [{TCNT}]')
        c.e('set x, {TXIN}', 'st x, [{TSRC}]', 'set x, {ENTRIES}', 'st x, [{TPTR}]')
        if not self.native and self.fixed:
            c.e('set x, %d' % (self.start << self.k), 'st x, [{TSTATE}]')
        if s['whiten']:
            c.e('set x, {WHITE}', 'st x, [{TWP}]')
        self.reset_check('T')
        for i, f in enumerate(s['fields']):
            t, w = f['type'], f['bits']
            if t == 'const':
                c.e('set x, %d' % f['value'])
                self.tx_unit(i, f, w)
            elif t == 'length':
                c.e('ld x, [{TN}]', 'add x, %d' % f['add'])
                self.tx_unit(i, f, w)
            elif t in ('user', 'payload'):
                loop = c.label()
                c.e('ld y, [{TSRC}]', 'ld x, [y++]', 'st y, [{TSRC}]')
                self.tx_unit(i, f, w)
                if t == 'payload':
                    c.e('ld x, [{TCNT}]', 'sub x, 1', 'st x, [{TCNT}]', 'jmp !z, ' + loop)
            else:
                self.finish_check('T')
                for part, size in enumerate(sheets.split(w, self.k)):
                    if self.wide():
                        c.e('ld x, [{TEXP%d}]' % part)
                    self.tx_unit(i, f, size, ready=True)
        # The whole frame is in memory. Now the wire.
        head = s['head']
        if self.codec:                                  # NRZI: 1 where nothing changes
            head = ''.join('01'[a == b] for a, b in zip('1' + head, head))
        for i in range(0, len(head), 32):
            part = head[i:i + 32]
            c.words('HEAD%d' % i, [low_first(part)])
            c.e('ld osr, [{HEAD%d}]' % i)
            if s['stuff'] and i + 32 >= len(head):      # its last bit counts for the stuffing
                self.feed_lane(len(part) - 1)
                c.e('lane mode %d' % (mode | 16), 'out lane, 1')
            else:
                self.feed_lane(len(part))
        c.e('set x, {ENTRIES}')
        if not self.fixed:
            c.e('st x, [{TPTR}]', 'ld x, [{TN}]', 'st x, [{TCNT}]')
        for f, w in sheets.units(s):
            loop = None
            if f['type'] == 'payload':
                if self.fixed:
                    c.e('ld y, [{TN}]', 'sub y, 1')
                loop = c.label()
            if self.fixed:
                for chips in self.chips_of(sheets.unit_bits(s, w)):
                    c.e('ld osr, [x++]')
                    self.feed_lane(chips)
                if loop:
                    c.e('jmp y--, ' + loop)
            else:
                c.e('ld y, [{TPTR}]', 'ld x, [y++]', 'st y, [{TPTR}]')
                c.e('set y, %d' % (sheets.unit_bits(s, w) - 1), 'call pulses')
                if loop:
                    c.e('ld y, [{TCNT}]', 'sub y, 1', 'st y, [{TCNT}]', 'jmp !z, ' + loop)
        ticks = int(s['gap'] * self.chip_ticks) + 3
        turns = ticks // 60000 + 1
        c.e('wait 1 lane 0', 'lane mode %d' % mode, 'set y, %d' % (turns - 1),
            'set x, %d' % -(-ticks // turns))
        loop = c.label()
        c.e('wait ticks', 'jmp y--, ' + loop, 'push noblock', 'jmp tx_next')
        for b in sorted({sheets.unit_bits(s, w) for _, w in sheets.units(s)}):
            self.encoder(b)
        if not self.fixed:
            c.label('pulses')                           # Y + 1 bits from the top of X
            one = c.new()
            c.e('shl x, 1', 'jmp c, ' + one)
            for v in (0, 1):
                chips = self.table[0][v][0]
                if v:
                    c.label(one)
                c.words('PULSE%d' % v, [low_first(chips)])
                c.e('ld osr, [{PULSE%d}]' % v, 'out lane, %d' % len(chips), 'jmp y--, pulses', 'ret')
        self.sender_speed()
        for name in ('TN', 'TCNT', 'TSRC', 'TPTR', 'TSTATE', 'TWP', 'TKEEP', 'TUNIT', 'TEXP0', 'TEXP1') + \
                self.check_words('T'):
            c.words(name, [0])
        c.words('TXIN', [0] * (self.users + self.most))
        count = sum(len(self.chips_of(sheets.unit_bits(s, w))) if self.fixed else 1
                    for f, w in sheets.units(s) for _ in range(self.most if f['type'] == 'payload' else 1))
        c.words('ENTRIES', [0] * count)
        if not self.native and self.fixed:
            words = []
            for row in self.table:
                for v in range(1 << self.k):            # the first bit is the lowest here
                    chips, after = row[reverse(v, self.k)]
                    words.append(int(chips, 2) | after << self.k + 16)
            c.words('ENC', words)

    def check_words(self, d):
        if not self.check:
            return ()
        if self.check['type'] != 'crc':
            return (d + 'SUM',)
        return (d + 'CRCH', d + 'CRCL') if self.wide() else (d + 'CRC',)

    def sender_speed(self):
        """The lane must not run empty inside a frame."""
        for _, w in sheets.units(self.s):
            b = sheets.unit_bits(self.s, w)
            if self.fixed:
                need = [(5, chips) for chips in self.chips_of(b)]
            else:
                need = [(6 * b + 17, b * min(len(c) for c, _ in self.table[0]))]
            for ticks, chips in need:
                if ticks > chips * self.chip_ticks * .98:
                    raise DoesNotFit('speed: the sender needs %d ticks for %d chips of %.2f' % (
                        ticks, chips, self.chip_ticks))

    # ------------------------------------------------------------ the receiver
    def symbol(self, step=1):
        """step symbols from the lane to the low end of ISR. Y is the line state, X and
        OSR are lost."""
        c = self.c
        if not self.tree:
            c.e('mov osr, isr', 'mov isr, y')
            c.read(self.n * step)
            c.e('mov x, isr', 'ld xy, [x + {DEC%d}]' % step, 'mov isr, osr', 'in x, %d' % (self.k * step))
            return
        c.e('mov osr, isr')
        events, c.events = c.events, None
        loop = c.label()
        c.e('mov isr, y')
        c.read(1)
        c.e('mov x, isr', 'ld xy, [x + {DEC1}]', 'jmp !x, ' + loop)
        c.events = events
        for _ in range(len(self.table[0][self.path][0]) if events is not None else 0):
            events += [['work', 1], ['in', 1], ['work', 4]]
        c.e('mov isr, osr', 'in x, 1')

    def steps(self, b):
        symbols = b // self.k
        return [self.step] * (symbols // self.step) + [symbols % self.step] * (symbols % self.step > 0)

    def rx_bits(self, b):
        """The next b bits, LA in OSR."""
        c = self.c
        if self.native:
            c.read(b)
            if self.negate:
                c.e('mov isr, ~isr')
            c.e('mov osr, ::isr')
            return
        for step in self.steps(b):
            if self.inline:
                self.symbol(step)
            else:
                c.e('call symbol')
                lines, c.lines = c.lines, []            # only for its cost
                self.symbol(step)
                c.lines = lines
                c.spend(1)
        c.e('in null, %d' % (32 - b), 'mov osr, isr')

    def expect(self, value, bits):
        """Drops the frame if the next bits differ."""
        self.c.e('out x, %d' % bits, 'cmp x, %d' % value, 'jmp !z, rx_drop')

    def rx_unit(self, i, f, w, part=None):
        c, s, wrap = self.c, self.s, self.s['wrap']
        t = f['type']
        kind = self.covered(i, f)
        white_it = t == 'payload' and s['whiten']
        self.rx_bits(sheets.unit_bits(s, w))
        busy = kind or white_it or t in ('user', 'payload') or t in sheets.CHECKS or wrap and wrap['parity']
        if busy and self.stateful:
            c.e('st y, [{RSTATE}]')
        if wrap and wrap['before']:
            self.expect(int(wrap['before'], 2), len(wrap['before']))
        c.e('out x, %d' % w)
        if wrap and (wrap['parity'] or wrap['after']):
            c.e('mov isr, x')
            if wrap['parity']:
                c.e('call parity')
                c.spend(13)
                c.e('out x, 1', 'xor y, x', 'and y, 1')
                c.e('cmp y, %d' % (wrap['parity'] == 'odd'), 'jmp !z, rx_drop')
            if wrap['after']:
                self.expect(int(wrap['after'], 2), len(wrap['after']))
            c.e('mov x, isr')
        if t in sheets.CHECKS:
            c.e('ld y, [{REXP%d}]' % part, 'cmp x, y', 'jmp !z, rx_drop')
        else:
            if white_it:
                c.e('ld y, [{RWP}]', 'ld y, [y + 0]', 'xor x, y', 'ld y, [{RWP}]', 'add y, 1', 'st y, [{RWP}]')
            if kind == 'crc':
                c.e('mov osr, x', *(['shl x, %d' % (16 - w)] if w < 16 else []))
                self.feed(w, 'RCRC')
                c.e('mov x, osr')
            if f['order'] == 'lsb' and w > 1:
                c.e('mov x, ::x', *(['shr x, %d' % (16 - w)] if w < 16 else []))
            if kind in ('sum', 'xor'):
                self.total(kind, 'R')
            if t == 'const':
                c.e('cmp x, %d' % f['value'], 'jmp !z, rx_drop')
            elif t == 'length':
                if f['add']:
                    c.e('sub x, %d' % f['add'])
                c.e('jmp !x, rx_drop', 'cmp x, %d' % (self.most + 1), 'jmp c, rx_drop', 'st x, [{RCNT}]')
            else:
                c.e('mov osr, x', 'ld y, [{RPTR}]', 'st osr, [y++]', 'st y, [{RPTR}]')
        if busy and not self.native:
            c.e('ld y, [{RSTATE}]' if self.stateful else 'set y, 0')

    def decode_table(self, step):
        """The words of {DECn}, n symbols at a time. Chips that are no symbol lead to a state that never
        ends, so one look at the end of the frame is enough."""
        if not self.tree:
            n, last = self.n, len(self.table)
            rows = [[('', 0, s)] for s in range(last)]  # chips, value and state after them
            for _ in range(step):
                rows = [[(a + chips, v << self.k | w, after) for a, v, s in row
                         for w, (chips, after) in enumerate(self.table[s])] for row in rows]
            words = [[last << 16] * (1 << n * step) for _ in range(last + 1)]
            for s, row in enumerate(rows):
                for chips, v, after in row:
                    words[s][low_first(chips)] = v | after << 16
            if len(self.table[0]) == 1 << n:            # any chips are a symbol
                last, words = None, words[:-1]
            return last, [w for row in words for w in row]
        # Symbols of many lengths: a tree, one chip at a time. X = 2 + bit at its end
        nodes = {''}
        for chips, _ in self.table[0]:
            nodes |= {chips[:i] for i in range(len(chips))}
        nodes = sorted(nodes, key=lambda x: (len(x), x))
        last = len(nodes)
        ends = {chips: v for v, (chips, _) in enumerate(self.table[0])}
        words = []
        for node in nodes:
            for chip in '01':
                path = node + chip
                words.append(2 | ends[path] if path in ends else
                             nodes.index(path) << 16 if path in nodes else 2 | last << 16)
        return last, words + [2 | last << 16] * 2

    def receiver(self):
        c, s = self.c, self.s
        if not self.native:
            for step in {n for _, w in sheets.units(s) for n in self.steps(sheets.unit_bits(s, w))}:
                last, words = self.decode_table(step)
                c.words('DEC%d' % step, words)
            self.stateful = len(self.table) > 1 or last is not None
        else:
            last, self.stateful = None, False
        mode = 2 | bool(s['stuff']) << 4 | self.codec << 5 | 1 << 8 | self.inverted << 10
        c.label('rx')
        c.e('lane sel %d' % RX, 'lane mode %d' % mode)
        c.e('jmp rx_frame')
        c.label('rx_drop')                              # the rest of a bad frame goes by
        c.e('wait 1 lane 5')
        c.label('rx_frame')
        c.e('lane rx arm')
        c.e('ld x, [{RCUR}]', 'st x, [{RPTR}]')
        if s['whiten']:
            c.e('set x, {WHITE}', 'st x, [{RWP}]')
        self.reset_check('R')
        if self.payload['fixed']:
            c.e('set x, %d' % self.most, 'st x, [{RCNT}]')
        if not self.native:
            c.e('set y, %d' % self.start)
        c.e('wait 1 lane 3')                            # the head
        path = [[], [], []]                             # before, in and after the payload
        for i, f in enumerate(s['fields']):
            t = f['type']
            c.events = path[1 if t == 'payload' else 2 if path[1] else 0]
            if t == 'payload':
                loop = c.label()
            if t in sheets.CHECKS:
                if self.stateful:
                    c.e('st y, [{RSTATE}]')
                self.finish_check('R')
                if not self.wide():
                    c.e('st x, [{REXP0}]')
                if not self.native:
                    c.e('ld y, [{RSTATE}]' if self.stateful else 'set y, 0')
                for part, size in enumerate(sheets.split(f['bits'], self.k)):
                    self.rx_unit(i, f, size, part)
            else:
                self.rx_unit(i, f, f['bits'])
            if t == 'payload':
                c.e('ld x, [{RCNT}]', 'sub x, 1', 'st x, [{RCNT}]', 'jmp !z, ' + loop)
        c.events = path[2]
        if last is not None:
            c.e('cmp y, %d' % last, 'jmp z, rx_drop')
        # A good frame: tell the host where its values are, and take the other buffer
        c.e('ld x, [{RCUR}]', 'ld y, [{RPTR}]', 'in y, 16', 'in x, 16', 'push noblock',
            'ld y, [{RALT}]', 'st x, [{RALT}]', 'st y, [{RCUR}]', 'jmp ' + self.after)
        c.events = None
        if not self.native and not self.inline:
            c.label('symbol')
            self.symbol()
            c.e('ret')
        for name in ('RPTR', 'RCNT', 'RSTATE', 'RWP', 'REXP0', 'REXP1') + self.check_words('R'):
            c.words(name, [0])
        return path

    def budget(self, path):
        """Follows the slowest path against the chips as they arrive."""
        before, loop, after = path
        for n in {1, 2, self.most} if not self.payload['fixed'] else {self.most}:
            if n > self.most:
                continue
            time, taken = 2., 0                         # ticks since the head
            for what, much in before + loop * n + after:
                if what == 'work':
                    time += much
                    continue
                waiting = time / self.chip_ticks * 1.006 - taken
                if waiting > LANE_ROOM:
                    raise DoesNotFit('speed: %d chips would wait in the lane of the receiver' % waiting)
                taken += much
                time = max(time, taken * self.chip_ticks + 2) + 1
            if time + 12 > (taken + self.s['gap'] - 2 - self.before) * self.chip_ticks * .994:
                raise DoesNotFit('speed: the receiver is not ready for the next frame')
        if (self.idle_chips + 2 + self.before) * self.chip_ticks + 4 > self.s['gap'] * self.chip_ticks * .994:
            raise DoesNotFit('gap: too short to find the end of a bad frame')

    # ------------------------------------------------------------ all of it
    def build(self):
        s, c = self.s, self.c
        paths = []
        self.path = 0
        self.sender()
        lines, data = list(c.lines), list(c.data)
        for self.path in ((0, 1) if self.tree else (0,)):  # all bits 0, all bits 1
            c.lines, c.data = list(lines), list(data)
            paths.append(self.receiver())
        self.crc_step()
        self.parity_step()
        if s['whiten']:
            w = self.payload['bits']
            bits = white(s['whiten'], w * self.most)
            c.words('WHITE', [int(bits[i:i + w], 2) for i in range(0, len(bits), w)])
        size = self.users + self.most
        c.words('RXA', [0] * size)
        c.words('RXB', [0] * size)
        c.words('RCUR', [0])
        c.words('RALT', [0])
        for path in paths:
            self.budget(path)
        program, places, words, code = c.assemble()
        words[places['RCUR'] - code] = places['RXA']
        words[places['RALT'] - code] = places['RXB']
        b = Build()
        b.words = list(program.words) + words
        b.code, b.text = code, '\n'.join(c.lines)
        b.txin, b.users, b.most = places['TXIN'], self.users, self.most
        b.inline, b.step = self.inline, self.step
        labels = program.labels
        b.writes = self.writes(b, labels)
        return b

    def writes(self, b, labels):
        s = self.s
        config = dict(wrap_bottom=0, wrap_top=0x3FF, side_count=0)
        out = [(0, b.words)]
        out.append((host.xbar_out_addr(0), [host.route(host.src_lane(TX))]))
        out.append((host.X_LANE_IN, [host.lane_input_selects(lane1_p=host.in_pin_ui(0))]))
        kind = 0
        if s['stuff']:
            kind = {'both': 2, 'ones': 0, 'zeros': 1}[s['stuff']['kind']]
            if kind < 2 and self.negate:
                kind ^= 1
        ctrl = host.lane_ctrl(0, False, s['stuff']['n'] if s['stuff'] else 0, kind, self.idle_chips)
        mark, head = s['mark'], '1' * 17 + s['head']        # the lane idles at 1
        if self.codec:
            head = ''.join('01'[a == b] for a, b in zip(head, head[1:]))
        for lane in (TX, RX):
            out.append((host.lane_addr(lane, host.L_DIV), [self.ldiv]))
            out.append((host.lane_addr(lane, host.L_CTRL), [ctrl]))
        out.append((host.lane_addr(RX, host.L_SYNC), [host.lane_sync(int(head[-mark:], 2), mark)]))
        for engine, label in ((TX, 'tx'), (RX, 'rx')):
            words = host.cfg_words(dict(config, entry=labels[label]), 0x100, out_right=engine == TX,
                                   in_right=False)
            out.append((host.engine_addr(engine, host.CFG0), words))
        for engine in (RX, TX):
            out.append((host.engine_addr(engine, host.CONTROL), [host.CTRL_START]))
        return out


def build(sheet):
    """The shortest program that is fast enough. The faster ones take more memory."""
    c = Compiler(sheet)
    try:
        return c.build()
    except DoesNotFit as e:
        why = e
    steps = [n for n in range(1, 9) if n == 1 or not c.tree and n * c.n <= 8]
    for step in steps if not c.native else []:
        try:
            return Compiler(sheet, True, step).build()
        except DoesNotFit as e:
            if str(e).startswith('speed'):              # rather than the memory
                why = e
    raise why


def main():
    if len(sys.argv) == 3:
        from .draw import draw
        sheet, _ = draw(sys.argv[1], int(sys.argv[2]))
    else:
        with open(sys.argv[1]) as f:
            sheet = sheets.check(json.load(f))
    b = build(sheet)
    print('\n'.join('; ' + line for line in sheets.text(sheet).split('\n')))
    print('; %d instructions, %d words in all. TXIN is at %d' % (b.code, len(b.words), b.txin))
    print(b.text)


if __name__ == '__main__':
    main()
