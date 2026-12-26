"""The random protocols of the page against tools/chameleon/protogen: the same data
sheets, the same chips and the same words for the chip. Then the chip in JavaScript
speaks some of them to itself.

    python3 playground/test_invent.py [COUNT [RUN [KEY]]]
"""
import json
import shutil
import subprocess
import sys

from chameleon.protogen import compiler, draw, sheet as sheets, wire


def words(sheet, values):
    """The host's words as wire.send() wants them."""
    values, user = list(values), []
    order = [f['type'] for f in sheet['fields'] if f['type'] in ('user', 'payload')]
    before, after = order.index('payload'), len(order) - 1 - order.index('payload')
    user = values[:before] + values[len(values) - after:]
    return user, values[before:len(values) - after]


def main(count=600, runs=24, key='page'):
    out = subprocess.run([shutil.which('node'), 'playground/invent_check.mjs', 'playground/dist', key,
                          str(count), str(runs)], check=True, capture_output=True, text=True).stdout
    rows, refused, ran = [json.loads(line) for line in out.splitlines()], 0, 0
    assert len(rows) == count
    for n, row in enumerate(rows, 1):
        s, _ = draw.draw(key, n)
        assert row['sheet'] == s, (n, row['sheet'], s)
        for values, chips in zip(row['frames'], row['chips']):
            assert chips == wire.send(s, *words(s, values)), n
        try:
            b = compiler.build(s)
        except compiler.DoesNotFit as e:
            assert row['refused'].split(':')[0] == str(e).split(':')[0], (n, row.get('refused'), e)
            refused += 1
            continue
        assert 'refused' not in row, (n, row['refused'])
        assert [[a, list(w)] for a, w in b.writes] == row['writes'], (n, 'other words')
        if 'wire' in row:
            assert row['wire'] == row['chips'], (n, 'the wire', row['wire'], row['chips'])
            assert row['got'] == row['frames'], (n, 'the receiver', row['got'], row['frames'])
            ran += 1
    print('PASS %d random protocols: the page draws and compiles them as Python does (%d refused by both), '
          'and its chip speaks %d of them' % (count, refused, ran))


if __name__ == '__main__':
    main(*map(int, sys.argv[1:3]), *sys.argv[3:])
