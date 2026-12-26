// The page's data sheets, chips and programs for test_invent.py:
//   node playground/invent_check.mjs DIST KEY COUNT RUN
// prints one JSON line for each protocol. The first RUN of them also run on the chip.
import {pathToFileURL} from 'node:url';
import {resolve} from 'node:path';

const [dist, key, count, runs] = process.argv.slice(2), at = f => pathToFileURL(resolve(dist, f)).href;
const {draw, send, Stream, values} = await import(at('sheet.mjs'));
const {build, chipsOnWire, DoesNotFit, run} = await import(at('invent.mjs'));
const {Bench} = await import(at('host.mjs'));
for (let n = 1; n <= count; n++) {
  const sheet = draw(key, n), r = new Stream(`${key}/${n}/values`), frames = [values(sheet, r), values(sheet, r)];
  const row = {sheet, frames, chips: frames.map(f => send(sheet, f).chips)};
  try {
    const b = build(sheet);
    row.writes = b.writes;
    if (n <= runs) {
      const quick = {...sheet, chip_rate: Math.max(sheet.chip_rate, 400_000)};
      const result = run(Bench, quick, build(quick), frames);
      row.wire = chipsOnWire(result, quick, row.chips.map(c => c.length)).map(f => f?.chips);
      row.got = result.got;
    }
  } catch (e) {
    if (!(e instanceof DoesNotFit)) throw e;
    row.refused = e.message;
  }
  console.log(JSON.stringify(row));
}
