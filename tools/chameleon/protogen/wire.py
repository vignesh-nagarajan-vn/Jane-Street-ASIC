"""The judge: a sender and a receiver of a data sheet, in plain Python.

It works on text, one character for each bit or chip, and shares no code with the
compiler. The two halves check each other in tools/tests/test_protogen.py, and
sigrok checks the sender on data sheets of protocols that exist.
"""
from . import sheet as sheets


class Bad(Exception):
    """The receiver refuses the frame."""


def xor(a, b):
    return ''.join('01'[x != y] for x, y in zip(a, b))


def wire_order(value, width, order):
    bits = format(value, '0%db' % width)
    return bits if order == 'msb' else bits[::-1]


def number(bits, order):
    return int(bits if order == 'msb' else bits[::-1], 2)


def white(whiten, n):
    """n bits of the LFSR: its highest bit goes out, then it shifts up, and if that
    bit was 1 the polynomial is XORed in."""
    reg, out, top = whiten['seed'], '', 1 << whiten['width'] - 1
    for _ in range(n):
        bit = bool(reg & top)
        out += '01'[bit]
        reg = (reg << 1 ^ whiten['poly'] * bit) & 2 * top - 1
    return out


def crc(field, bits):
    reg, top = field['init'], 1 << field['bits'] - 1
    for b in bits:
        bit = bool(reg & top) != (b == '1')
        reg = (reg << 1 ^ field['poly'] * bit) & 2 * top - 1
    return reg ^ field['xorout']


def check_value(field, covered):
    """covered: (value, bits on the wire) of every unit under the check."""
    if field['type'] == 'crc':
        return crc(field, ''.join(b for _, b in covered))
    total = field['init']
    for value, _ in covered:
        total = total + value if field['type'] == 'sum' else total ^ value
    return total % (1 << field['bits']) ^ field['xorout']


def parity(kind, bits):
    return str((bits.count('1') + (kind == 'odd')) % 2)


def stuffed(sheet, bits):
    stuff = sheet['stuff']
    if not stuff:
        return bits
    out, last, run = '', str(sheets.head_bit(sheet)), 1
    for b in bits:
        run = run + 1 if b == last else 1
        last, out = b, out + b
        if run == stuff['n'] and sheets.counted(stuff, int(b)):
            last, run = '10'[int(b)], 1
            out += last
    return out


def send(sheet, user, payload, flip=None):
    """The chips of one frame. user has the value of each user field. flip =
    (unit, bit) damages one payload bit on the wire, after the checks were made."""
    user, covered, bits = list(user), [], ''
    wrap, k = sheet['wrap'], sheet['code']['bits']
    for i, f in enumerate(sheet['fields']):
        t, w = f['type'], f['bits']
        if t in sheets.CHECKS:
            values = [check_value(f, [(v, b) for j, v, b in covered if j >= f['start']])]
        elif t == 'const':
            values = [f['value']]
        elif t == 'user':
            values = [user.pop(0)]
        elif t == 'length':
            values = [len(payload) + f['add']]
        else:
            values = payload
        clear = [wire_order(v, w, f['order']) for v in values]
        covered += [(i, v, b) for v, b in zip(values, clear)]
        sent = ''.join(clear)
        if t == 'payload' and sheet['whiten']:
            sent = xor(sent, white(sheet['whiten'], len(sent)))
        for n in range(len(values)):
            for size in sheets.split(w, k):
                data, sent = sent[:size], sent[size:]
                before = after = ''
                if wrap:
                    before = wrap['before']
                    after = (parity(wrap['parity'], data) if wrap['parity'] else '') + wrap['after']
                if t == 'payload' and flip and flip[0] == n:
                    data = data[:flip[1]] + '10'[int(data[flip[1]])] + data[flip[1] + 1:]
                bits += before + data + after
    bits = stuffed(sheet, bits)
    state, chips = sheets.start_state(sheet), sheet['head']
    for i in range(0, len(bits), k):
        word, state = sheet['code']['table'][state][int(bits[i:i + k], 2)]
        chips += word
    return chips


def receive(sheet, line):
    """Reads one frame from a line that starts in idle. Returns (user values, payload,
    chips used). Raises Bad."""
    code, stuff, wrap = sheet['code'], sheet['stuff'], sheet['wrap']
    mark = sheets.mark(sheet)
    place = line.find(mark)
    if place < 0:
        raise Bad('no head')
    place += len(mark)
    state, bits = sheets.start_state(sheet), ''
    last, run = sheets.head_bit(sheet), 1

    def symbol():
        nonlocal place, state
        for v, (chips, after) in enumerate(code['table'][state]):
            if line.startswith(chips, place):
                place, state = place + len(chips), after
                return format(v, '0%db' % code['bits'])
        raise Bad('no such symbol')

    def take(n):
        nonlocal bits, last, run
        while len(bits) < n:
            for b in symbol():
                due = stuff and run == stuff['n'] and sheets.counted(stuff, last)
                run = run + 1 if int(b) == last else 1
                last = int(b)
                if not due:
                    bits += b
                elif run > 1:
                    raise Bad('stuffing')
        out, bits = bits[:n], bits[n:]
        return out

    def field(w):
        data = ''
        for size in sheets.split(w, code['bits']):
            if wrap and take(len(wrap['before'])) != wrap['before']:
                raise Bad('before')
            part = take(size)
            if wrap and wrap['parity'] and take(1) != parity(wrap['parity'], part):
                raise Bad('parity')
            if wrap and take(len(wrap['after'])) != wrap['after']:
                raise Bad('after')
            data += part
        return data

    covered, user, payload, length = [], [], [], 0
    for i, f in enumerate(sheet['fields']):
        t, w = f['type'], f['bits']
        if t == 'payload':
            n = f['max'] if f['fixed'] else length
            noise = white(sheet['whiten'], n * w) if sheet['whiten'] else '0' * n * w
            for u in range(n):
                b = xor(field(w), noise[u * w:])
                payload.append(number(b, f['order']))
                covered.append((i, payload[-1], b))
            continue
        b = field(w)
        v = number(b, f['order'])
        if t in sheets.CHECKS and v != check_value(f, [(x, y) for j, x, y in covered if j >= f['start']]):
            raise Bad(t)
        if t == 'const' and v != f['value']:
            raise Bad('const')
        if t == 'user':
            user.append(v)
        if t == 'length':
            length = v - f['add']
            if not 1 <= length <= sheets.payload(sheet)['max']:
                raise Bad('length')
        covered.append((i, v, b))
    return user, payload, place
