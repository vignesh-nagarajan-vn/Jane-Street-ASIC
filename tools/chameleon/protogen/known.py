"""Data sheets of protocols that exist, so that somebody else can judge.

    python3 -m chameleon.protogen.known         # from tools/: on the chip's RTL

Ten protocols of this repository's library, written again as data sheets and put
through the same compiler and the same bench as the random ones, at their real
rates. In addition sigrok reads the wire that the chip drives. That checks what the
random protocols cannot: that the format, the judge and the compiler mean the same
as the rest of the world. They add nothing to any count of protocols.
"""
import argparse
import concurrent.futures
import os

from .. import oracle
from . import bench, sheet as sheets, wire


def field(kind, bits, order='lsb', **more):
    return dict(type=kind, bits=bits, order=order, **more)


def units(n, bits=8, order='lsb', fixed=True):
    return field('payload', bits, order, max=n, fixed=fixed)


def sheet(chip_rate, idle, gap, head, zero, one, fields, mark=16, **more):
    s = dict(chip_rate=chip_rate, idle=idle, gap=gap, head=head, mark=mark,
             code=dict(name='table', bits=1, table=[[[zero, 0], [one, 0]]]),
             stuff=None, wrap=None, whiten=None, fields=fields)
    s.update(more)
    return sheets.check(s)


def uart(parity=None, stop='1'):
    return dict(before='0', after=stop, parity=parity)


def annotations(name, samples, rate, channel, options=None, below=None):
    if below:
        data = oracle.decode('uart', samples, rate, {'rx': 0}, below)
        return oracle.decode_stacked(name, data, options, annotations=True)
    return oracle.decode(name, samples, rate, {channel: 0}, options, annotations=True)


def texts(notes, *rows):
    return [t[0] for _, _, (row, t) in notes if row in rows]


# Each entry: the sheet, values(rng) -> (user, payload), what sigrok reads from
# samples at a rate, and what it should read for a frame

def nec():
    def values(rng):
        a, c = rng.randrange(256), rng.randrange(256)
        return [], [a, a ^ 255, c, c ^ 255]

    def read(samples, rate):
        cls = oracle.get_decoder('ir_nec')              # it writes samplenum: allow that
        if not getattr(cls.samplenum, 'fset', None):
            def get(self):
                at, value = self.__dict__.get('_put', (None, None))
                return value if at == self.input.samplenum else self.input.samplenum

            def put(self, value):
                self.__dict__['_put'] = self.input.samplenum, value
            cls.samplenum = property(get, put)
        notes = annotations('ir_nec', samples, rate, 'ir', {'polarity': 'active-high', 'extended': 'no'})
        return [int(t[0].split('0x')[1], 16) for _, _, (_, t) in notes
                if t[0].startswith(('Address', 'Command')) and '0x' in t[0]]

    # A bit is a pause and the mark after it, so that its end shows which bit it is
    return sheet(1e6 / 562.5, 0, 40, '1' * 16 + '0' * 8 + '1', '01', '0001', [units(4)], max_run=16), values, read, lambda u, p: p


def sirc():
    def read(samples, rate):
        notes = annotations('ir_sirc', samples, rate, 'ir', {'polarity': 'active-high'})
        return [int(t[-1].split(':')[-1], 16) for _, _, (row, t) in notes if row in (4, 5)]

    return sheet(1e6 / 600, 0, 40, '11110', '10', '110', [field('user', 7), units(1, 5)], mark=8), \
        lambda rng: ([rng.randrange(128)], [rng.randrange(32)]), read, lambda u, p: u + p


def rc5():
    def read(samples, rate):
        notes = annotations('ir_rc5', samples, rate, 'ir', {'protocol': 'extended'})
        out = []
        for _, _, (row, t) in notes:
            if row in (3, 4):
                out.append(row - 3)
            elif row in (5, 6) and not t[0].startswith('CMD[6]'):
                out.append(int(t[0].split(':')[1].split()[0]))
        return out

    return sheet(1e6 / 889, 1, 40, '010', '01', '10', [field('user', 1), field('user', 5, 'msb'),
                 units(1, 6, 'msb')], mark=8), \
        lambda rng: ([rng.randrange(2), rng.randrange(32)], [rng.randrange(64)]), read, lambda u, p: u + p


def dali():
    def read(samples, rate):
        notes = annotations('dali', samples, rate, 'dali')
        return [int(t.split(': ')[1], 16) for t in texts(notes, 7) if t.startswith('Raw')]

    return sheet(2400, 1, 30, '01', '10', '01', [field('user', 8, 'msb'), units(1, 8, 'msb')], mark=8), \
        lambda rng: ([rng.randrange(256)], [rng.randrange(256)]), read, lambda u, p: u + p


def dsi():
    def read(samples, rate):
        notes = annotations('dsi', samples, rate, 'dsi', {'polarity': 'active-low'})
        return [int(t.split(': ')[1], 16) for t in texts(notes, 3) if not t.startswith('Startbit')]

    return sheet(1200, 1, 30, '0', '10', '01', [units(1, 8, 'msb')], mark=8), \
        lambda rng: ([], [rng.randrange(256)]), read, lambda u, p: p


def lin():
    def values(rng):
        ident, data = rng.randrange(60), [rng.randrange(256) for _ in range(8)]
        bit = [ident >> n & 1 for n in range(6)]
        ident |= (bit[0] ^ bit[1] ^ bit[2] ^ bit[4]) << 6 | (1 ^ bit[1] ^ bit[3] ^ bit[4] ^ bit[5]) << 7
        total = ident
        for b in data:                                  # the carry comes around: not in the format
            total += b
            total = (total & 255) + (total >> 8)
        return [ident], data + [total ^ 255]

    def read(samples, rate):
        notes = annotations('lin', samples, rate, 'rx', None, dict(baudrate=19200))
        out = []
        for t in texts(notes, 0, 1):
            if t.startswith('ID'):
                out.append([int(t[4:6], 16), t.endswith('(ok)')])
            elif '0x' in t:
                out[-1].append(int(t.split('0x')[1], 16))
        return sum(out, [])

    return sheet(19200, 1, 40, '0' * 13 + '1' + '0101010101', '0', '1',
                 [field('user', 8), units(9)], wrap=uart(), max_run=13), values, read, \
        lambda u, p: [u[0] & 63, True] + p


def dmx512():
    """24 channels. The end of a packet with fewer is a silence: not in the format."""
    def read(samples, rate):
        import sigrokdecode as srd
        data = oracle.decode('uart', samples, rate, {'rx': 0}, dict(baudrate=250000, stop_bits=2.0))
        cls = oracle.get_decoder('dmx512')
        dec, out = cls(), []
        dec.options = {o['id']: o['default'] for o in cls.options}
        dec.add_callback(srd.OUTPUT_ANN, None, lambda s, e, d: out.append(d))
        dec.reset()
        dec.metadata(srd.SRD_CONF_SAMPLERATE, rate)     # it measures the break
        dec.start()
        for item in data:
            dec.decode(*item)
        return [int(t[-1]) for _, t in out if t[0].startswith(('STARTCODE', 'DATABYTE'))]

    return sheet(250000, 1, 40, '0' * 22 + '11', '0', '1',
                 [field('const', 8, value=0), units(24)], wrap=uart(stop='11'), max_run=22), \
        lambda rng: ([], [rng.randrange(256) for _ in range(24)]), read, lambda u, p: [0] + p


def sbus():
    """Sixteen servo channels of 11 bits in 22 bytes, on an inverted UART."""
    def read(samples, rate):
        notes = annotations('sbus_futaba', samples, rate, 'rx', dict(prop_val_min=0, prop_val_max=2047),
                            dict(baudrate=100000, parity='even', stop_bits=2.0, invert_rx='yes'))
        cls = oracle.get_decoder('sbus_futaba')
        row = [a[0] for a in cls.annotations].index('proportional')
        return [int(t) for t in texts(notes, row)]

    def channels(u, p):
        value = int.from_bytes(bytes(p), 'little')
        return [value >> 11 * n & 2047 for n in range(16)]

    return sheet(100000, 0, 40, '100001111100', '1', '0', [units(22), field('user', 8), field('const', 8, value=0)],
                 mark=12, wrap=uart('even', '11'), max_run=11), \
        lambda rng: ([rng.randrange(16)], [rng.randrange(256) for _ in range(22)]), read, channels


def cec():
    """Broadcast messages of three blocks. The last two bits of a block are EOM and ACK."""
    def values(rng):
        data = [rng.randrange(256) for _ in range(2)]
        return [(rng.randrange(16) << 4 | 15) << 2 | 1], \
            [b << 2 | (n == len(data) - 1) << 1 | 1 for n, b in enumerate(data)]

    def read(samples, rate):
        return [int(b, 16) for t in texts(annotations('cec', samples, rate, 'cec'), 7) for b in t.split(':')]

    return sheet(1e6 / 300, 1, 60, '0' * 12 + '111', '00000111', '00111111',
                 [field('user', 10, 'msb'), units(2, 10, 'msb')], max_run=12), \
        values, read, lambda u, p: [b >> 2 for b in u + p]


def qi():
    """The Control Error packet of a phone on a charger. Its header is in the head."""
    s = dict(idle=0, head='', stuff=None, wrap=None)
    level = 0
    for bit in '1' * 11 + '0' + '11000000' + '1' + '1':     # preamble, then 0x03 with odd parity
        a = 1 - level
        level = a ^ (bit == '1')
        s['head'] += '%d%d' % (a, level)
    s = sheet(4000, 0, 40, s['head'], '', '', [units(1), field('xor', 8, init=3, xorout=0, start=0)],
              wrap=uart('odd'), code=dict(name='biphase', bits=1, level=True, table=[
                  [['11', 1], ['10', 0]], [['00', 0], ['01', 1]]]))

    def read(samples, rate):
        notes = annotations('qi', samples, rate, 'qi')
        return [int(b, 16) for b in texts(notes, 4)] + texts(notes, 6)

    return s, lambda rng: ([], [rng.randrange(1, 100)]), read, lambda u, p: [3] + p + [3 ^ p[0]]


ALL = dict(ir_nec=nec, ir_sirc=sirc, ir_rc5=rc5, dali=dali, dsi=dsi, lin=lin, dmx512=dmx512,
           sbus_futaba=sbus, cec=cec, qi=qi)
PER_CHIP = 40


def judge(name, chips, frames):
    """None, or how sigrok reads something else from the chips. chips: PER_CHIP
    samples for each chip."""
    s, _, read, say = ALL[name]()
    got = read(chips, s['chip_rate'] * PER_CHIP)
    want = [v for f in frames for v in say(*f)]
    if name == 'qi':
        want += ['Checksum OK'] * len(frames)
        order = lambda v: isinstance(v, str)
        got, want = sorted(got, key=order), sorted(want, key=order)
    return None if got == want else 'sigrok reads %s, not %s' % (got, want)


def sampled(edges, chip_rate):
    step = bench.CLOCK / chip_rate / PER_CHIP
    out, level, n = [], edges[0][1], 0
    for clock, after in edges[1:]:
        while n * step < clock:
            out.append(level)
            n += 1
        level = after
    return [out[0]] * 100 * PER_CHIP + out + [level] * 100 * PER_CHIP


def test_wire(name, rng):
    """The judge's own frames, without a chip, read by sigrok."""
    s, values, _, _ = ALL[name]()
    frames = [values(rng) for _ in range(4)]
    idle = str(s['idle'])
    line = idle * 100 + (idle * s['gap']).join(wire.send(s, *f) for f in frames) + idle * 100
    return judge(name, [int(c) for c in line for _ in range(PER_CHIP)], frames)


def main():
    a = argparse.ArgumentParser()
    a.add_argument('names', nargs='*', default=list(ALL))
    a.add_argument('--build', default=os.path.join(bench.HERE, 'build'))
    o = a.parse_args()
    exe = bench.verilate(o.build)

    def one(name):
        s, values, _, _ = ALL[name]()
        return bench.trial(bench.Chip(exe), s, name, values=lambda s, rng: values(rng),
                           look=lambda wave, frames: judge(name, sampled(wave, s['chip_rate']), frames))

    with concurrent.futures.ThreadPoolExecutor(os.cpu_count()) as pool:
        rows = dict(zip(o.names, pool.map(one, o.names)))
    for name, row in rows.items():
        print('%-12s %-8s %s' % (name, row['result'], row.get('sending') or row.get('receiving') or
                                 row.get('why') or '%d words' % row['words']))
    return any(r['result'] != 'pass' for r in rows.values())


if __name__ == '__main__':
    raise SystemExit(main())
