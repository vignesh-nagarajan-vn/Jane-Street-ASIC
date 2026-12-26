"""A protocol from a random number. Every choice and its weight is in this file.

    python3 -m chameleon.protogen.draw KEY [INDEX]      # from tools/

The numbers come from SHA-256 of 'key/index/count', so any language can repeat
them. The family of the line code is drawn once. The rest is drawn again, as a whole,
until sheet.check() finds no broken rule. No compiler and no chip is asked.
"""
import hashlib
import math
import sys

from . import sheet as sheets


class Stream:
    def __init__(self, name):
        self.name, self.count = name, 0

    def below(self, n):
        digest = hashlib.sha256(('%s/%d' % (self.name, self.count)).encode()).digest()
        self.count += 1
        return int.from_bytes(digest, 'big') % n

    def between(self, a, b):
        return a + self.below(b - a + 1)

    def pick(self, items):
        return items[self.below(len(items))]

    def chance(self, percent):
        return self.below(100) < percent

    def chips(self, n):
        return ''.join(self.pick('01') for _ in range(n))


# Line codes. Weights in percent.
CODES = (('nrz', 10), ('nrzi', 10), ('manchester', 8), ('biphase', 8), ('miller', 5),
         ('pulse', 24), ('block', 15), ('machine', 20))


def flip(chips):
    return chips.translate(str.maketrans('01', '10'))


def family(r):
    n = r.below(100)
    for name, weight in CODES:
        n -= weight
        if n < 0:
            return name


def line_code(r, name):
    if name == 'nrz':
        a = r.pick('01')
        return dict(name=name, bits=1, table=[[[flip(a), 0], [a, 0]]])
    if name == 'nrzi':                      # one of the two bits makes an edge
        e = r.below(2)
        return dict(name=name, bits=1, level=True, table=[
            [[str(level ^ (v == e)), level ^ (v == e)] for v in (0, 1)] for level in (0, 1)])
    if name == 'manchester':
        a = r.pick(('01', '10'))
        return dict(name=name, bits=1, table=[[[a, 0], [flip(a), 0]]])
    if name == 'biphase':
        # An edge at every border, and one in the middle for one of the two bits. Or
        # an edge in every middle, and one at the border for one of the two
        e, middle = r.below(2), r.below(2)
        rows = []
        for level in (0, 1):
            row = []
            for v in (0, 1):
                a = level ^ (v == e if middle else 1)
                b = a ^ (1 if middle else v == e)
                row.append(['%d%d' % (a, b), b])
            rows.append(row)
        return dict(name=name, bits=1, level=True, table=rows)
    if name == 'miller':
        # 1: an edge in the middle. 0: none, but one at the border after another 0.
        # The state is the level, + 2 after a 0
        rows = []
        for s in range(4):
            level, zero = s & 1, s >> 1
            a = level ^ zero
            rows.append([['%d%d' % (a, a), a + 2], ['%d%d' % (level, 1 - level), 1 - level]])
        return dict(name=name, bits=1, table=rows)
    if name == 'pulse':                     # a mark and a pause, each 1 to 4 chips
        high = r.pick('01')
        a, b, c, d = (r.between(1, 4) for _ in range(4))
        return dict(name=name, bits=1, table=[
            [[high * a + flip(high) * b, 0], [high * c + flip(high) * d, 0]]])
    if name == 'block':                     # a random book, k bits to n chips
        k = r.pick((2, 2, 3, 4))
        n = k + r.between(1, 2)
        book = []
        while len(book) < 1 << k:
            word = r.chips(n)
            if word not in book:
                book.append(word)
        return dict(name='%db%db' % (k, n), bits=k, table=[[[w, 0] for w in book]])
    states, n = r.between(2, 4), r.between(2, 3)        # a random state machine
    return dict(name=name, bits=1, table=[
        [[r.chips(n), r.below(states)] for _ in (0, 1)] for _ in range(states)])


def attempt(r, code_name):
    code = line_code(r, code_name)
    k, name = code['bits'], code['name']
    stuff = wrap = None
    if name == 'nrzi':
        edge = code['table'][0].index(['1', 1])     # the bit that makes an edge
        stuff = dict(n=r.between(3, 7), kind=r.pick(('both', ('ones', 'zeros')[edge])))
    elif name == 'nrz' and r.chance(60):
        stuff = dict(n=r.between(3, 7), kind='both')
    elif name == 'nrz':                             # start and stop bits
        a = r.pick('01')
        wrap = dict(before=a, after=flip(a) * r.between(1, 2), parity=r.pick((None, 'even', 'odd')))
    elif k == 1 and r.chance(20):
        wrap = dict(before=r.chips(r.between(0, 1)), after=r.chips(r.between(0, 2)),
                    parity=r.pick((None, 'even', 'odd')))
    room = 16
    if wrap:
        room -= len(wrap['before'] + wrap['after']) + (wrap['parity'] is not None)
        if name == 'nrz':
            room = 8

    def width(a, b):
        """A width from a to b in whole symbols. Only a check can be above 16."""
        top = b if b > 16 and not wrap else min(b, room)
        return r.pick([w for w in range(a, top + 1) if w % k == 0])

    def order():
        return r.pick(('msb', 'lsb'))

    fields = []
    fixed = r.chance(30)
    kinds = [r.pick(('const', 'user')) for _ in range(r.between(0, 2))]
    if not fixed:
        kinds.insert(r.between(0, len(kinds)), 'length')
    w = width(4, 16)
    most = r.between(1, min(32, 256 // w))
    for kind in kinds:
        b = width(1 if kind != 'length' else 4, 12)
        f = dict(type=kind, bits=b, order=order())
        if kind == 'const':
            f['value'] = r.below(1 << b)
        if kind == 'length':
            most = min(most, (1 << b) - 1)
            f['add'] = r.between(0, min(4, (1 << b) - 1 - most))
        fields.append(f)
    fields.append(dict(type='payload', bits=w, order=order(), max=most, fixed=fixed))
    n = r.below(100)
    if n < 90:                                      # 60 CRC, 20 sum, 10 XOR, 10 none
        start = r.pick((0, len(fields) - 1))
        if n < 60:
            c = width(4, 32)
            f = dict(type='crc', bits=c, order=order(), poly=r.below(1 << c) | 1)
        else:
            c = width(6, 16)
            f = dict(type='sum' if n < 80 else 'xor', bits=c, order=order())
        f.update(init=r.below(1 << c), xorout=r.pick((0, (1 << c) - 1, r.below(1 << c))), start=start)
        fields.append(f)
    if r.chance(20):
        b = width(1, 8)
        fields.append(dict(type='const', bits=b, order=order(), value=r.below(1 << b)))
    whiten = None
    if r.chance(20):
        b = r.between(5, 16)
        whiten = dict(width=b, poly=r.below(1 << b) | 1, seed=r.between(1, (1 << b) - 1))
    mark = r.between(8, 16)
    slow, fast = math.log(10e3), math.log(4e6)      # chips per second, even on a log scale
    return dict(
        chip_rate=round(math.exp(slow + (fast - slow) * r.below(1 << 32) / 2 ** 32)),
        idle=r.below(2), gap=r.between(20, 150), head=r.chips(mark + r.between(0, 16)), mark=mark,
        code=code, stuff=stuff, wrap=wrap, whiten=whiten, fields=fields)


def draw(key, index):
    """(sheet, how many draws it took)"""
    r = Stream('%s/%d' % (key, index))
    code = family(r)
    for n in range(1, 100000):
        try:
            return sheets.check(attempt(r, code)), n
        except sheets.SheetError:
            continue
    raise RuntimeError('no protocol')


if __name__ == '__main__':
    key, *rest = sys.argv[1:]
    s, n = draw(key, int(rest[0]) if rest else 1)
    print(sheets.text(s))
    print('(draw %d)' % n)
