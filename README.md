# engine-ready

Is your chess engine ready for the testers of a rating list?

Testers write the same things back to authors again and again: which version is this? It loses
on time. It does not start on my computer. How do I turn off the book? Where does the network
come from? This script looks for those problems before you ask for a test, and prepares the
request with the details the testers want to know.

    pip install chess
    python engine_ready.py my-engine-1.0.exe
    python engine_ready.py java -jar my-engine-1.0.jar

It takes about two minutes with eight processor cores, longer with fewer. It prints what to
fix (`FIX`), what to look at (`LOOK`) and what is fine (`ok`), and writes `request.txt`.

| It checks | Because |
|---|---|
| the version number in the engine's name and in the file name | testers keep many versions of many engines |
| Hash can be set to 256 MB, one thread by default | the usual settings of the CCRL testers |
| own book, learning and limited strength are off | the lists use their own openings, and CCRL does not test engines that learn |
| the Windows program needs no unusual DLL | otherwise it does not start on another computer |
| nothing keeps running after `quit` | after a hundred games there would be a hundred processes |
| short games with a repeating clock and with an increment | crashes, illegal moves and losses on time |
| a game of 150 moves | some engines have room for 128 |

On Linux or macOS, add `--windows my-engine-1.0.exe` to look at the DLLs of your Windows build too.

What it does not do: measure strength, look for copied code, or check every UCI command. For
the commands there are `fastchess --compliance` and
[uci-test-suite](https://github.com/AnglerfishChess/uci-test-suite). Passing here does not mean
that anyone will test your engine: that is up to the testers, and their queue is long.

Read first how the list wants to be asked, for CCRL:
[How to get your engine tested](http://kirill-kryukov.com/chess/discussion-board/viewtopic.php?t=11975).
This is not an official CCRL tool.

`test_engine_ready.py` puts each fault into a small engine on purpose and checks that it is
found. It also tests every part by itself. GitHub runs it on Windows and Linux after each change
and on macOS once a week. The run fails if the tests cover less than 98% of the script:

    pip install pytest pytest-cov
    python -m pytest --cov=engine_ready --cov-branch --cov-report=term-missing

The code was written by an AI (Claude) under a person's direction. MIT licence: take it,
change it, rename it.
