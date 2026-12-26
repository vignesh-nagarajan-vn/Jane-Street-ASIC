import {Bench} from './host.mjs';
import {build, chipsOnWire, DoesNotFit, run} from './invent.mjs';
import {describe, draw, send, Stream, values} from './sheet.mjs';

const SLOWEST = 400_000;        // chips a second: slower lines play faster, or a visitor waits for minutes
self.onmessage = ({data: {key, index, id}}) => {
  const sheet = draw(key, index), r = new Stream(`${key}/${index}/values`), frames = [values(sheet, r), values(sheet, r)];
  const wanted = frames.map(f => send(sheet, f)), answer = {id, rows: describe(sheet), idle: sheet.idle, frames};
  try {
    const started = performance.now(), b = build(sheet), took = performance.now() - started;
    self.postMessage({...answer, ...wanted[0], size: b.words.length, took});
    const played = {...sheet, chip_rate: Math.max(sheet.chip_rate, SLOWEST)};
    const result = run(Bench, played, played.chip_rate === sheet.chip_rate ? b : build(played), frames);
    const line = chipsOnWire(result, played, wanted.map(w => w.chips.length));
    self.postMessage({...answer, done: true, clocks: result.clock, got: result.got, line: line[0]?.chips,
                      right: line.every((l, i) => l?.chips === wanted[i].chips)});
  } catch (e) {
    self.postMessage(e instanceof DoesNotFit ? {...answer, ...wanted[0], refused: e.message} : {id, error: e.message || String(e)});
  }
};
