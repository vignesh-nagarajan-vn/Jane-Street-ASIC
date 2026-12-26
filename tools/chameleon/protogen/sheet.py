"""The data sheet of a protocol on one wire. docs/random-protocols/README.md has
the rules in words.

A sheet is a dict:

  chip_rate  chips per second. A chip is the shortest time the line holds a level
  idle       the level of the line between frames, 0 or 1
  gap        chips of idle that a sender leaves after a frame, at least
  head       the chips that open every frame, as text ('0011...')
  mark       how many chips a receiver may look for: the end of the head, with the
             idle line before it if the head is shorter
  max_run    the longest time without an edge inside a frame, in chips. 10 if absent
  code       the line code: {name, bits, table}. table[state][value] is
             [chips, next state]; the first bit on the wire is the highest bit of
             value. A code with 'level' true has two states, the level of the
             line, and starts with the last chip of the head. Others start in 0
  stuff      None or {n, kind}: after n equal bits of the kind ('ones', 'zeros',
             'both') a sender adds one opposite bit
  wrap       None or {before, after, parity}: bits around every unit
  whiten     None or {width, poly, seed}: an LFSR over the payload
  fields     in the order of the wire. Each has type, bits and order ('msb' or
             'lsb' first): const (value), user, length (add), payload (max,
             fixed), crc (poly, init, xorout, start), sum or xor (init, xorout,
             start). start is the first field that the check covers
"""

CHECKS = 'crc', 'sum', 'xor'


class SheetError(ValueError):
    pass


def need(condition, text):
    if not condition:
        raise SheetError(text)


def max_run(sheet):
    return sheet.get('max_run', 10)


def mark(sheet):
    """The chips that a receiver looks for."""
    return (str(sheet['idle']) * 16 + sheet['head'])[-sheet['mark']:]


def start_state(sheet):
    return int(sheet['head'][-1]) if sheet['code'].get('level') else 0


def split(width, bits):
    """The units of a field: at most 16 bits each, in whole symbols."""
    if width <= 16:
        return [width]
    first = 16 - 16 % bits
    return [first] + split(width - first, bits)


def units(sheet):
    """(field, bits) of every unit, the payload once."""
    return [(f, w) for f in sheet['fields'] for w in split(f['bits'], sheet['code']['bits'])]


def unit_bits(sheet, width):
    wrap = sheet['wrap']
    if not wrap:
        return width
    return width + len(wrap['before']) + len(wrap['after']) + (wrap['parity'] is not None)


def payload(sheet):
    return next(f for f in sheet['fields'] if f['type'] == 'payload')


def host_words(sheet, user, payload):
    """The values as the host and the chip exchange them: one word each, in the order of
    the wire."""
    before = [f['type'] for f in sheet['fields'] if f['type'] in ('user', 'payload')].index('payload')
    return user[:before] + payload + user[before:]


def counted(stuff, bit):
    return stuff['kind'] == 'both' or bit == (stuff['kind'] == 'ones')


def one_chip(code):
    """One chip for each bit: the codes that may have stuffing."""
    return code['bits'] == 1 and all(len(c) == 1 for row in code['table'] for c, _ in row)


def head_bit(sheet):
    """The last chip of the head, read as a bit by the line code. For stuffing."""
    code = sheet['code']
    if not one_chip(code):
        return 0
    head = str(sheet['idle']) + sheet['head']
    state = int(head[-2]) if code.get('level') else 0
    return next(v for v in (0, 1) if code['table'][state][v][0] == head[-1])


def longest_run(sheet):
    """The longest time without an edge that any data can make, in chips, from the
    last chips of the head on. None if there is no limit."""
    code, stuff, wrap = sheet['code'], sheet['stuff'], sheet['wrap']
    k, head = code['bits'], sheet['head']
    run = len(head) - len(head.rstrip(head[-1]))
    shapes = sorted({unit_bits(sheet, w) for _, w in units(sheet)}) if wrap else [0]
    # line state, level, last bit, equal bits, stuff bit due, place in a unit, its bits
    todo = [(start_state(sheet), head[-1], head_bit(sheet), 1, False, 0, s, run) for s in shapes]
    seen, longest = set(todo), run
    while todo:
        state, level, bit, equal, due, place, shape, run = todo.pop()
        for value in range(1 << k):
            symbol = format(value, '0%db' % k)
            if due and value == bit:
                continue
            if wrap:
                fixed = wrap['before'] + '?' * (shape - len(wrap['before'] + wrap['after'])) + wrap['after']
                if fixed[place] not in ('?', symbol):
                    continue
            same = equal + 1 if value == bit else 1
            owed = bool(stuff) and same == stuff['n'] and counted(stuff, value)
            chips, after = code['table'][state][value]
            r, l = run, level
            for c in chips:
                r, l = (r + 1 if c == l else 1), c
                longest = max(longest, r)
            if longest > 3 * max_run(sheet):
                return None
            if not wrap:
                nexts = [(0, 0)]
            elif place + 1 < shape:
                nexts = [(place + 1, shape)]
            else:
                nexts = [(0, s) for s in shapes]
            for p, s in nexts:
                node = after, l, value, min(same, 16), owed, p, s, r
                if node not in seen:
                    seen.add(node)
                    todo.append(node)
    return longest


def occurs_once(line, mark):
    """The last `mark` symbols of the line are nowhere earlier in it."""
    return line.find(line[-mark:]) == len(line) - mark


def edges(line):
    return ''.join('01'[a != b] for a, b in zip(line, line[1:]))


def check(sheet):
    """Raises SheetError for a sheet that is not a protocol by the rules."""
    code = sheet['code']
    k = code['bits']
    for row in code['table']:
        need(len(row) == 1 << k, 'a state lacks a symbol')
        words = [c for c, _ in row]
        for i, a in enumerate(words):
            need(a and 0 <= row[i][1] < len(code['table']), 'bad symbol')
            need(not any(i != j and b.startswith(a) for j, b in enumerate(words)),
                 'the symbols cannot be told apart')
    need(not sheet['stuff'] or one_chip(code) and sheet['stuff']['n'] > 1, 'stuffing')
    for f, w in units(sheet):
        need(w % k == 0, 'a field is not a whole number of symbols')
        need(1 <= w and unit_bits(sheet, w) <= 16, 'a unit is longer than 16 bits')
    kinds = [f['type'] for f in sheet['fields']]
    need(kinds.count('payload') == 1, 'one payload')
    need(payload(sheet)['fixed'] == ('length' not in kinds), 'length field')
    head, idle = sheet['head'], str(sheet['idle'])
    need(head[0] != idle, 'the head has to start with an edge')
    need(8 <= sheet['mark'] <= 16, 'mark')
    line = idle * 20 + head
    need(occurs_once(line, sheet['mark']), 'the mark occurs earlier')
    if one_chip(code) and code.get('level'):            # NRZI: a receiver sees only the edges
        need(occurs_once(edges(line), sheet['mark']), 'the edges of the mark occur earlier')
    run = longest_run(sheet)
    need(run is not None and run <= max_run(sheet), 'too long without an edge')
    need(max(len(x) for x in head.replace('01', '0 1').replace('10', '1 0').split()) <= max_run(sheet),
         'too long without an edge in the head')
    return sheet


def text(sheet, name='protocol'):
    """The data sheet for people."""
    code, out = sheet['code'], []
    k, states = code['bits'], len(code['table'])
    out.append('%s: %s chips/s, line idles %s, for %d chips or more after a frame' % (
        name, format(sheet['chip_rate'], ',d'), ('low', 'high')[sheet['idle']], sheet['gap']))
    out.append('Head: %s, a receiver looks for %s' % (sheet['head'], mark(sheet)))
    out.append('Line code: %s, %d bit%s a symbol' % (code['name'], k, 's' if k > 1 else ''))
    for s, row in enumerate(code['table']):
        out.append('  state %d: ' % s + ', '.join('%s = %s%s' % (
            format(v, '0%db' % k), c, ' (then %d)' % n if states > 1 else '')
            for v, (c, n) in enumerate(row)))
    if sheet['stuff']:
        out.append('After %(n)d equal bits (%(kind)s), one opposite bit' % sheet['stuff'])
    if sheet['wrap']:
        w = sheet['wrap']
        out.append('Around every unit: %s before, %s parity, %s after' % (
            w['before'] or 'nothing', w['parity'] or 'no', w['after'] or 'nothing'))
    if sheet['whiten']:
        out.append('Payload whitened by a %(width)d-bit LFSR, polynomial 0x%(poly)X, seed 0x%(seed)X'
                   % sheet['whiten'])
    for f in sheet['fields']:
        t, more = f['type'], ''
        if t == 'const':
            more = ' = 0x%X' % f['value']
        elif t == 'length':
            more = ' = units of payload + %d' % f['add']
        elif t == 'payload':
            more = ', %s%d units' % ('' if f['fixed'] else '1 to ', f['max'])
        elif t in CHECKS:
            more = ' from field %d on, init 0x%X, final XOR 0x%X' % (f['start'] + 1, f['init'], f['xorout'])
            if t == 'crc':
                more = ', polynomial 0x%X,' % f['poly'] + more
        out.append('  %-8s%3d bits, %s first%s' % (t, f['bits'], f['order'], more))
    return '\n'.join(out)
