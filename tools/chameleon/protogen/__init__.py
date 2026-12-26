"""Random protocols: a data sheet as a Python dict, a compiler that turns it
into two programs for the chip, and a judge that knows only the data sheet.

    sheet.py     what a data sheet is, its checks, and its text for people
    draw.py      a data sheet from a random number
    wire.py      the judge: a sender and a receiver in plain Python, written from
                 the rules in docs/random-protocols/README.md
    compiler.py  the data sheet to a sender and a receiver for the chip
    bench.py     both on the chip's RTL, at the pins (bench.cpp)
"""
