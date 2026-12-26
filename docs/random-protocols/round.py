"""The random number of docs/random-protocols, and the page of its results.

    python docs/random-protocols/round.py --wait          # for CI: show that the round does
                                                          # not exist yet, wait, print it
    python docs/random-protocols/round.py --fetch         # save beacon.json
    python docs/random-protocols/round.py --collect DIR   # results.json from the parts of a run
    python docs/random-protocols/round.py                 # write section 7 of README.md
    python docs/random-protocols/round.py --check         # fail if anything saved is stale

Standard library only. The beacon code is that of docs/draw/draw.py.
"""
import collections
import glob
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
spec = importlib.util.spec_from_file_location('draw_beacon', os.path.join(ROOT, 'docs', 'draw', 'draw.py'))
beacon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(beacon)

ROUND = beacon.ROUND = 35171092
COUNT = 1000
SAVED = os.path.join(HERE, 'beacon.json')
RESULTS = os.path.join(HERE, 'results.json')
PAGE = os.path.join(HERE, 'README.md')
START = '<!-- results: written by round.py -->\n'


def key():
    with open(SAVED) as f:
        return beacon.valid(json.load(f))['randomness']


def wait():
    print(f'now {beacon.now():%Y-%m-%d %H:%M:%S} UTC, round {ROUND} is due at '
          f'{beacon.when(ROUND):%Y-%m-%d %H:%M:%S} UTC', flush=True)
    if beacon.fetch() is None:
        print('the round does not exist yet', flush=True)
    while (left := (beacon.when(ROUND) - beacon.now()).total_seconds() + 10) > 0:
        beacon.time.sleep(min(left, 60))
    print(f'now {beacon.now():%Y-%m-%d %H:%M:%S} UTC')


def collect(folder):
    """One file from the parts, with every protocol exactly once."""
    rows, control = [], []
    for path in glob.glob(os.path.join(folder, '**', '*.json'), recursive=True):
        with open(path) as f:
            (control if 'control' in os.path.basename(path) else rows).extend(json.load(f))
    rows.sort(key=lambda r: r['index'])
    assert [r['index'] for r in rows] == list(range(1, COUNT + 1)), 'not every protocol once'
    count = collections.Counter(r['result'] for r in control)
    head = dict(key=key(), run=os.environ.get('GITHUB_RUN_ID', ''), commit=os.environ.get('GITHUB_SHA', ''),
                control=dict(count))
    with open(RESULTS, 'w', newline='\n') as f:
        f.write('{"about": %s,\n"rows": [\n' % json.dumps(head))
        f.write(',\n'.join(json.dumps(r) for r in rows) + '\n]}\n')


def table(rows, name, groups):
    out = ['| %s | Pass | Fail | Refused |' % name, '|---|---|---|---|']
    for label, wanted in groups:
        c = collections.Counter(r['result'] for r in rows if wanted(r))
        if c:
            out.append('| %s | %d | %d | %d |' % (label, c['pass'], c['fail'], c['refused']))
    return out


def section():
    from chameleon.protogen import draw, sheet
    with open(RESULTS) as f:
        saved = json.load(f)
    about, rows = saved['about'], saved['rows']
    assert about['key'] == key(), 'results of another number'
    count = collections.Counter(r['result'] for r in rows)
    control = about['control']
    passed = [r for r in rows if r['result'] == 'pass']
    out = ['## 7. Results', '',
           '**%d of 1,000 pass. %d fail. %d are refused.**' % (count['pass'], count['fail'], count['refused']), '',
           'Randomness of round %d: `%s`. Commit `%s`, [run %s](https://github.com/vignesh-nagarajan-vn/'
           'Chameleon-ASIC/actions/runs/%s). All rows: [results.json](results.json).' % (
               ROUND, about['key'], about['commit'][:7], about['run'], about['run']), '']
    names = 'nrz', 'nrzi', 'manchester', 'biphase', 'miller', 'pulse', 'machine'
    words = 'NRZ', 'NRZI', 'Manchester', 'Biphase', 'Miller', 'Two pulses', 'Random state machine'
    out += table(rows, 'Line code', [(w, lambda r, n=n: r['code'] == n) for n, w in zip(names, words)] +
                 [('Random block code', lambda r: r['code'] not in names)]) + ['']
    steps = [10e3, 100e3, 500e3, 1e6, 2e6, 3e6, 4.1e6]
    out += table(rows, 'Chips a second', [
        ('%s to %s' % (format(int(a), ',d'), format(min(int(b), 4000000), ',d')),
         lambda r, a=a, b=b: a <= r['chip_rate'] < b) for a, b in zip(steps, steps[1:])]) + ['']
    slowest = min((r['chip_rate'] for r in rows if r['result'] == 'refused'), default=0)
    why = collections.Counter(r['why'].split(':')[0] for r in rows if r['result'] == 'refused')
    out += ['- **Refused:** %s. The slowest of them has %s chips a second.' % (
        ', '.join('%d for %s' % (n, w) for w, n in why.most_common()) or 'none', format(slowest, ',d'))]
    out += ['- **Damaged frames:** the judge refuses %d of %d, and so does the chip. In the others no check '
            'covers the damage, and the chip reports what the judge reads.' % (
                sum(r['damaged'] for r in passed), len(passed))]
    out += ['- **Memory:** %d to %d of 1,024 words for both programs and their tables, half of them below %d.' % (
        min(r['words'] for r in passed), max(r['words'] for r in passed),
        sorted(r['words'] for r in passed)[len(passed) // 2])]
    out += ['- **Control:** a changed data sheet was noticed in both directions %d times of %d.' % (
        control.get('pass', 0), control.get('pass', 0) + control.get('fail', 0))]
    for r in rows:
        if r['result'] == 'fail':
            out.append('- **Failed:** protocol %d: %s' % (r['index'], '; '.join(
                '%s: %s' % (k, r[k]) for k in ('sending', 'receiving', 'crash') if k in r)))
    out += ['', 'The first two protocols that the number made:', '']
    for n in 1, 2:
        out += ['```text', sheet.text(draw.draw(about['key'], n)[0], 'Protocol %d' % n), '```', '']
    return '\n'.join(out)


def page():
    with open(PAGE, encoding='utf-8') as f:
        text = f.read()
    before, _, rest = text.partition(START)
    after = rest.partition('\n## 8.')
    return text, before.rstrip('\n') + '\n\n' + START + '\n' + section() + ''.join(after[1:]).lstrip('\n')


def main(args):
    if args[:1] == ['--wait']:
        wait()
    if args[:1] in (['--wait'], ['--fetch']):
        found = beacon.fetch()
        if found is None:
            sys.exit('no relay has the round')
        with open(SAVED, 'w', newline='\n') as f:
            json.dump(found, f, indent=1)
            f.write('\n')
        print('randomness', found['randomness'])
    elif args[:1] == ['--collect']:
        collect(args[1])
    else:
        old, new = page()
        if args == ['--check']:
            if old != new:
                sys.exit('docs/random-protocols/README.md is stale: run round.py')
        else:
            with open(PAGE, 'w', encoding='utf-8', newline='\n') as f:
                f.write(new)


if __name__ == '__main__':
    main(sys.argv[1:])
