// The chip between a host and one wire each way, for bench.py.
//
//   ui[0]    the wire that the chip listens to: edges from the job
//   uo[0]    the wire that the chip drives: every edge goes back to Python
//   ui[7:5], uo[7]   the host's SPI, 5 MHz (docs/host-interface.md)
//
// It moves pins and words and knows nothing about protocols. One job on stdin:
//   P ADDRESS WORD...        the host writes words, before the clock count starts
//   S CLOCK LEVEL ...        edges of the wire, in clocks from then on
//   F ADDRESS WORD...        a frame to send: the words go to ADDRESS, then their
//                            number, less the first argument of N, to engine 0
//   N USERS
//   G CLOCKS QUIET           run, at most so long, until nothing happens for QUIET
// and the answer:
//   E CLOCK LEVEL ...        edges on uo[0], the first entry is the level at 0
//   R WORD...                a frame that engine 1 reported, read from memory
//   D CLOCKS SENT            the end

#include <cstdint>
#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "Vtt_um_vignesh_nagarajan_vn_chameleon.h"
#include "verilated.h"

using Words = std::vector<uint32_t>;
static Vtt_um_vignesh_nagarajan_vn_chameleon *top;
static int64_t now;
static int host_pins, line, seen;
static size_t next_edge;
static std::vector<std::pair<int64_t, int>> edges, out;

static void tick() {
  while (next_edge < edges.size() && edges[next_edge].first <= now) line = edges[next_edge++].second;
  top->ui_in = host_pins | line;
  top->clk = 0;
  top->eval();
  top->clk = 1;
  top->eval();
  now++;
  int level = top->uo_out & 1;
  if (level != seen) out.push_back({now, seen = level});
}
static void run(int n) { while (n--) tick(); }

enum { MOSI = 5, SCK = 6, CS_N = 7, MISO = 7 };
static void pin(int n, int v) { host_pins = (host_pins & ~(1 << n)) | v << n; }

static uint32_t shift(uint32_t word, int bits) {
  uint32_t in = 0;
  for (int b = bits - 1; b >= 0; b--) {
    pin(MOSI, word >> b & 1);
    run(6);
    in = in << 1 | (top->uo_out >> MISO & 1);
    pin(SCK, 1);
    run(6);
    pin(SCK, 0);
  }
  return in;
}
static void select(int command, int address) {
  pin(CS_N, 0);
  run(6);
  shift(command << 16 | address, 24);
}
static void release() { run(6); pin(CS_N, 1); run(12); }
static void write(int address, const Words &words) {
  select(1, address);
  for (uint32_t w : words) shift(w, 32);
  release();
}
static Words read(int address, int count) {
  Words words;
  select(2, address);
  shift(0, 8);
  while (count--) words.push_back(shift(0, 32));
  release();
  return words;
}

static int engine(int e, int offset) { return 0x1000 + 0x40 * e + offset; }
enum { TX_FIFO = 0x20, RX_FIFO = 0x21, FIFO_STATUS = 0x22 };

static void reset() {
  host_pins = 1 << CS_N;
  top->ena = 1;
  top->uio_in = 0;
  top->rst_n = 0;
  run(10);
  top->rst_n = 1;
  run(10);
}

int main() {
  top = new Vtt_um_vignesh_nagarajan_vn_chameleon;
  std::vector<std::pair<int, Words>> frames, setup;
  uint32_t users = 0;
  std::string text;
  while (std::getline(std::cin, text)) {
    std::istringstream in(text);
    std::string kind;
    in >> kind;
    if (kind == "P" || kind == "F") {
      int address;
      uint32_t word;
      Words words;
      in >> address;
      while (in >> word) words.push_back(word);
      (kind == "P" ? setup : frames).push_back({address, words});
    } else if (kind == "S") {
      int64_t clock;
      int level;
      edges.clear();
      while (in >> clock >> level) edges.push_back({clock, level});
    } else if (kind == "N") {
      in >> users;
    } else if (kind == "G") {
      int64_t most, rest;
      in >> most >> rest;
      std::vector<std::pair<int64_t, int>> wire;
      std::swap(wire, edges);                 // the wire rests until the chip is set up
      line = wire[0].second;
      next_edge = 0;
      reset();
      for (auto &w : setup) write(w.first, w.second);
      run(200);
      std::swap(wire, edges);
      now = 0;
      next_edge = 0;
      seen = top->uo_out & 1;
      out = {{0, seen}};
      size_t begun = 0, sent = 0;
      int64_t quiet = 0;
      while (now < most && now - quiet < rest) {
        if (read(engine(1, FIFO_STATUS), 1)[0] >> 2 & 3) {
          quiet = now;
          uint32_t w = read(engine(1, RX_FIFO), 1)[0];
          int from = w & 0xFFFF, to = w >> 16;
          printf("R");
          if (to > from && to - from <= 64) for (uint32_t v : read(from, to - from)) printf(" %u", v);
          printf("\n");
        }
        if (read(engine(0, FIFO_STATUS), 1)[0] >> 2 & 3) {
          read(engine(0, RX_FIFO), 1);
          sent++;
        }
        if (begun == sent && begun < frames.size()) {
          auto &f = frames[begun++];
          write(f.first, f.second);
          write(engine(0, TX_FIFO), {uint32_t(f.second.size()) - users});
        }
        if (next_edge < edges.size() || sent < frames.size()) quiet = now;
      }
      printf("E");
      for (auto &e : out) printf(" %lld %d", (long long)e.first, e.second);
      printf("\nD %lld %zu\n", (long long)now, sent);
      fflush(stdout);
      frames.clear();
      setup.clear();
    }
  }
}
