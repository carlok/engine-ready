"""Unit tests, and a small engine with one fault at a time that the check has to find.

    python -m pytest test_engine_ready.py
    python -m pytest --cov=engine_ready --cov-branch --cov-report=term-missing
"""

import contextlib
import io
import json
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

import chess
import pytest

import engine_ready
from engine_ready import FIX, GOOD, LOOK

HERE = Path(__file__).parent
ENGINE = '''
import random, subprocess, sys, time
import chess
sys.stdout.reconfigure(encoding="utf-8")
FAULT = "%s"
board, moves = chess.Board(), 0
name = {"no version": "Toy", "accent": "\u0160ah 1.2"}.get(FAULT, "Toy 1.2")
while True:
    line = sys.stdin.readline()
    if not line:
        break
    words = line.split()
    if words[0] == "uci":
        if FAULT == "silent":
            time.sleep(60)
        print("id name", name, "" if FAULT == "no author" else "\\nid author Tester")
        print("option name Hash type spin default 16 min 1 max", 64 if FAULT == "small hash" else 1024)
        if FAULT == "book":
            print("option name OwnBook type check default true")
        if FAULT in ("no limits", "odd default"):
            print("option name Style type spin default 500", "" if FAULT == "no limits" else "min 0 max 100")
        if "threads" in FAULT:
            print("option name Threads type spin default 1 min 1 max 8")
        if "network" in FAULT:
            print("option name EvalFile type string default", "<inside>" if FAULT == "network inside" else "toy.nnue")
        print("uciok")
        if FAULT == "child":
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], stdout=subprocess.DEVNULL)
    elif words[0] == "setoption" and words[2] == "Threads" and FAULT == "one of two threads":
        sys.exit(1)
    elif words[0] == "setoption" and words[2] == "Threads" and "threads:" in FAULT:
        FAULT = FAULT.split(": ")[1]
    elif words[0] == "setoption" and words[2] == "EvalFile":
        if FAULT == "network beside it" and "engine ready" in line:
            sys.exit(1)
        name = words[4] if FAULT == "network without a space" else line.split(" value ")[1].strip()
        assert open(name).read() == "a network"
    elif words[0] == "isready":
        print("readyok")
    elif words[0] == "position":
        given = words[1] == "fen"
        if given and FAULT == "no fen":
            sys.exit(1)
        board = chess.Board(" ".join(words[2:8])) if given else chess.Board()
        if given and FAULT == "no en passant":
            board.ep_square = None
        if given and FAULT == "always white":
            board.turn = chess.WHITE
        if given and FAULT == "castles anyway":
            board.castling_rights = board.rooks & (chess.BB_A1 | chess.BB_H1 | chess.BB_A8 | chess.BB_H8)
        for move in words[words.index("moves") + 1:] if "moves" in words else []:
            if given and FAULT == "forgets the rook":  # the king moves alone
                board.set_piece_at(chess.parse_square(move[2:]), board.remove_piece_at(chess.parse_square(move[:2])))
                board.turn = not board.turn
            else:
                board.push_uci(move)
    elif words[0] == "go":
        moves += 1
        clock = int(words[words.index("wtime" if board.turn else "btime") + 1]) / 1000
        if FAULT == "no first move":
            sys.exit(1)
        elif FAULT == "slow":
            time.sleep(clock + 0.5)
        elif clock > 50:
            time.sleep(0 if FAULT == "instant" else 0.5)
        elif FAULT == "crash" and moves > 5:
            sys.exit(1)
        elif FAULT == "late" and moves > 5 and not given:
            time.sleep(clock + 0.2)
        elif FAULT == "hang" and moves > 5:
            continue
        elif FAULT == "short table" and board.fullmove_number > 128:
            sys.exit(1)
        answer = {"illegal": "a1a1", "no move": "0000"}.get(FAULT) if 5 < moves else None
        if FAULT == "wrong":
            answer = "a1a1"
        if FAULT == "lost" and board.fullmove_number > 128:
            answer = "a1a1"
        legal = sorted(board.legal_moves, key=str)
        if FAULT == "castles anyway":
            legal = [move for move in legal if board.is_castling(move)] or legal
        if not answer and legal:
            answer = str(legal[0] if given else random.choice(legal))
        if answer in map(str, legal) and FAULT != "no lines":
            other = str(legal[0] if str(legal[0]) != answer else legal[-1])
            line = {"illegal line": answer + " a1a1", "other line": other}.get(FAULT, answer)
            score = {"false mate": "mate 1", "odd score": "cp +0.10"}.get(FAULT, "cp 10")
            print("info depth 1 score", score, "pv", line)
        if FAULT == "capital" and len(answer) == 5:
            answer = answer[:4] + answer[4].upper()
        print("bestmove", answer or "0000")
    elif words[0] == "quit" and FAULT != "no quit":
        break
    sys.stdout.flush()
'''
ONLY_LOOK = ["no author", "book", "network inside", "no lines", "odd score", "illegal line", "other line", "false mate", "instant"]
FAULTS = {
    "none": None,
    "accent": None,
    "no version": "No version number in its name",
    "no author": "It does not say its author",
    "small hash": "Hash cannot be set to 256 MB",
    "book": "`OwnBook` is on by default",
    "no limits": "`Style` has no number for min and max",
    "odd default": "`Style` has 500 as default",
    "capital": "in small letters)",
    "threads and network": None,
    "one of two threads": "With 2 threads: it stopped running",
    "threads: wrong": "With 2 threads: illegal move a1a1.",
    "threads: slow": "With 2 threads: no 'bestmove' within 5 seconds.",
    "network beside it": "With its network toy.nnue in another folder: it stopped running",
    "network without a space": "With its network toy.nnue in another folder: it stopped running",
    "network inside": "No other network was tried for `EvalFile`",
    "no lines": "It never shows a score",
    "odd score": "Its score is not a whole number",
    "illegal line": "Its expected line has an illegal move",
    "other line": "Its last line does not start with the move it plays",
    "false mate": "It announces a mate that is none",
    "no fen": "of 12 positions given as FEN failed: castling is not allowed. First: it stopped running",
    "no en passant": "2 of 12 positions given as FEN failed: only en passant is legal. First: illegal move 0000",
    "always white": "of 12 positions given as FEN failed",
    "castles anyway": "4 of 12 positions given as FEN failed: castling is not allowed. First: illegal move e1g1",
    "forgets the rook": "4 of 12 positions given as FEN failed: castling moves the rook too. First: illegal move",
    "instant": "Does it read the clock?",
    "crash": "it stopped running",
    "late": "lost on time",
    "hang": "no 'bestmove' within",
    "illegal": "illegal move a1a1",
    "no move": "illegal move 0000",
    "short table": "After 150 moves in one game: it stopped running",
    "lost": "After 150 moves in one game: illegal move a1a1",
    "no first move": "it stopped running",
    "no quit": "does not stop within",
    "child": "keep running after `quit`",
}


@pytest.fixture
def toy(tmp_path):
    """The command for a toy engine with a fault."""

    def make(fault="none"):
        script = tmp_path / "toy-1.2.py"
        script.write_text(ENGINE % fault, encoding="utf-8")
        (tmp_path / "toy.nnue").write_text("a network")
        return [sys.executable, str(script)]

    return make


@pytest.fixture
def quick(monkeypatch, tmp_path):
    """Short clocks and little patience."""
    monkeypatch.setattr(engine_ready, "CLOCKS", [("repeating", 3.0, 20, 0.0), ("increment", 2.0, 0, 0.05)])
    monkeypatch.setattr(engine_ready, "MOST_MOVES", 45)
    monkeypatch.setattr(engine_ready, "OVERTIME", 1)
    monkeypatch.setattr(engine_ready, "PATIENCE", 2)
    monkeypatch.chdir(tmp_path)  # main() changes the folder; this puts it back


# --- The whole check


def remarks(text):
    found = [line for line in text.splitlines() if line.startswith((FIX, LOOK))]
    return [line for line in found if "of its time unused" not in line]  # the toy moves at once


@pytest.mark.parametrize("fault", FAULTS)
def test_finds_the_fault_and_nothing_else(fault, toy, quick, tmp_path, capsys):
    code = engine_ready.main(["--games", "1", "--request", "request.txt", *toy(fault)])
    shown = capsys.readouterr().out
    found = remarks(shown)
    if FAULTS[fault] is None:
        assert not found, shown
    else:
        kind = LOOK if fault in ONLY_LOOK else FIX
        assert found and all(line.startswith(kind) and FAULTS[fault] in line for line in found), shown
    assert code == int(any(line.startswith(FIX) for line in found))
    assert "Estimated strength" in (tmp_path / "request.txt").read_text(encoding="utf-8")


def test_from_the_command_line_with_the_real_clocks(toy, tmp_path):
    command = [sys.executable, HERE / "engine_ready.py", "--games", "1", "--request", tmp_path / "request.txt"]
    done = subprocess.run([*command, *toy()], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and not remarks(done.stdout), done.stdout + done.stderr
    written = (tmp_path / "request.txt").read_text(encoding="utf-8")
    assert "Toy 1.2 (request for testing)" in written and "2 of 2 short games" in written


def test_a_name_the_screen_cannot_show(toy, tmp_path):
    command = [sys.executable, HERE / "engine_ready.py", "--games", "0", "--request", tmp_path / "request.txt"]
    ascii_only = {**os.environ, "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0"}
    done = subprocess.run([*command, *toy("accent")], capture_output=True, text=True, timeout=60, env=ascii_only)
    assert done.returncode == 0, done.stderr
    assert "\u0160ah 1.2" in (tmp_path / "request.txt").read_text(encoding="utf-8")


def test_it_says_its_own_version(capsys):
    with pytest.raises(SystemExit) as stopped:
        engine_ready.main(["--version"])
    assert stopped.value.code == 0 and capsys.readouterr().out == f"engine-ready {engine_ready.__version__}\n"
    assert engine_ready.version_in(f"engine-ready {engine_ready.__version__}") == engine_ready.__version__


def test_no_engine_given(capsys):
    with pytest.raises(SystemExit):
        engine_ready.main([])
    assert "which engine?" in capsys.readouterr().err


def test_engine_that_does_not_exist(quick, tmp_path, capsys):
    (tmp_path / "bad.exe").write_bytes(b"not a program")
    assert engine_ready.main(["--windows", "bad.exe", "no-such-engine"]) == 1
    shown = capsys.readouterr().out
    assert f"{FIX} It does not start: " in shown and f"{FIX} bad.exe: not a Windows program" in shown


def test_engine_that_never_answers_is_stopped(toy, quick, monkeypatch, capsys):
    started = []

    class Watched(engine_ready.Engine):
        def __init__(self, command):
            super().__init__(command)
            started.append(self.process)

    monkeypatch.setattr(engine_ready, "Engine", Watched)
    monkeypatch.setattr(engine_ready, "START", 1)
    assert engine_ready.main(toy("silent")) == 1
    assert "It does not start: no 'uciok' within 1 seconds" in capsys.readouterr().out
    assert len(started) == 1 and started[0].poll() is not None


def test_engine_that_dies_at_its_first_move(toy, quick):
    assert engine_ready.check_life(toy("no first move"), {}) == [(FIX, "It does not play: it stopped running.")]


@pytest.fixture
def settings(monkeypatch):
    """The options that are set, as "name=value", start by start."""
    starts = []

    class Watched(engine_ready.Engine):
        def start(self, options):
            starts.append([f"{name}={value}" for name, value in options.items()])
            return super().start(options)

    monkeypatch.setattr(engine_ready, "Engine", Watched)
    return starts


def test_it_sets_the_hash(toy, quick, settings, capsys):
    engine_ready.main(["--games", "0", *toy()])
    assert settings == [[], ["Hash=256"], ["Hash=64"], ["Hash=64"]]


def test_the_options_that_are_given_are_used_everywhere(toy, quick, settings, tmp_path, capsys):
    given = ["--option", "evalfile=toy.nnue", "--option", "Threads=3", "--games", "1"]
    (tmp_path / "3").touch()  # a file with this name does not make 3 a path
    assert engine_ready.main([*given, *toy("threads and network")]) == 0, capsys.readouterr().out
    net = f"EvalFile={tmp_path / 'toy.nnue'}"  # the whole path: it starts somewhere else
    first, life, *others = settings
    assert first == [] and life == ["Hash=256", net, "Threads=3"] and len(others) == 6
    assert all(start == ["Hash=64", net, "Threads=3"] for start in others)  # and nothing else is tried
    assert "(with EvalFile, Threads set)" in (tmp_path / "request.txt").read_text(encoding="utf-8")


def test_a_given_hash_is_kept(toy, quick, settings, capsys):
    engine_ready.main(["--option", "hash=32", "--games", "0", *toy()])
    assert settings == [[], ["Hash=32"], ["Hash=32"], ["Hash=32"]]


@pytest.mark.parametrize(
    "option, said",
    [("Nothing=1", "the engine has no option Nothing"), ("Hash", "write NAME=VALUE, not Hash"), ("=1", "write NAME=VALUE, not =1")],
)
def test_an_option_that_is_wrong(option, said, toy, quick, capsys):
    with pytest.raises(SystemExit) as stopped:
        engine_ready.main(["--option", option, *toy()])
    assert stopped.value.code == 2 and said in capsys.readouterr().err


def test_output_that_is_not_a_screen(quick):
    with contextlib.redirect_stdout(io.StringIO()) as shown:
        assert engine_ready.main(["no-such-engine"]) == 1
    assert "It does not start" in shown.getvalue()


# --- What it shows


class Screen(io.StringIO):
    encoding, screen = "utf-8", True

    def isatty(self):
        return self.screen


NOTES = [("life", GOOD, "good"), ("games", FIX, "bad"), ("options", LOOK, "odd"), ("identity", GOOD, "fine")]
PLAIN = "FIX  bad\nLOOK odd\nok   good\nok   fine\n\n1 to fix, 1 to look at, 2 fine.\n"
IN_COLOUR = "\033[31mFIX \033[0m bad\n\033[33mLOOK\033[0m odd\n\033[32mok  \033[0m good\n\033[32mok  \033[0m fine\n\n1 to"


@pytest.fixture
def shown(monkeypatch):
    def show(system="posix", encoding="utf-8", screen=True, **environment):
        for name in ("NO_COLOR", "FORCE_COLOR", "WT_SESSION", "TERM"):
            monkeypatch.delenv(name, raising=False)
        for name, value in environment.items():
            monkeypatch.setenv(name, value)
        stream = Screen()
        stream.encoding, stream.screen = encoding, screen
        monkeypatch.setattr(engine_ready.os, "name", system)
        monkeypatch.setattr(engine_ready.os, "system", lambda command: 0)
        engine_ready.show(NOTES, stream)
        monkeypatch.undo()
        return stream.getvalue()

    return show


def test_a_screen_gets_colours_and_emoji(shown):
    first, second, third, *_ = shown().splitlines()
    assert first == "\u274c \033[31mFIX \033[0m bad" and second == "\u26a0\ufe0f  \033[33mLOOK\033[0m odd"
    assert third == "\u2705 \033[32mok  \033[0m good"
    assert shown(system="nt", WT_SESSION="1") == shown(screen=False, FORCE_COLOR="1") == shown()


def test_a_screen_that_cannot_show_emoji_gets_colours(shown):
    assert shown(encoding="cp1252").startswith(IN_COLOUR) and shown(encoding=None).startswith(IN_COLOUR)
    assert shown(system="nt").startswith(IN_COLOUR)  # the old Windows console


def test_everything_else_gets_plain_text(shown):
    assert shown(screen=False) == shown(NO_COLOR="1") == shown(NO_COLOR="1", FORCE_COLOR="1") == shown(TERM="dumb") == PLAIN


def test_json_in_a_file(toy, quick, tmp_path, capsys):
    assert engine_ready.main(["--games", "1", "--json", "result.json", *toy("small hash")]) == 1
    assert "FIX  Hash cannot be set" in capsys.readouterr().out
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert (result["format"], result["tool"], result["version"]) == (1, "engine-ready", engine_ready.__version__)
    assert result["ready"] is False and result["engine"] == {"name": "Toy 1.2", "author": "Tester", "file": "toy-1.2.py"}
    assert result["notes"][0] == {
        "check": "options", "level": "fix", "text": "Hash cannot be set to 256 MB, only from 1 to 64."
    }  # fmt: skip
    counts = {level: sum(note["level"] == level for note in result["notes"]) for level in ("fix", "look", "ok")}
    assert result["counts"] == counts and counts["fix"] == 1
    assert {note["check"] for note in result["notes"]} == {
        "identity", "options", "clock-and-quit", "long-game", "positions", "games", "lines"
    }  # fmt: skip
    assert [(game["clock"], game["problem"]) for game in result["games"]] == [("repeating", None), ("increment", None)]
    assert all(set(game) == {"clock", "problem", "moves"} and game["moves"] > 10 for game in result["games"])


def test_json_on_the_screen_is_alone_there(toy, quick, capsys):
    assert engine_ready.main(["--games", "0", "--json", "-", *toy("accent")]) == 0
    shown = capsys.readouterr()
    result = json.loads(shown.out)
    assert result["ready"] is True and result["engine"]["name"] == "\u0160ah 1.2" and result["games"] == []
    assert "ok   It reads positions" in shown.err and "The request is in" in shown.err


def test_json_of_an_engine_that_does_not_start(quick, tmp_path):
    assert engine_ready.main(["--json", "result.json", "no-such-engine"]) == 1
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["ready"] is False and result["engine"] == {"name": None, "author": None, "file": None}
    assert [(note["check"], note["level"]) for note in result["notes"]] == [("start", "fix")] and result["games"] == []


# --- Talking to the engine


def test_engine_answers_and_ends(toy):
    engine = engine_ready.Engine(toy())
    seen = engine.start({"Hash": "64"})
    assert "id name Toy 1.2" in seen and seen[-1] == "uciok"
    assert engine.quit() and engine.process.returncode == 0


def test_silence_and_a_dead_engine(toy):
    engine = engine_ready.Engine(toy())
    engine.start({})
    with pytest.raises(engine_ready.Problem, match="no 'bestmove' within 0 seconds"):
        engine.wait("bestmove", 0.1)
    engine.process.kill()
    engine.process.wait()
    with pytest.raises(engine_ready.Problem, match="it stopped running"):
        engine.wait("bestmove", 5)
    with pytest.raises(engine_ready.Problem, match="it stopped running"):
        for _ in range(3):
            engine.send("isready")
    assert engine.quit()


def test_an_engine_that_will_not_stop_is_stopped(toy):
    engine = engine_ready.Engine(toy("no quit"))
    engine.start({})
    assert not engine.quit(0.5)
    assert engine.process.poll() is not None


def test_running_and_family(monkeypatch):
    monkeypatch.setattr(engine_ready, "PATIENCE", 0.5)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        time.sleep(0.5)
        everyone, mine = engine_ready.running(), engine_ready.family(os.getpid())
        assert everyone[child.pid][0] == os.getpid() and "py" in everyone[child.pid][2].lower()
        assert {os.getpid(), child.pid} <= {process for process, _ in mine}
        theirs = engine_ready.family(child.pid)
        assert child.pid in {p for p, _ in theirs} and os.getpid() not in {p for p, _ in theirs}
        assert engine_ready.still_running(theirs)
    finally:
        child.kill()
        child.wait()
    monkeypatch.setattr(engine_ready, "PATIENCE", 5)
    assert engine_ready.still_running(theirs) == []
    assert engine_ready.family(child.pid) == set()


@pytest.mark.parametrize(
    "system, program, listed",
    [
        ("nt", "powershell", "1 0 0 System\n20 1 500 toy.exe\n\nnot a process\n300 20 600 net helper.exe\n40 20 400 old.exe\n"),
        ("posix", "ps", "    1     0 /sbin/init\n   20     1 /opt/toy\n\nnot a process\n  300    20 net helper\n"),
    ],
)
def test_how_it_asks_for_the_processes(system, program, listed, monkeypatch):
    asked = []

    def run(command, **_):
        asked.append(command[0])
        return subprocess.CompletedProcess(command, 0, stdout=listed)

    monkeypatch.setattr(engine_ready.subprocess, "run", run)
    monkeypatch.setattr(engine_ready, "Path", PurePosixPath)
    monkeypatch.setattr(engine_ready.os, "name", system)
    everyone, of_20 = engine_ready.running(), engine_ready.family(20)
    monkeypatch.undo()
    assert everyone[1][0] == 0 and everyone[20][2].startswith("toy") and everyone[300][2].startswith("net helper")
    assert {process for process, _ in of_20} == {20, 300}  # 40 is older than 20: not its child
    assert asked == [program, program]


def test_a_new_process_with_an_old_number(monkeypatch):
    monkeypatch.setattr(engine_ready, "PATIENCE", 0)
    monkeypatch.setattr(engine_ready, "running", lambda: {7: (1, 900, "other.exe"), 8: (7, 950, "left.exe")})
    assert engine_ready.still_running({(7, 100), (8, 950)}) == ["left.exe"]


def test_it_waits_for_a_process_that_is_closing(monkeypatch):
    answers = [{7: (1, 0, "slow")}, {7: (1, 0, "slow")}, {}]
    monkeypatch.setattr(engine_ready, "running", lambda: answers.pop(0))
    assert engine_ready.still_running({(7, 0)}) == [] and not answers


# --- The move


@pytest.mark.parametrize(
    "answer, fault",
    [
        ("h2h1q", None),
        ("h2h1n", None),
        ("h2h1Q", "illegal move h2h1Q (it must be h2h1q, in small letters)"),
        ("H2H1Q", "illegal move H2H1Q (it must be h2h1q, in small letters)"),
        ("h2h1", "illegal move h2h1"),
        ("h2h1K", "illegal move h2h1K"),
        ("0000", "illegal move 0000"),
        ("", "illegal move (none)"),
    ],
)
def test_fault_in_a_move(answer, fault):
    assert engine_ready.fault_in(answer, chess.Board("8/8/8/8/8/1K6/3N3p/k7 b - - 0 1")) == fault


def test_answer():
    assert engine_ready.answer_in(["info depth 1", "bestmove e2e4 ponder e7e5"]) == "e2e4"
    assert engine_ready.answer_in(["bestmove"]) == ""


# --- What it says about itself


@pytest.mark.parametrize(
    "name, version",
    [
        ("labzero-windows-x86_64-avx2", None),
        ("labzero-0.8.0-windows-x86_64-avx2", "0.8.0"),
        ("Stockfish 19", "19"),
        ("Toy 2.1 64-bit", "2.1"),
        ("toy_v3_avx512", "3"),
        ("toy-x86-64-v3", None),
        ("NGN 0.2.0-rc.1", "0.2.0-rc.1"),
        ("Toy", None),
        ("Lc0 v0.32.1+git.dirty", "0.32.1"),
        ("Lc0 32", "32"),
        ("4ku 5.1", "5.1"),
        ("Toy2 build 7 1.2", "1.2"),
        ("toy12", "12"),
        ("Toy 1.12a11", "1.12"),
        ("Toy 20261230", "20261230"),
        ("toy112a11", "112"),
        ("Lc0", None),
        ("Toy2 v7", "7"),
        ("Toy2-v7beta1-linux", "7beta1"),
        ("4ku", None),
    ],
)
def test_version(name, version):
    assert engine_ready.version_in(name) == version


@pytest.mark.parametrize(
    "name, file, expected",
    [
        ("Toy 1.2", "toy-1.2.exe", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        ("Toy 1.2.0", "toy-1.2.0-linux", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        ("Toy 1.2", "toy-1.2", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        ("Toy 1.2", "toy-1.2.jar", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        ("Toy 1.2", "toy12.exe", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        ("Toy 1.2", "toy.exe", [(GOOD, "name and version"), (LOOK, "No version number in the file name")]),
        ("Toy 1.1", "toy-1.2.exe", [(GOOD, "name and version"), (FIX, "file name says 1.2, the engine says 1.1")]),
        ("Toy", "toy-1.2.exe", [(FIX, "No version number in its name"), (GOOD, "file name has the version")]),
        ("Toy 1.2", None, [(GOOD, "name and version")]),
        ("Lc0 v0.32.1", "lc0", [(GOOD, "name and version"), (LOOK, "No version number in the file name lc0")]),
        ("Lc0 v0.32.1", "lc0-0.32.1.exe", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        ("Lc0 v0.32.1", "lc0-0.31.exe", [(GOOD, "name and version"), (FIX, "file name says 0.31, the engine says 0.32.1")]),
        ("Lc0", "lc0.exe", [(FIX, "No version number in its name"), (LOOK, "No version number in the file name")]),
        ("Rubi4 1.0", "rubi4.exe", [(GOOD, "name and version"), (LOOK, "No version number in the file name rubi4.exe")]),
        ("Toy12", "toy12.exe", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        ("Toy 1.12a11", "toy112a11.exe", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        ("4ku 5", "4ku-5.exe", [(GOOD, "name and version"), (GOOD, "file name has the version")]),
        (None, "toy-1.2.exe", [(FIX, "does not say its name")]),
    ],
)
def test_identity(name, file, expected):
    seen = ["Toy by Tester", *([f"id name {name}"] if name else []), "id author Tester", "uciok"]
    notes = engine_ready.check_identity(seen, Path(file) if file else None)
    assert [kind for kind, _ in notes] == [kind for kind, _ in expected]
    assert all(part in text for (_, text), (_, part) in zip(notes, expected))


@pytest.mark.parametrize("line", ["", "id author", "id author ", "info string id author Tester"])
def test_no_author(line):
    remark = (LOOK, "It does not say its author (`id author ...`). UCI asks for it, and the request needs it.")
    assert engine_ready.check_identity(["id name Toy 1.2", line, "uciok"], None)[1:] == [remark]
    assert engine_ready.check_identity([line, "uciok"], None)[1:] == [remark]  # and no name


HASH = "option name Hash type spin default 16 min 1 max 1024"


def test_read_options():
    seen = [
        "id name Toy",
        HASH,
        "option name Skill Level type spin default 20 min 0 max 20",
        "option name Clear Hash type button",
        "option name Style type combo default Very Solid var Very Solid var Normal",
        "option name File type string default <empty>",
        r"option name Net type string default C:\my nets\max 5 net.nnue",
        "option name Log type string default",
        "option name Offset  type spin  min -5 max 5 default -1",
        "option name Ponder type check default false",
        "option broken",
    ]
    options = engine_ready.read_options(seen)
    assert options["Hash"] == {"type": "spin", "default": "16", "min": "1", "max": "1024"}
    assert options["Skill Level"]["default"] == "20" and options["Clear Hash"] == {"type": "button"}
    assert options["Style"] == {"type": "combo", "default": "Very Solid", "var": ["Very Solid", "Normal"]}
    assert options["File"]["default"] == "<empty>" and options["Log"]["default"] == ""
    assert options["Net"] == {"type": "string", "default": r"C:\my nets\max 5 net.nnue"}
    assert options["Offset"] == {"type": "spin", "default": "-1", "min": "-5", "max": "5"}
    assert options["Ponder"] == {"type": "check", "default": "false"} and len(options) == 9


@pytest.mark.parametrize(
    "line, kind, part",
    [
        ("spin default 5", FIX, "`Style` has no number for min and max"),
        ("spin default 5 min 0", FIX, "`Style` has no number for max"),
        ("spin min 0 max 9", FIX, "`Style` has no number for default"),
        ("spin default auto min 0 max 9", FIX, "`Style` has no number for default"),
        ("spin default 500 min 0 max 100", FIX, "`Style` has 500 as default, but allows 0 to 100"),
        ("spin default -1 min 0 max 100", FIX, "`Style` has -1 as default, but allows 0 to 100"),
        ("spin default 5 min 9 max 0", FIX, "`Style` has 9 as min and 0 as max"),
        ("check", FIX, "`Style` has neither true nor false as default"),
        ("check default True", FIX, "`Style` has neither true nor false as default"),
        ("combo default Wild var Solid var Normal", LOOK, "`Style` has Wild as default, which is not in its list"),
        ("combo default solid var Solid var Normal", None, ""),
        ("combo var Solid", None, ""),
        ("spin default 0 min 0 max 0", None, ""),
        ("spin default -3 min -5 max +5", None, ""),
        ("spin default 0.5 min 0 max 1.5", None, ""),
        ("spin default 1 min 0 max 99999999999", None, ""),
        ("check default true", None, ""),
        ("spin default 64 min 1 max 1024 MB", None, ""),
        ("spin default 64 min 1 max 1024 var 16 var 32", None, ""),
        ("check default false min 0 max 0", None, ""),
        ("string", None, ""),
        ("string default", None, ""),
        ("button", None, ""),
    ],
)
def test_declarations(line, kind, part):
    notes = engine_ready.check_declarations(["id name Toy", HASH, f"option name Style type {line}", "uciok"])
    assert [k for k, _ in notes] == ([kind] if kind else []) and all(part in text for _, text in notes), notes


def test_many_wrong_declarations_make_one_remark():
    lines = [f"option name P{i} type spin default 5" for i in range(5)]
    ((kind, text),) = engine_ready.check_declarations(lines)
    assert kind == FIX and text.startswith("5 options ") and "`P2`" in text and "`P3`" not in text
    assert text.endswith(", and 2 more.")


def test_option_lines_that_cannot_be_read():
    notes = engine_ready.check_declarations(["option broken", "option name NoType", "optional", HASH])
    assert notes == [(LOOK, "Not a complete option: `option broken`."), (LOOK, "Not a complete option: `option name NoType`.")]


@pytest.mark.parametrize(
    "lines, kind, part",
    [
        ([], LOOK, "No `Hash` option"),
        ([HASH], GOOD, "Hash can be set to 256 MB (default 16)"),
        (["option name hash type spin default 16 min 1 max 256"], GOOD, "Hash can be set"),
        (["option name Hash type spin default 16 min 1 max 255"], FIX, "only from 1 to 255"),
        (["option name Hash type spin default 512 min 512 max 1024"], FIX, "only from 512 to 1024"),
        (["option name Hash type spin default 256 min 256 max 1024"], GOOD, "Hash can be set"),
        (["option name Hash type string default big"], FIX, "Hash cannot be set to 256 MB"),
        (["option name Hash type spin default 16"], LOOK, "does not say how large it may be"),
        (["option name Hash type spin default 16 min 1 max 1024 MB"], GOOD, "Hash can be set"),
        (["option name Hash type spin default +16 min +1 max +1024"], GOOD, "Hash can be set"),
        (["option name Hash type spin default 16 min 1"], LOOK, "does not say how large it may be"),
        (["option name Hash type spin default 16 max 1024"], GOOD, "Hash can be set"),
        ([HASH, "option name Threads type spin default 4 min 1 max 8"], LOOK, "more than one thread"),
        ([HASH, "option name OwnBook type check default true"], LOOK, "`OwnBook` is on"),
        ([HASH, "option name Learning type check default true"], LOOK, "`Learning` is on"),
        ([HASH, "option name UCI_LimitStrength type check default true"], FIX, "a weaker engine"),
        ([HASH, *(f"option name P{i} type spin default 1 min 0 max 9" for i in range(25))], LOOK, "26 options"),
    ],
)
def test_options(lines, kind, part):
    notes = engine_ready.check_options(engine_ready.read_options(lines))
    assert any(k == kind and part in text for k, text in notes), notes
    assert sum(k != GOOD for k, _ in notes) == (kind != GOOD)


def test_options_without_a_remark():
    lines = [
        HASH,
        "option name Threads type spin default 1 min 1 max 8",
        "option name Threads2 type spin default auto",
        "option name OwnBook type check default false",
        "option name Ponder type check default true",
        "option name UCI_LimitStrength type check default false",
        *(f"option name P{i} type spin default 1 min 0 max 9" for i in range(19)),
    ]
    assert [kind for kind, _ in engine_ready.check_options(engine_ready.read_options(lines))] == [GOOD]


# --- The Windows program


def windows_program(*dlls, wide=True, sections=1):
    """The smallest file with an import table, which is in the last section."""
    start, table, optional = 0x200, 20 * (len(dlls) + 1), 240 if wide else 224
    names, places = b"", []
    for dll in dlls:
        places.append(0x1000 + table + len(names))
        names += dll.encode() + b"\0"
    data = bytearray(start)
    data[:2], data[0x3C:0x40] = b"MZ", struct.pack("<I", 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", data, 0x86, sections)
    struct.pack_into("<H", data, 0x94, optional)
    struct.pack_into("<H", data, 0x98, 0x20B if wide else 0x10B)
    struct.pack_into("<I", data, 0x98 + (120 if wide else 104), 0x1000 if dlls else 0)
    for i in range(sections):  # the ones before are somewhere else
        address = 0x1000 if i == sections - 1 else 0x5000 + 0x1000 * i
        struct.pack_into("<IIII", data, 0x98 + optional + 40 * i + 8, 0x1000, address, 0x1000, start)
    entries = b"".join(struct.pack("<IIIII", 0, 0, 0, place, 0) for place in places) + bytes(20)
    return bytes(data) + entries + names


@pytest.mark.parametrize("wide", [True, False])
def test_needed_dlls(wide):
    assert engine_ready.needed_dlls(windows_program("KERNEL32.dll", "gc.dll", wide=wide)) == ["KERNEL32.dll", "gc.dll"]
    assert engine_ready.needed_dlls(windows_program("gc.dll", wide=wide, sections=2)) == ["gc.dll"]
    assert engine_ready.needed_dlls(windows_program(wide=wide)) == []


def test_missing_dlls(tmp_path):
    exe = tmp_path / "toy.exe"
    exe.write_bytes(windows_program("KERNEL32.dll", "api-ms-win-crt-heap-l1-1-0.dll"))
    assert engine_ready.check_windows(exe) == [(GOOD, "toy.exe needs no extra DLLs.")]
    exe.write_bytes(windows_program("KERNEL32.dll", "libstdc++-6.dll", "VCRUNTIME140.dll"))
    kind, text = engine_ready.check_windows(exe)[0]
    assert kind == FIX and "libstdc++-6.dll, VCRUNTIME140.dll" in text
    (tmp_path / "libstdc++-6.dll").touch()
    assert "libstdc++" not in engine_ready.check_windows(exe)[0][1]


@pytest.mark.parametrize("wrong", ["empty", "text", "cut", "table"])
def test_damaged_windows_programs(wrong, tmp_path):
    good = windows_program("KERNEL32.dll")
    table = good[:0x110] + struct.pack("<I", 0x9000) + good[0x114:]
    exe = tmp_path / "toy.exe"
    exe.write_bytes({"empty": b"", "text": b"hello " * 50, "cut": good[:0x90], "table": table}[wrong])
    assert engine_ready.check_windows(exe)[0][0] == FIX


def test_missing_windows_program(tmp_path):
    assert engine_ready.check_windows(tmp_path / "none.exe")[0][0] == FIX


# --- Other settings


NET = "option name EvalFile type string default toy.nnue"
THREADS = "option name Threads type spin default 1 min 1 max 8"


@pytest.mark.parametrize(
    "lines, settings, expected",
    [
        ([NET, THREADS], {}, ("Threads", ["EvalFile"], [])),
        ([NET, THREADS], {"EvalFile": "x", "Threads": "3"}, (None, [], [])),
        ([NET.replace("EvalFile", "Weights_File")], {}, (None, ["Weights_File"], [])),
        ([NET.replace("EvalFile", "Net Path")], {}, (None, ["Net Path"], [])),
        ([NET.replace("EvalFile", "Log")], {}, (None, [], [])),
        ([NET.replace("toy.nnue", "inside.nnue")], {}, (None, [], ["EvalFile"])),
        ([NET.replace("toy.nnue", "inside.nnue")], {"EvalFile": "x"}, (None, [], [])),
        ([NET.replace("toy.nnue", "<empty>")], {}, (None, [], ["EvalFile"])),
        ([NET.replace("toy.nnue", "")], {}, (None, [], ["EvalFile"])),
        ([NET.replace("toy.nnue", ".")], {}, (None, [], ["EvalFile"])),
        ([NET, NET.replace("EvalFile", "Net2").replace("toy", "inside")], {}, (None, ["EvalFile"], ["Net2"])),
        ([NET.replace("string", "check")], {}, (None, [], [])),
        ([NET.replace("EvalFile", "Log").replace("toy.nnue", "<empty>")], {}, (None, [], [])),
        ([THREADS.replace("max 8", "max 1")], {}, (None, [], [])),
        ([THREADS.replace("max 8", "")], {}, (None, [], [])),
        ([], {}, (None, [], [])),
    ],
)
def test_what_else_can_be_set(lines, settings, expected, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "toy.nnue").touch()
    assert engine_ready.other_settings(engine_ready.read_options(lines), settings) == expected


def test_networks_that_are_not_tried(toy, quick, settings):
    inside = NET.replace("toy.nnue", "<inside>")
    options = engine_ready.read_options([inside, inside.replace("EvalFile", "Small Net")])
    ((kind, text),) = engine_ready.check_settings(toy("network inside"), options, {})
    assert kind == LOOK and settings == []
    assert text == (
        "No other network was tried for `EvalFile`, `Small Net`: the default is not a file next to the engine. "
        'To try one, add `--option "EvalFile=FILE"`.'
    )


def test_other_settings(toy, quick, settings, tmp_path):
    options = engine_ready.read_options([NET, THREADS])
    notes = engine_ready.check_settings(toy("threads and network"), options, {"Hash": "64"})
    said = "It plays with 2 threads. It plays with its network toy.nnue in another folder.".split(". ")
    assert notes == [(GOOD, said[0] + "."), (GOOD, said[1])]
    assert settings[0] == ["Hash=64", "Threads=2"]
    hash_, net = settings[1]
    copy = Path(net.split("=")[1])
    assert hash_ == "Hash=64" and copy.is_absolute() and " " in copy.parent.name and copy.name == "toy.nnue"
    assert not copy.parent.exists() and (tmp_path / "toy.nnue").exists()


def test_two_networks_move_together(toy, quick, settings, tmp_path):
    (tmp_path / "small").mkdir()
    (tmp_path / "small" / "toy.nnue").write_text("a network")  # the same name in another place
    options = engine_ready.read_options([NET, NET.replace("EvalFile", "EvalFileSmall").replace("toy", "small/toy")])
    ((kind, text),) = engine_ready.check_settings(toy("threads and network"), options, {})
    assert kind == GOOD and "networks toy.nnue, toy.nnue in" in text
    first, second = (Path(setting.split("=")[1]) for setting in settings[0])
    assert first != second and first.name == second.name == "toy.nnue"


@pytest.fixture
def temporary(tmp_path, monkeypatch):
    """An empty folder for temporary files."""
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(engine_ready.tempfile, "tempdir", str(folder))
    return folder


def test_a_folder_that_many_engines_cannot_read(toy, quick, temporary, monkeypatch):
    accent = temporary / "Zo\u00e9"
    accent.mkdir()
    monkeypatch.setattr(engine_ready.tempfile, "tempdir", str(accent))
    ((kind, text),) = engine_ready.check_settings(toy("network beside it"), engine_ready.read_options([NET]), {})
    assert kind == LOOK and "was not tried: " in text and "Zo\u00e9" in text and not list(accent.iterdir())


def test_a_network_of_several_files(toy, quick, temporary, monkeypatch, tmp_path):
    for name in ("toy.nnue.data", "toy.nnue_more", "other.nnue"):
        (tmp_path / name).write_text(name)
    copied = []
    copy = engine_ready.shutil.copyfile
    monkeypatch.setattr(engine_ready.shutil, "copyfile", lambda a, b: copied.append(Path(b).name) or copy(a, b))
    ((kind, _),) = engine_ready.check_settings(toy("threads and network"), engine_ready.read_options([NET]), {})
    assert kind == GOOD and sorted(copied) == ["toy.nnue", "toy.nnue.data", "toy.nnue_more"]
    assert not list(temporary.iterdir())


def test_nothing_is_left_after_control_c(toy, quick, temporary, monkeypatch):
    def interrupted(*_):
        assert list(temporary.iterdir())
        raise KeyboardInterrupt

    monkeypatch.setattr(engine_ready, "think", interrupted)
    with pytest.raises(KeyboardInterrupt):
        engine_ready.check_settings(toy("threads and network"), engine_ready.read_options([NET]), {})
    assert not list(temporary.iterdir())


def test_no_room_for_a_copy_of_the_network(toy, quick, temporary, monkeypatch):
    def full(*_):
        raise OSError("disk full")

    monkeypatch.setattr(engine_ready.shutil, "copyfile", full)
    notes = engine_ready.check_settings(toy(), engine_ready.read_options([NET]), {})
    assert notes == [(LOOK, "Its network toy.nnue in another folder was not tried: disk full.")]
    assert not list(temporary.iterdir())


# --- Positions given as FEN


def test_the_positions_come_in_both_colours():
    positions = engine_ready.POSITIONS
    assert len(positions) == 12 and len({fen for _, fen, _ in positions}) == 12
    for (what, fen, moves), (same, mirrored, answered) in zip(positions[::2], positions[1::2]):
        assert what == same and chess.Board(fen).mirror().fen() == mirrored
        assert [move.translate(str.maketrans("18", "81")) for move in moves.split()] == answered.split()


@pytest.mark.parametrize("what, fen, moves", engine_ready.POSITIONS)
def test_only_an_engine_that_reads_all_of_it_can_answer(what, fen, moves):
    board = chess.Board(fen)
    assert board.is_valid()
    if what == "castling is not allowed":  # it would be the only mate, so an engine that thinks it may castle does
        castling = {"e1g1", "e1c1", "e8g8", "e8c8"}
        assert not castling & {move.uci() for move in board.legal_moves}
        board.castling_rights = board.rooks
        mates = []
        for move in list(board.legal_moves):
            board.push(move)
            mates += [move.uci()] if board.is_checkmate() else []
            board.pop()
        assert len(mates) == 1 and mates[0] in castling
    elif what == "castling moves the rook too":
        rook, alone = board.rooks, board.copy()
        assert board.is_castling(chess.Move.from_uci(moves))
        board.push_uci(moves)
        assert board.rooks != rook and board.legal_moves.count() == 1
        king = chess.Move.from_uci(moves)
        alone.set_piece_at(king.to_square, alone.remove_piece_at(king.from_square))
        alone.turn, alone.castling_rights = not alone.turn, 0
        assert alone.is_valid() and alone.legal_moves.count() > 3
    elif what == "only en passant is legal":
        (move,) = board.legal_moves
        assert board.is_en_passant(move)
        board.ep_square = None
        assert not any(board.legal_moves)
    else:
        assert what == "only a promotion is legal" and all(move.promotion for move in board.legal_moves)


def test_positions(toy, quick):
    assert engine_ready.check_positions(toy(), {}) == [(GOOD, "It reads positions given as FEN: 12 of 12.")]


def test_each_position_is_a_new_game(toy, quick, monkeypatch):
    sent = []

    class Watched(engine_ready.Engine):
        def send(self, line):
            sent.append(line.split(" ")[0])
            super().send(line)

    monkeypatch.setattr(engine_ready, "Engine", Watched)
    engine_ready.check_positions(toy(), {})
    assert sent == ["uci", "isready", *["ucinewgame", "position", "isready", "go"] * 12, "quit"]


def test_positions_after_a_crash(toy, quick):
    ((kind, text),) = engine_ready.check_positions(toy("no fen"), {})
    assert kind == FIX and text.startswith("1 of 12") and text.endswith(" The other 11 were not tried.")
    assert engine_ready.POSITIONS[0][1] in text


def test_positions_when_it_does_not_even_start(toy, quick, monkeypatch):
    monkeypatch.setattr(engine_ready, "START", 1)
    assert engine_ready.check_positions(toy("silent"), {}) == [(FIX, "It does not start: no 'uciok' within 1 seconds.")]


# --- Games


def test_long_game_could_really_be_played():
    board = chess.Board()
    for move in engine_ready.long_game():
        assert not board.is_game_over(claim_draw=True)
        board.push_uci(move)
    assert board.fullmove_number > engine_ready.LONG_GAME and not board.is_game_over(claim_draw=True)


def test_openings_are_legal():
    for opening in engine_ready.OPENINGS:
        board = chess.Board()
        for move in opening.split():
            board.push_uci(move)


class Script:
    """Stands in for an engine: plays given moves and says how long each one took."""

    moves, takes = [], 0.0

    def __init__(self, command):
        self.sent, self.ended = [], False
        type(self).all.append(self)

    def start(self, options):
        return []

    def send(self, line):
        self.sent.append(line)

    def wait(self, word, seconds):
        if word != "bestmove":
            return time.perf_counter(), [word]
        played = len(next(line for line in reversed(self.sent) if line.startswith("position")).split()) - 3
        return time.perf_counter() + self.takes, ["info depth 1", f"bestmove {self.moves[played]}"]

    def quit(self):
        self.ended = True


@pytest.fixture
def scripted(monkeypatch):
    def play(clock, moves, takes=0.0, opening="f2f3"):
        monkeypatch.setattr(Script, "all", [], raising=False)
        monkeypatch.setattr(Script, "moves", moves)
        monkeypatch.setattr(Script, "takes", takes)
        monkeypatch.setattr(engine_ready, "Engine", Script)
        game = engine_ready.play(["toy"], {}, clock, opening)
        assert len(Script.all) == 2 and all(engine.ended for engine in Script.all)
        white, black = ([line for line in engine.sent if line.startswith("go")] for engine in Script.all)
        return game, white, black

    return play


def test_a_game_to_mate(scripted):
    game, _, _ = scripted(("c", 10.0, 0, 0.1), ["f2f3", "e7e5", "g2g4", "d8h4"])
    assert game["problem"] is None and game["moves"] == 4 and game["unused"] == []


LONG = engine_ready.long_game()


def clocks(line):
    words = line.split()
    return [int(words[words.index(word) + 1]) / 1000 for word in ("wtime", "btime")]


def test_the_clock_with_an_increment(scripted):
    _, white, black = scripted(("c", 10.0, 0, 0.1), LONG, takes=1.0, opening=LONG[0])
    assert clocks(black[0]) == pytest.approx([10.0, 10.0], abs=0.05)
    assert clocks(white[0]) == pytest.approx([10.0, 9.1], abs=0.05)
    assert clocks(black[1]) == pytest.approx([9.1, 9.1], abs=0.05)
    assert all(line.endswith("winc 100 binc 100") and "movestogo" not in line for line in white + black)


def test_the_clock_that_is_refilled(scripted, monkeypatch):
    monkeypatch.setattr(engine_ready, "MOST_MOVES", 7)
    game, white, black = scripted(("c", 10.0, 3, 0.0), LONG, takes=2.0, opening=LONG[0])
    assert [int(line.split()[-1]) for line in black[:4]] == [3, 2, 1, 3]
    assert all("inc" not in line for line in white + black)
    assert clocks(black[3])[1] == pytest.approx(14.0, abs=0.1)
    assert game["unused"] == pytest.approx([0.4] * 4, abs=0.05)  # twice for each side


def test_a_loss_on_time(scripted):
    game, _, _ = scripted(("c", 2.0, 0, 0.0), LONG, takes=1.5, opening=LONG[0])
    assert re.fullmatch(r"lost on time, (9\d\d|10\d\d) ms too late at move 2", game["problem"]), game


@pytest.mark.parametrize("too_late, lost", [(-0.05, False), (0.05, False), (0.2, True)])
def test_what_it_forgives_the_clock(too_late, lost, scripted, monkeypatch):
    monkeypatch.setattr(engine_ready, "GRACE", 0.1)
    monkeypatch.setattr(engine_ready, "MOST_MOVES", 1)
    game, _, _ = scripted(("c", 2.0, 0, 0.0), LONG, takes=2.0 + too_late, opening=LONG[0])
    assert bool(game["problem"]) == lost


def test_an_illegal_move_and_no_move(scripted):
    for answer in ("e7e4", "0000", "a1a1", "(none)", "e2e9"):
        game, _, _ = scripted(("c", 2.0, 0, 0.0), ["f2f3", answer])
        assert game["problem"].startswith(f"illegal move {answer} in ")


def test_unused_time_with_an_increment(scripted, monkeypatch):
    monkeypatch.setattr(engine_ready, "MOST_MOVES", 30)
    game, _, _ = scripted(("c", 10.0, 0, 0.1), LONG, takes=0.2, opening=LONG[0])
    assert game["problem"] is None and game["moves"] == 61
    assert game["unused"] == pytest.approx([7 / 13, 7 / 13], abs=0.02)


def games(problems=(), unused=()):
    names = [clock[0] for clock in engine_ready.CLOCKS]
    return [{"clock": name, "problem": p, "moves": 9, "unused": list(unused)} for name in names for p in problems]


def test_check_games():
    assert [kind for kind, _ in engine_ready.check_games(games([None, None], [0.6]))] == [GOOD, GOOD]
    assert engine_ready.check_games([]) == []  # no game played: nothing to praise
    assert engine_ready.check_games(games([None]))[0][1] == f"{engine_ready.CLOCKS[0][0]}: 1 game without a problem."
    assert engine_ready.check_games(games([None, None]))[0][1].endswith(": 2 games without a problem.")
    notes = engine_ready.check_games(games([None, "lost on time", "it stopped running"]))
    assert all(kind == FIX and "2 of 3 games failed. First: lost on time." in text for kind, text in notes)
    only_the_first = [*games([None])[1:], *games(["late"])[:1]]
    assert [kind for kind, _ in engine_ready.check_games(only_the_first)] == [FIX, GOOD]
    notes = engine_ready.check_games(games([None], [0.7, 0.9]))
    assert [kind for kind, _ in notes] == [GOOD, LOOK] * 2 and "leaves 80% of its time" in notes[1][1]


# --- The lines it shows


@pytest.mark.parametrize(
    "line, moves, mate, bound, first",
    [
        ("info depth 9 score cp 12 nodes 5 pv e2e4 e7e5", ["e2e4", "e7e5"], None, False, True),
        ("info depth 9 multipv 1 score mate 3 pv e2e4", ["e2e4"], 3, False, True),
        ("info depth 9 multipv 2 score mate -3 pv e2e4", ["e2e4"], -3, False, False),
        ("info depth 9 score cp 5 lowerbound pv e2e4", ["e2e4"], None, True, True),
        ("info depth 9 score mate 1 upperbound pv e2e4", ["e2e4"], 1, True, True),
        ("info pv e2e4 e7e5 score mate 2 depth 9", ["e2e4", "e7e5"], 2, False, True),
        ("info depth 9 pv a7a8Q a1a1q x string e2e4", ["a7a8Q", "a1a1q"], None, False, True),
        ("info score mate pv e2e4", ["e2e4"], None, False, True),
        ("info depth 9 score cp 12", [], None, False, True),
        ("info depth 9 score cp 12 pv", [], None, False, True),
        ("info string the pv e2e4 is a mate 3", [], None, False, True),
        ("pv e2e4", [], None, False, True),
        ("", [], None, False, True),
    ],
)
def test_read_line(line, moves, mate, bound, first):
    assert engine_ready.read_line(line) == (moves, mate, bound, first)


START = chess.STARTING_FEN
MATE = "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1"  # a1a8
CASTLE = "8/8/8/8/8/8/7k/R3K3 w Q - 0 1"


@pytest.mark.parametrize(
    "fen, lines, move, faults",
    [
        (START, ["pv e2e4 e7e5"], "e2e4", []),
        (START, [], "e2e4", []),
        (START, ["score cp 1"], "e2e4", []),
        # illegal moves in a line
        (START, ["pv e2e4 e2e4"], "e2e4", ["illegal"]),
        (START, ["pv e2e5", "pv e2e4"], "e2e4", ["illegal"]),
        (START, ["pv e2e4 e7e4", "pv e2e4 a7a4", "pv e2e4"], "e2e4", ["illegal"]),
        (START, ["multipv 2 pv d2d5", "multipv 1 pv e2e4"], "e2e4", ["illegal"]),
        (START, ["score cp 5 upperbound pv e2e5", "pv e2e4"], "e2e4", ["illegal"]),
        (MATE, ["score mate 1 pv a1a8 g8h8"], "a1a8", ["illegal"]),
        (CASTLE, ["pv e1c1"], "e1c1", []),
        (CASTLE, ["pv e1a1"], "e1c1", ["illegal", "other"]),
        ("8/P7/8/8/8/8/7k/K7 w - - 0 1", ["pv a7a8Q"], "a7a8q", []),
        # another move than the one it plays
        (START, ["pv d2d4"], "e2e4", ["other"]),
        (START, ["pv d2d4", "pv e2e4"], "e2e4", []),
        (START, ["pv e2e4", "multipv 2 pv d2d4", "score cp 1"], "e2e4", []),
        (START, ["pv d2d4", "score cp 9 lowerbound pv e2e4"], "e2e4", []),
        (START, ["pv e2e4", "score cp 9 lowerbound pv d2d4"], "e2e4", []),
        # a mate that is none
        (MATE, ["score mate 1 pv a1a8"], "a1a8", []),
        (MATE, ["score mate 1 pv a1a7"], "a1a7", ["mate"]),
        (MATE, ["score mate 1 pv a1a7 g8f8"], "a1a7", ["mate"]),
        (MATE, ["score mate 2 pv a1a7"], "a1a7", []),
        (MATE, ["score mate 1 upperbound pv a1a7"], "a1a7", []),
        (MATE, ["score mate 0 pv a1a7"], "a1a7", []),
        ("6k1/5ppp/8/8/8/8/r7/1r4K1 w - - 0 1", ["score mate -1 pv g1h1"], "g1h1", ["illegal"]),
        ("k7/8/1K6/8/8/8/8/6R1 b - - 0 1", ["score mate -1 pv a8b8 g1g8"], "a8b8", []),
        ("k7/8/1K6/8/8/8/8/6R1 b - - 0 1", ["score mate -1 pv a8b8 g1g7"], "a8b8", ["mate"]),
    ],
)
def test_faults_in_lines(fen, lines, move, faults):
    found = engine_ready.faults_in_lines(chess.Board(fen), [*(f"info {line}" for line in lines), f"bestmove {move}"])
    assert list(found) == faults
    assert all(example.startswith("`info ") and fen in example for example in found.values())


def test_check_lines():
    board = chess.Board()
    good, silent = (board, ["info pv e2e4", "bestmove e2e4"]), (board, ["bestmove e2e4"])
    illegal, other = (board, ["info pv e2e4 a1a1", "bestmove e2e4"]), (board, ["info pv d2d4", "bestmove e2e4"])
    assert engine_ready.check_lines([]) == engine_ready.check_lines([{"said": [silent]}]) == []
    for line in ("info string using pv table", "info depth 1 pv", "info depth 1 score cp 3"):
        assert engine_ready.check_lines([{"said": [(board, [line, "bestmove e2e4"])]}]) == []
    for line in ("info pv Nf3 Nf6", "info depth 1 pv E2E4", "info pv 0000 e7e5"):
        ((kind, text),) = engine_ready.check_lines([{"said": [(board, [line, "bestmove e2e4"]), silent]}])
        assert kind == LOOK and text == f"Its expected lines are not moves like e2e4. First: `{line}`."
    assert engine_ready.check_lines([{"said": [good, silent]}]) == [(GOOD, "The lines it expects are legal and start with its move.")]
    notes = engine_ready.check_lines([{"said": [good, illegal]}, {"said": [other, illegal]}])
    assert [kind for kind, _ in notes] == [LOOK, LOOK]
    assert notes[0][1].startswith("Its expected line has an illegal move (2 of 4 moves). First: `info pv e2e4 a1a1` in ")
    assert notes[1][1].startswith("Its last line does not start with the move it plays (1 of 4 moves). First: `info pv d2d4`")


@pytest.mark.parametrize(
    "line, said",
    [
        ("info depth 9 score cp 12 pv e2e4", None),
        ("info depth 9 score cp -12", None),
        ("info depth 9 score cp +12 wdl 5 990 5 pv e2e4", None),
        ("info score mate -3 depth 9", None),
        ("info depth 9 score cp 12 upperbound pv e2e4", None),
        ("info depth 9 score lowerbound cp 12 pv e2e4", None),
        ("info  depth 9  score  cp  12", None),
        ("info depth 9 score cp 0.12 pv e2e4", "whole"),
        ("info depth 9 score 12 pv e2e4", "whole"),
        ("info depth 9 score cp pv e2e4", "whole"),
        ("info depth 9 score mate +M3", "whole"),
        ("info depth 9 score", "whole"),
        ("info depth 9 pv e2e4", "never"),
        ("info string score cp 12", "never"),
        ("score cp 12", "never"),
    ],
)
def test_check_scores(line, said):
    board = chess.Board()
    good, silent = (board, ["info score cp 1", "bestmove e2e4"]), (board, ["bestmove e2e4"])
    this = (board, [line, line, "bestmove e2e4"])
    whole = [(LOOK, f"Its score is not a whole number, like `cp 12` or `mate 3` (2 of 4 moves). First: `{line}`.")]
    never = [(LOOK, "It never shows a score, like `score cp 12`. Programs for matches use it to end decided games early.")]
    games = [{"said": [silent, this]}, {"said": [this, silent]}]
    assert engine_ready.check_scores(games) == {None: [], "whole": whole, "never": never}[said]
    games = [{"said": [silent, this]}, {"said": [this, good]}]  # moves from a book have no score
    assert engine_ready.check_scores(games) == (whole if said == "whole" else [])


def test_no_scores_without_moves():
    assert engine_ready.check_scores([]) == engine_ready.check_scores([{"said": []}]) == []


def test_lines_are_kept_and_not_looked_at_during_a_game(scripted, monkeypatch):
    def too_early(*_):
        raise AssertionError("this takes time that another game's clock would lose")

    monkeypatch.setattr(engine_ready, "faults_in_lines", too_early)
    monkeypatch.setattr(engine_ready, "read_line", too_early)
    game, _, _ = scripted(("c", 10.0, 0, 0.1), ["f2f3", "e7e5", "g2g4", "d8h4"])
    assert [(board.ply(), seen[-1]) for board, seen in game["said"]] == [(1, "bestmove e7e5"), (2, "bestmove g2g4"), (3, "bestmove d8h4")]


# --- The request


def test_request():
    seen = ["id name Toy 1.2", "id author Ada L", "id name"]
    options = engine_ready.read_options([HASH, "option name Threads type spin default 1", "option name OwnBook type check"])
    text = engine_ready.request(seen, options, [(FIX, "x"), (LOOK, "y"), (LOOK, "z")], games([None, "late"]))
    for part in ("New engine: Toy 1.2 (request", "Ada L, [your country]", "Hash can be set, threads: one or more"):
        assert part in text
    assert f"Checked with engine-ready {engine_ready.__version__}: 2 of 4" in text
    assert "own book: option OwnBook" in text and "2 of 4 short games" in text and text.endswith("1 open point.\n")


def test_request_of_an_engine_that_says_little():
    text = engine_ready.request(["uciok"], {}, [], [])
    assert "[name and version]" in text and "[your name]" in text and "0 open points" in text
    assert "Hash cannot be set, threads: one, own book: none" in text and "set)" not in text


@pytest.mark.parametrize(
    "command, looked_at",
    [
        (["toy-1.2.exe", "net.bin"], "toy-1.2.exe"),
        (["java", "-jar", "toy-1.2.jar"], "toy-1.2.jar"),
        (["no-such-engine"], None),
    ],
)
def test_which_file_is_the_engine(command, looked_at, tmp_path, monkeypatch):
    for name in ("toy-1.2.exe", "toy-1.2.jar", "net.bin"):
        (tmp_path / name).touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(engine_ready.shutil, "which", lambda name: None)
    full, file = engine_ready.find_engine(command)
    assert (file.name if file else None) == looked_at
    assert file is None or (file.is_absolute() and str(file) in full)
