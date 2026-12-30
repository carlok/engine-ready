"""Each fault is put into a small engine on purpose, and the check has to find it.

    python -m pytest test_engine_ready.py
"""

import struct
import subprocess
import sys
from pathlib import Path

import chess
import pytest

import engine_ready

HERE = Path(__file__).parent
ENGINE = '''
import random, subprocess, sys, time
import chess
FAULT = "%s"
board, moves = chess.Board(), 0
name = "Toy" if FAULT == "no version" else "Toy 1.2"
while True:
    line = sys.stdin.readline()
    if not line:
        break
    words = line.split()
    if words[0] == "uci":
        print("id name", name, "\\nid author Tester")
        print("option name Hash type spin default 16 min 1 max", 64 if FAULT == "small hash" else 1024)
        if FAULT == "book":
            print("option name OwnBook type check default true")
        print("uciok")
        if FAULT == "child":
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], stdout=subprocess.DEVNULL)
    elif words[0] == "isready":
        print("readyok")
    elif words[0] == "position":
        board = chess.Board()
        for move in words[3:]:
            board.push_uci(move)
    elif words[0] == "go":
        moves += 1
        clock = int(words[words.index("wtime" if board.turn else "btime") + 1]) / 1000
        if clock > 50:
            time.sleep(0.5)
        elif FAULT == "crash" and moves > 5:
            sys.exit(1)
        elif FAULT == "late" and moves > 5:
            time.sleep(clock + 0.2)
        elif FAULT == "hang" and moves > 5:
            continue
        elif FAULT == "short table" and board.fullmove_number > 128:
            sys.exit(1)
        answer = {"illegal": "a1a1", "no move": "0000"}.get(FAULT) if 5 < moves else None
        print("bestmove", answer or random.choice(list(board.legal_moves)))
    elif words[0] == "quit" and FAULT != "no quit":
        break
    sys.stdout.flush()
'''
FAULTS = {
    "none": None,
    "no version": "No version number in its name",
    "small hash": "Hash cannot be set to 256 MB",
    "book": "`OwnBook` is on by default",
    "crash": "it stopped running",
    "late": "lost on time",
    "hang": "no 'bestmove' within",
    "illegal": "illegal move a1a1",
    "no move": "illegal move 0000",
    "short table": "After 150 moves in one game",
    "no quit": "does not stop within 5 seconds",
    "child": "keep running after `quit`",
}


@pytest.mark.parametrize("fault", FAULTS)
def test_finds_the_fault_and_nothing_else(fault, tmp_path):
    toy = tmp_path / "toy-1.2.py"
    toy.write_text(ENGINE % fault)
    command = [sys.executable, HERE / "engine_ready.py", "--games", "1", "--request", tmp_path / "request.txt"]
    done = subprocess.run([*command, sys.executable, toy], capture_output=True, text=True, timeout=120)
    found = [line for line in done.stdout.splitlines() if line.startswith((engine_ready.FIX, engine_ready.LOOK))]
    found = [line for line in found if "of its time unused" not in line]  # it moves at once
    if FAULTS[fault] is None:
        assert not found and done.returncode == 0
        assert "Toy 1.2" in (tmp_path / "request.txt").read_text()
    else:
        assert found and all(FAULTS[fault] in line for line in found), done.stdout + done.stderr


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
    ],
)
def test_version(name, version):
    assert engine_ready.version_in(name) == version


def windows_program(*dlls):
    """The smallest file with an import table."""
    start, table = 0x200, 20 * (len(dlls) + 1)
    names, places = b"", []
    for dll in dlls:
        places.append(0x1000 + table + len(names))
        names += dll.encode() + b"\0"
    data = bytearray(start)
    data[:2], data[0x3C:0x40] = b"MZ", struct.pack("<I", 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", data, 0x86, 1)
    struct.pack_into("<H", data, 0x94, 240)
    struct.pack_into("<H", data, 0x98, 0x20B)
    struct.pack_into("<I", data, 0x98 + 120, 0x1000)
    struct.pack_into("<IIII", data, 0x98 + 240 + 8, 0x1000, 0x1000, 0x1000, start)
    entries = b"".join(struct.pack("<IIIII", 0, 0, 0, place, 0) for place in places) + bytes(20)
    return bytes(data) + entries + names


def test_missing_dlls(tmp_path):
    exe = tmp_path / "toy.exe"
    exe.write_bytes(windows_program("KERNEL32.dll", "api-ms-win-crt-heap-l1-1-0.dll"))
    assert engine_ready.check_windows(exe)[0][0] == engine_ready.GOOD
    exe.write_bytes(windows_program("KERNEL32.dll", "libstdc++-6.dll", "VCRUNTIME140.dll"))
    kind, text = engine_ready.check_windows(exe)[0]
    assert kind == engine_ready.FIX and "libstdc++-6.dll, VCRUNTIME140.dll" in text
    (tmp_path / "libstdc++-6.dll").touch()
    assert "libstdc++" not in engine_ready.check_windows(exe)[0][1]


def test_long_game_could_really_be_played():
    board = chess.Board()
    for move in engine_ready.long_game():
        assert not board.is_game_over(claim_draw=True)
        board.push_uci(move)
    assert board.fullmove_number > engine_ready.LONG_GAME and not board.is_game_over(claim_draw=True)
