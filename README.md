# engine-ready

[![Tests](https://github.com/carlok/engine-ready/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/carlok/engine-ready/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/engine-ready)](https://pypi.org/project/engine-ready/)
[![Release](https://img.shields.io/github/v/release/carlok/engine-ready)](https://github.com/carlok/engine-ready/releases)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fcarlok%2Fengine-ready%2Fmain%2Fpyproject.toml)](https://github.com/carlok/engine-ready/blob/main/pyproject.toml)
[![License](https://img.shields.io/github/license/carlok/engine-ready)](https://github.com/carlok/engine-ready/blob/main/LICENSE)

Is your chess engine ready for the testers of a rating list?

Testers write the same things back to authors again and again: which version is this? It loses
on time. It does not start on my computer. How do I turn off the book? Where does the network
come from? This script looks for those problems before you ask for a test, and prepares the
request with the details the testers want to know.

## News

- **1.1.0**, 31 December 2026: it also mentions an engine without an author, without a score or with
  a score that is not a whole number, and a network option that was not tried.
- **1.0.2**, 30 December 2026: only this page is new, here and on PyPI. The checks are the same.
- **1.0.1**, 30 December 2026: on [PyPI](https://pypi.org/project/engine-ready/), so one short command is enough.
- **1.0.0**, 30 December 2026: checks of options, promotions, FEN positions, threads, networks and
  expected lines; colours, and JSON for other programs.

All versions and their files are in the [releases](https://github.com/carlok/engine-ready/releases).

## Run it

With [uv](https://docs.astral.sh/uv/) it is one command, and you do not even need Python:

    uvx engine-ready my-engine-1.0.exe

With Python 3.9 or newer:

    pip install engine-ready
    engine-ready my-engine-1.0.exe

Or take only the script, [`engine_ready.py`](https://github.com/carlok/engine-ready/releases/latest/download/engine_ready.py):

    pip install chess
    python engine_ready.py my-engine-1.0.exe
    python engine_ready.py java -jar my-engine-1.0.jar

It takes about two minutes with eight processor cores, longer with fewer. It prints what to
fix (`FIX`), what to look at (`LOOK`) and what is fine (`ok`), and writes `request.txt`:

    ❌ FIX  The file name says 1.0, the engine says 0.9.
    ⚠️  LOOK `OwnBook` is on by default. The lists use their own openings: better off.
    ✅ ok   Hash can be set to 256 MB (default 16).
    ✅ ok   It reads positions given as FEN: 12 of 12.
    ✅ ok   Nothing keeps running after `quit`.

    1 to fix, 1 to look at, 3 fine.

Colours and emoji are only for a screen. In a file or a pipe it is plain text. `NO_COLOR=1` turns
them off, `FORCE_COLOR=1` turns them on.

## What it checks

| It checks | Because |
|---|---|
| the version number in the engine's name and in the file name | testers keep many versions of many engines |
| the engine names its author | UCI asks for it, and so do the lists |
| Hash can be set to 256 MB, one thread by default | the usual settings of the CCRL testers |
| own book, learning and limited strength are off | the lists use their own openings, and CCRL does not test engines that learn |
| every option has a valid default and valid limits | with one wrong option, fastchess does not start the match |
| the Windows program needs no unusual DLL | otherwise it does not start on another computer |
| nothing keeps running after `quit` | after a hundred games there would be a hundred processes |
| short games with a repeating clock and with an increment | crashes, illegal moves and losses on time |
| a game of 150 moves | some engines have room for 128 |
| twelve positions given as FEN, where only en passant, a promotion or the answer to a castling move is legal, or castling is not allowed | an engine that overlooks a part of the FEN plays an illegal move |
| promotions in small letters | `c2c1Q` instead of `c2c1q` loses the game |
| it plays with two threads, and with its network in another folder | testers change these settings |
| the lines it shows are legal and start with its move; if they are as long as the mate they announce, they end in mate | programs for matches warn about it |
| it shows a score, in whole numbers | programs for matches use it to end decided games early |

On Linux or macOS, add `--windows my-engine-1.0.exe` to look at the DLLs of your Windows build too.

To test with other settings, add `--option NAME=VALUE` before the engine, as often as you like. They
are used in every check:

    engine-ready --option "EvalFile=D:\my nets\big.nnue" --option Threads=4 my-engine-1.0.exe

By itself, the script tries another folder only if the default of a network option is a file next to
the engine. If it is not, for example because the network is inside the program, the script says that
no other network was tried: give it one with `--option`. It cannot see whether an engine ignores the
path and silently uses another network.

## In a script or in CI

The exit code is 0 if there is nothing to fix, 1 if there is, and 2 if the command was wrong. With
`--json result.json` (or `--json -` for the standard output) other programs can read the result:

    {
      "format": 1,
      "tool": "engine-ready",
      "version": "1.1.0",
      "engine": {"name": "Toy 0.9", "author": "Ada", "file": "toy-1.0.exe"},
      "ready": false,
      "counts": {"fix": 1, "look": 1, "ok": 3},
      "notes": [{"check": "identity", "level": "fix", "text": "The file name says 1.0, the engine says 0.9."}, ...],
      "games": [{"clock": "10 s + 0.1 s per move", "problem": null, "moves": 143}, ...]
    }

The checks are called `dlls`, `start`, `identity`, `options`, `clock-and-quit`, `long-game`,
`positions`, `settings`, `games` and `lines`. The texts may change, these names and the levels
`fix`, `look` and `ok` will not without a new number of the format. On GitHub, for example:

    - run: pip install engine-ready
    - run: engine-ready --games 1 --json result.json ./my-engine

## What it does not do

It does not measure strength, look for copied code, or check every UCI command. For
the commands there are `fastchess --compliance` and
[uci-test-suite](https://github.com/AnglerfishChess/uci-test-suite). Passing here does not mean
that anyone will test your engine: that is up to the testers, and their queue is long.

Read first how the list wants to be asked, for CCRL:
[How to get your engine tested](http://kirill-kryukov.com/chess/discussion-board/viewtopic.php?t=11975).
This is not an official CCRL tool.

## Tests and thanks

`test_engine_ready.py` puts each fault into a small engine on purpose and checks that it is
found. It also tests every part by itself. GitHub runs it on Windows and Linux after each change
and on macOS once a week. The run fails if the tests cover less than 98% of the script:

    pip install pytest pytest-cov
    python -m pytest --cov=engine_ready --cov-branch --cov-report=term-missing

Thanks to Jeff (jromang) for suggesting the checks of options, promotions, networks, FEN positions
and expected lines. Their [Fastchess-GUI](https://github.com/jromang/fastchess-gui) checks engines
from the testers' side, and runs the tournaments too.

The code was written by an AI (Claude) under a person's direction. MIT licence: take it,
change it, rename it.
