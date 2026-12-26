# Random Protocols

Everybody chooses the protocols of a demo. Here nobody does. A public random number invents 1,000 protocols that never existed, and a compiler turns the data sheet of each into two programs for the chip, a sender and a receiver. The hardware has been frozen since 2026-12-22 (tag `rtl-freeze-2`).

Sections 1 to 6 were pushed before the number existed. Section 7 on came after it.

## 1. What a Protocol Is

One wire, one direction, no clock line. A frame is a head, some fields, then an idle line. Every item below is drawn at random, with the ranges and weights in [draw.py](../../tools/chameleon/protogen/draw.py).

| Part | What is drawn |
|---|---|
| Rate | 10,000 to 4,000,000 chips a second, even on a log scale. A chip is the shortest time the line holds a level |
| Idle line | Low or high, for at least 20 to 150 chips after a frame |
| Head | 8 to 32 random chips. A receiver may look for the last 8 to 16 |
| Line code | NRZ, NRZI, Manchester, both kinds of biphase, Miller, two pulses of random lengths, a random block code (2 to 4 bits as 3 to 6 chips), or a random state machine (2 to 4 states, 2 or 3 chips a bit) |
| Stuffing | With NRZ and NRZI: one opposite bit after 3 to 7 equal ones |
| Bits around a unit | Start, stop and parity bits: for NRZ without stuffing always, for others in 20 % |
| Fields | Up to 2 constants or host values of 1 to 12 bits, a length, a payload of 1 to 32 units of 4 to 16 bits, a check, a closing constant. Each with its own bit order |
| Check | 60 % a CRC of 4 to 32 bits with random polynomial, start value and final XOR. 20 % a sum, 10 % an XOR, 10 % none. Over the whole frame or over the payload |
| Whitening | In 20 %: an LFSR of 5 to 16 bits over the payload |

A draw is a protocol only if a receiver can exist: the symbols can be told apart, the head cannot be found too early, and no data keeps the line still for more than 10 chips. Otherwise the same random stream draws again. `check()` in [sheet.py](../../tools/chameleon/protogen/sheet.py) decides that. It knows nothing about the chip or the compiler.

## 2. The Number

- **Beacon:** drand quicknet, as in the [public draw](../draw/README.md). One round every 3 seconds.
- **Round: 35171092**, due on 2026-12-26 at 20:24:00 UTC.
- Protocol `i` comes from SHA-256 of the text `randomness/i/count`, for `i` from 1 to 1,000. The payloads of its test come from the same number.
- The workflow [random protocols](../../.github/workflows/random-protocols.yaml) starts with the push of these rules. It logs that the round does not exist yet, waits for it, and runs the 1,000 protocols on GitHub's servers.

## 3. The Test

Verilator runs the Verilog that was frozen, [src/chameleon.v](../../src/chameleon.v). The [bench](../../tools/chameleon/protogen/bench.py) reaches the chip only through its pins: the host's SPI, one input and one output. One chip sends and receives at the same time.

- **Sending.** Four frames. Every edge has to be in its place, the frames have to equal those of the judge, and the judge has to read the values back.
- **Receiving.** Two frames as close as the data sheet allows. Then a frame with one damaged payload bit and a good one right behind it. The sender's clock is off by up to 0.5 % and every edge by up to 5 % of a chip. The chip has to report exactly what the judge reads. A damaged frame that the judge refuses must not be reported.

The [judge](../../tools/chameleon/protogen/wire.py) is a sender and a receiver in plain Python. It works from the data sheet and shares no code with the compiler except the reading of the sheet.

## 4. Counting

- **Pass:** both directions, with nothing wrong.
- **Fail:** anything else, a crash of the tools too.
- **Refused:** the compiler says that the protocol does not fit the chip, and why. That is no pass.

The result is passes out of 1,000. Nothing leaves the list, and no protocol runs twice. The first complete run counts. If the compiler gets better later, the new number stands next to the first one, not in its place.

## 5. Who Checks the Judge

The same author wrote the draw, the compiler and the judge, so they could share a mistake about what a data sheet means. Two things speak against that:

- **Real protocols.** [known.py](../../tools/chameleon/protogen/known.py) describes ten existing protocols as data sheets: NEC, SIRC and RC-5 remote controls, DALI, DSI, LIN, DMX512, S.Bus, HDMI CEC and Qi. They go through the same compiler and the same bench at their real rates, and sigrok, which this project did not write, reads the wire. They have been in the library before and add to no count.
- **A control.** The compiler gets a data sheet with one detail changed, the judge keeps the right one. The bench has to notice in both directions. The run does this for 200 of the protocols.

## 6. Known Before the Draw

The compiler was tried on the chip with about 1,600 protocols from other keys (`dev`, `rehearsal`, `control`). At the end none of them failed. Of 4,000 that were only compiled, 6 % were refused, all because the line was too fast. So the expected result is about 940 of 1,000, and the open question is whether one of them fails.

What this does not show:

- The space of protocols is ours. It has no second wire, no answer inside a frame, no collision and no analog level. The library has protocols with all of these except the last, written by hand.
- It is a simulation of the RTL, not of the gates and not of a chip.
