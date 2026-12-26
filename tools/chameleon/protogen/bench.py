"""Random protocols on the chip's RTL, at its pins.

    python3 -m chameleon.protogen.bench KEY FIRST LAST [--jobs N] [--out FILE]
    python3 -m chameleon.protogen.bench KEY FIRST LAST --control
    python3 -m chameleon.protogen.bench my_protocol.json

from tools/, with Verilator. The last form takes a data sheet of your own (sheet.py). For each protocol the compiler writes a program or says
why not. Then one chip sends four frames and receives four, at the same time.

  Sending    the wire has to carry the chips that wire.send() makes from the same
             values, each edge in its place, then idle for the gap of the sheet.
             wire.receive() has to read the values back from the recorded wire.
  Receiving  two frames as close together as the sheet allows, then a frame with one
             payload bit damaged, and a good frame right behind it. The sender's clock is
             off by up to 0.5 %, and each edge moves by up to 5 % of a chip. The
             chip has to report what wire.receive() reads from the same chips: if
             the judge refuses the damaged frame, the chip has to refuse it too.

--control tests the bench itself: the compiler gets a data sheet with one detail
changed, the judge keeps the right one. Now both directions have to fail.
"""
import argparse
import concurrent.futures
import copy
import json
import os
import random
import subprocess
import threading

from . import compiler, draw, sheet as sheets, wire

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..', '..', '..')
TOP = 'tt_um_vignesh_nagarajan_vn_chameleon'
CLOCK = 60e6
SKEW, SHIFT = .005, .05
PAUSE = 60000                       # clocks for the host to fetch two frames


def verilate(build):
    exe = os.path.join(build, 'V' + TOP)
    sources = [os.path.join(ROOT, 'src', 'chameleon.v'),
               os.path.join(ROOT, 'demos', 'jtag-gdb', 'rtl', 'sram_macro.v'), os.path.join(HERE, 'bench.cpp')]
    if not os.path.exists(exe) or any(os.path.getmtime(f) > os.path.getmtime(exe) for f in sources):
        run = subprocess.run(
            ['verilator', '--cc', '--exe', '--build', '-j', str(min(8, os.cpu_count())), '-O3',
             '--x-assign', 'fast', '--x-initial', 'fast', '-Wno-fatal', '-Wno-lint', '-Wno-style',
             '-Wno-TIMESCALEMOD', '-Wno-MULTIDRIVEN', '--top-module', TOP, '-Mdir', build,
             '-CFLAGS', '-O2'] + sources, capture_output=True, text=True)
        if run.returncode:
            raise RuntimeError(run.stdout + run.stderr)
    return exe


def values(sheet, rng):
    p = sheets.payload(sheet)
    n = p['max'] if p['fixed'] else rng.choice((1, p['max'], rng.randint(1, p['max'])))
    user = [rng.randrange(1 << f['bits']) for f in sheet['fields'] if f['type'] == 'user']
    edge = rng.random() < .25                       # all zeros, all ones, or random
    low = rng.choice((0, (1 << p['bits']) - 1))
    return user, [low if edge else rng.randrange(1 << p['bits']) for _ in range(n)]


def stimulus(sheet, rng, values=values):
    """(edges of the wire, what the judge reads, how many damaged frames it takes)"""
    idle, chip = sheet['idle'], CLOCK / sheet['chip_rate'] * (1 + rng.uniform(-SKEW, SKEW))
    level, edges, want, unseen = idle, [(0, idle)], [], 0
    time = 40 * chip + rng.random()
    for number in range(4):
        user, payload = values(sheet, rng)
        flip = None
        if number == 2:
            flip = rng.randrange(len(payload)), rng.randrange(sheets.payload(sheet)['bits'])
        chips = wire.send(sheet, user, payload, flip)
        for i, c in enumerate(chips + str(idle)):
            if int(c) != level:
                level = int(c)
                edges.append((round(time + (i + rng.uniform(-SHIFT, SHIFT)) * chip), level))
        try:
            got = wire.receive(sheet, str(idle) * 20 + chips + str(idle) * 400)
            want.append(sheets.host_words(sheet, *got[:2]))
            unseen += number == 2
        except wire.Bad:
            pass
        time += (len(chips) + sheet['gap']) * chip + (PAUSE if number == 1 else 0)
    return edges, want, unseen


def judge_sent(sheet, edges, frames):
    """None, or what is wrong on the wire that the chip drove."""
    idle, chip = sheet['idle'], CLOCK / sheet['chip_rate']
    if edges[0][1] != idle:
        return 'the line does not idle at %d' % idle
    edges, at, end = edges[1:], 0, None
    for user, payload in frames:
        want = wire.send(sheet, user, payload)
        if at >= len(edges):
            return 'a frame is missing'
        zero = edges[at][0]
        if end is not None and zero - end < sheet['gap'] * chip - 2:
            return 'the gap is too short'
        level, got = idle, ''
        while len(got) < len(want):
            until = edges[at][0] if at < len(edges) else float('inf')
            place = (until - zero) / chip
            whole = round(place) if until < float('inf') else len(want)
            if whole < len(want) and abs(place - whole) * chip > 2 + .002 * whole * chip:
                return 'an edge is %.2f chips from its place' % (place - whole)
            got += str(level) * (min(whole, len(want)) - len(got))
            if whole >= len(want):
                break
            level = edges[at][1]
            at += 1
        if got != want:
            return 'chips differ'
        if level != idle:                           # back to idle, right after the frame
            if at >= len(edges) or abs(edges[at][0] - zero - len(want) * chip) > 2 + .002 * len(want) * chip:
                return 'the line does not go back to idle'
            at += 1
        end = zero + len(want) * chip
        try:
            back = wire.receive(sheet, str(idle) * 20 + got + str(idle) * 400)
        except wire.Bad as e:
            return 'the judge refuses the frame: %s' % e
        if back[:2] != (user, payload):
            return 'the judge reads other values'
    return None if at == len(edges) else 'more edges than frames'


def changed(sheet, rng):
    """(the sheet with one detail changed, which one). The change shows on the wire."""
    options = [(f, 'order') for f in sheet['fields'] if f['bits'] > 1]
    options += [(f, name) for f in sheet['fields'] for name in ('value', 'poly', 'init', 'xorout') if name in f]
    options += [(sheet['stuff'], 'n')] * bool(sheet['stuff']) + [(sheet['whiten'], 'seed')] * bool(sheet['whiten'])
    options += [(sheet['wrap'], 'parity')] * bool(sheet['wrap']) + [(sheet, 'table')]
    rng.shuffle(options)
    for part, name in options:
        s = copy.deepcopy(sheet)
        places = [s, s['stuff'], s['wrap'], s['whiten']] + s['fields']
        twin = places[[id(p) for p in [sheet, sheet['stuff'], sheet['wrap'], sheet['whiten']] +
                       sheet['fields']].index(id(part))]
        if name == 'table':                             # two symbols swapped in every state
            for row in s['code']['table']:
                row[0], row[1] = row[1], row[0]
        elif name == 'order':
            twin['order'] = 'lsb' if part['order'] == 'msb' else 'msb'
        elif name == 'parity':
            twin['parity'] = {'even': 'odd', 'odd': 'even', None: None}[part['parity']]
        elif name == 'n':
            twin['n'] = part['n'] + (1 if part['n'] < 7 else -1)
        elif name == 'poly':
            twin['poly'] = part['poly'] ^ 2
        else:
            width = part['width'] if name == 'seed' else part['bits']
            twin[name] = part[name] ^ 1 << rng.randrange(width) or 1
        frames = [values(sheet, random.Random(n)) for n in range(4)]
        try:
            sheets.check(s)
            if all(wire.send(s, *f) != wire.send(sheet, *f) for f in frames):
                return s, '%s of %s' % (name, part.get('type', 'the line'))
        except sheets.SheetError:
            pass
    return None, 'nothing'


class Chip:
    """One simulator that does one job after the other."""

    def __init__(self, exe):
        self.p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def job(self, build, edges, frames, most, rest):
        """frames: the host's words of each."""
        out = ['P %d %s' % (a, ' '.join(map(str, words))) for a, words in build.writes]
        out += ['N %d' % build.users, 'S ' + ' '.join('%d %d' % e for e in edges)]
        out += ['F %d %s' % (build.txin, ' '.join(map(str, f))) for f in frames]
        self.p.stdin.write('\n'.join(out + ['G %d %d' % (most, rest)]) + '\n')
        self.p.stdin.flush()
        received, wave = [], []
        while True:
            line = self.p.stdout.readline().split()
            if not line:
                raise RuntimeError('the simulator ended')
            numbers = list(map(int, line[1:]))
            if line[0] == 'R':
                received.append(numbers)
            elif line[0] == 'E':
                wave = list(zip(numbers[::2], numbers[1::2]))
            else:
                return received, wave, numbers


def trial(chip, sheet, seed, build=None, values=values, look=None):
    """One protocol: a dict with 'result' pass, fail or refused, and details. build:
    another program than the sheet's. values: how to pick them. look(edges, frames) is
    another judge of the wire that the chip drove: None, or what is wrong."""
    try:
        build = build or compiler.build(sheet)
    except compiler.DoesNotFit as e:
        return dict(result='refused', why=str(e))
    rng = random.Random(seed)
    frames = [values(sheet, rng) for _ in range(4)]
    edges, want, unseen = stimulus(sheet, rng, values)
    chips = sum(len(wire.send(sheet, *f)) + sheet['gap'] + 20 for f in frames)
    most = max(edges[-1][0], round(chips * CLOCK / sheet['chip_rate'])) * 2 + 400000
    received, wave, (clocks, sent) = chip.job(build, edges, [sheets.host_words(sheet, *f) for f in frames], most, 20000 + round(20 * CLOCK / sheet['chip_rate']))
    row = dict(result='pass', words=len(build.words), code=build.code, inline=build.inline, step=build.step,
               clocks=clocks, unseen=unseen, damaged=1 - unseen)
    why = judge_sent(sheet, wave, frames) or look and look(wave, frames)
    if why:
        row.update(result='fail', sending=why)
    if received != want:
        row.update(result='fail', receiving='%d frames, the judge reads %d%s' % (
            len(received), len(want), '' if len(received) != len(want) else ', other values'))
    return row


def again(chip, sheet, seed, rounds):
    """trial() with other values, clock errors and edges in every round."""
    try:
        build = compiler.build(sheet)
    except compiler.DoesNotFit as e:
        return dict(result='refused', why=str(e))
    rows = [trial(chip, sheet, '%s/%d' % (seed, n), build) for n in range(rounds)]
    bad = ['round %d: %s' % (n, r.get('sending') or r['receiving']) for n, r in enumerate(rows) if r['result'] != 'pass']
    return dict(result='fail' if bad else 'pass', bad=bad, rounds=rounds, clocks=sum(r['clocks'] for r in rows))


def control(chip, sheet, seed):
    """trial() with the program of a changed sheet: 'pass' means that it was caught."""
    other, what = changed(sheet, random.Random(seed + '/control'))
    if not other:
        return dict(result='refused', why='no change shows')
    try:
        build = compiler.build(other)
    except compiler.DoesNotFit as e:
        return dict(result='refused', why=str(e))
    row = trial(chip, sheet, seed, build)
    row.update(result='pass' if 'sending' in row and 'receiving' in row else 'fail', changed=what)
    return row


def own(chip, path):
    """A data sheet from a JSON file."""
    with open(path) as f:
        sheet = sheets.check(json.load(f))
    print(sheets.text(sheet, os.path.basename(path)))
    row = trial(chip, sheet, path)
    if row['result'] == 'refused':
        print('The compiler refuses it. ' + row['why'])
    else:
        print('%d words of program and tables. Four frames sent, four received: %s' % (row['words'], row['result']))
        for name in ('sending', 'receiving'):
            if name in row:
                print('  %s: %s' % (name, row[name]))
    return row['result'] != 'pass'


def main():
    a = argparse.ArgumentParser()
    a.add_argument('key')
    a.add_argument('first', type=int, nargs='?')
    a.add_argument('last', type=int, nargs='?')
    a.add_argument('--control', action='store_true')
    a.add_argument('--again', type=int, default=0, help='this many rounds with other values and timing')
    a.add_argument('--jobs', type=int, default=os.cpu_count())
    a.add_argument('--out')
    a.add_argument('--above', type=int, default=0, help='only chip rates above this, for a quick look')
    a.add_argument('--build', default=os.path.join(HERE, 'build'))
    o = a.parse_args()
    exe = verilate(o.build)
    if o.first is None:
        return own(Chip(exe), o.key)
    local = threading.local()

    def one(index):
        if not hasattr(local, 'chip'):
            local.chip = Chip(exe)
        s, tries = draw.draw(o.key, index)
        row = dict(index=index, code=s['code']['name'], chip_rate=s['chip_rate'])
        try:
            if o.again:
                t = again(local.chip, s, '%s/%d/again' % (o.key, index), o.again)
            else:
                t = (control if o.control else trial)(local.chip, s, '%s/%d/values' % (o.key, index))
        except Exception as e:                      # a crash is a failure, not a gap
            t = dict(result='fail', crash='%s: %s' % (type(e).__name__, e))
        t['words_used'] = t.pop('code', None)
        row.update(t)
        return row

    with concurrent.futures.ThreadPoolExecutor(o.jobs) as pool:
        # The slow lines first, so that no long job is left at the end
        rate = {i: draw.draw(o.key, i)[0]['chip_rate'] for i in range(o.first, o.last + 1)}
        order = sorted((i for i in rate if rate[i] >= o.above), key=rate.get)
        rows = sorted(pool.map(one, order), key=lambda r: r['index'])
    if o.out:
        with open(o.out, 'w', newline='\n') as f:
            f.write('[\n' + ',\n'.join(json.dumps(r) for r in rows) + '\n]\n')
    for r in rows:
        if r['result'] == 'fail':
            print(r)
    count = {k: sum(r['result'] == k for r in rows) for k in ('pass', 'fail', 'refused')}
    print('%(pass)d pass, %(fail)d fail, %(refused)d refused by the compiler' % count)
    return 1 if count['fail'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
