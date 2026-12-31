#!/usr/bin/env python3
"""Is your chess engine ready for the testers?

    python engine_ready.py my-engine.exe
    python engine_ready.py java -jar my-engine.jar

Installed as a package, it is called engine-ready.

Looks for the things that make the testers of rating lists write back: no version number,
missing DLLs, games lost on time, an opening book that is on. Takes about two minutes with
eight processor cores, longer with fewer. Then it writes a request with the details they ask
for. Needs Python 3.9 or newer and `pip install chess`.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import takewhile
from pathlib import Path

import chess

__version__ = "1.1.0"

FIX, LOOK, GOOD = "FIX ", "LOOK", "ok  "
ORDER = [FIX, LOOK, GOOD]
MARKS = {FIX: ("\u274c", 31), LOOK: ("\u26a0\ufe0f ", 33), GOOD: ("\u2705", 32)}  # an emoji; red, yellow, green
GRACE = 0.02  # seconds: the measuring itself is not exact
OPENINGS = [
    "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5a4 g8f6",
    "e2e4 c7c5 g1f3 d7d6 d2d4 c5d4 f3d4 g8f6 b1c3",
    "d2d4 d7d5 c2c4 e7e6 b1c3 g8f6 c1g5 f8e7",
    "d2d4 g8f6 c2c4 g7g6 b1c3 f8g7 e2e4 d7d6",
    "e2e4 e7e6 d2d4 d7d5 b1c3 g8f6",
    "c2c4 e7e5 b1c3 g8f6 g1f3 b8c6",
    "e2e4 c7c6 d2d4 d7d5 e4e5 c8f5",
    "d2d4 g8f6 c2c4 e7e6 g1f3 b7b6",
]
# What the lists play, shortened: (name, seconds, moves until the clock is refilled, increment)
CLOCKS = [("40 moves in 20 s, repeating", 20.0, 40, 0.0), ("10 s + 0.1 s per move", 10.0, 0, 0.1)]
MOST_MOVES = 90
START, OVERTIME, PATIENCE = 20, 10, 5  # seconds to wait: for uciok, after the clock is empty, after quit
LONG_GAME = 150  # moves; some engines have room for 128 only
# What it is, the FEN, moves after it: once for White, once for Black. An engine that overlooks a part of
# the FEN has no legal answer here, or prefers one that is not legal: castling would be mate.
POSITIONS = [
    ("castling is not allowed", "8/8/8/8/8/8/7Q/k3K2R w - - 0 1", ""),
    ("castling is not allowed", "K3k2r/7q/8/8/8/8/8/8 b - - 0 1", ""),
    ("castling is not allowed", "8/8/8/8/8/8/1Q6/R3K1k1 w - - 0 1", ""),
    ("castling is not allowed", "r3k1K1/1q6/8/8/8/8/8/8 b - - 0 1", ""),
    ("castling moves the rook too", "8/8/7p/8/8/1B6/8/1k2K2R w K - 0 1", "e1g1"),
    ("castling moves the rook too", "1K2k2r/8/1b6/8/8/7P/8/8 b k - 0 1", "e8g8"),
    ("castling moves the rook too", "8/8/3B4/3b4/8/1P6/8/R3K2k w Q - 0 1", "e1c1"),
    ("castling moves the rook too", "r3k2K/8/1p6/8/3B4/3b4/8/8 b q - 0 1", "e8c8"),
    ("only en passant is legal", "8/8/8/6pP/7K/8/7k/6q1 w - g6 0 1", ""),
    ("only en passant is legal", "6Q1/7K/8/7k/6Pp/8/8/8 b - g3 0 1", ""),
    ("only a promotion is legal", "K7/3n3P/1k6/8/8/8/8/8 w - - 0 1", ""),
    ("only a promotion is legal", "8/8/8/8/8/1K6/3N3p/k7 b - - 0 1", ""),
]
# DLLs that every Windows has. Compilers like to need others.
WINDOWS = set(
    """kernel32 kernelbase user32 gdi32 advapi32 shell32 ole32 oleaut32 msvcrt ucrtbase ntdll ws2_32
    bcrypt bcryptprimitives crypt32 userenv winmm version shlwapi psapi dbghelp iphlpapi rpcrt4 secur32
    synchronization combase imm32 comctl32 comdlg32 winspool.drv powrprof mscoree setupapi cfgmgr32""".split()
)


class Problem(Exception):
    """The engine did something that ends a game."""


class Engine:
    def __init__(self, command: list[str]) -> None:
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1, encoding="utf-8", errors="replace",
        )  # fmt: skip
        self.lines: queue.Queue[tuple[float, str | None]] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.put((time.perf_counter(), line.strip()))
        self.lines.put((time.perf_counter(), None))

    def send(self, line: str) -> None:
        try:
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()
        except OSError:
            raise Problem("it stopped running") from None

    def wait(self, word: str, seconds: float) -> tuple[float, list[str]]:
        """Everything up to the line that starts with `word`, and when that line came."""
        end, seen = time.perf_counter() + seconds, []
        while True:
            try:
                when, line = self.lines.get(timeout=max(0.0, end - time.perf_counter()))
            except queue.Empty:
                raise Problem(f"no '{word}' within {seconds:.0f} seconds") from None
            if line is None:
                raise Problem("it stopped running")
            seen.append(line)
            if line.split(" ")[0] == word:
                return when, seen

    def start(self, options: dict[str, str]) -> list[str]:
        self.send("uci")
        _, seen = self.wait("uciok", START)
        for name, value in options.items():
            self.send(f"setoption name {name} value {value}")
        self.send("isready")
        self.wait("readyok", 30)
        return seen

    def quit(self, seconds: float | None = None) -> bool:
        """Whether it ends by itself when told to."""
        try:
            self.send("quit")
            self.process.wait(PATIENCE if seconds is None else seconds)
            return True
        except (Problem, subprocess.TimeoutExpired):
            return self.process.poll() is not None
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()


def think(engine: Engine, position: str, go: str, seconds: float) -> tuple[float, list[str]]:
    """How long it takes for its move, and all it says until then."""
    engine.send(f"position {position}")
    engine.send("isready")
    engine.wait("readyok", 30)
    started = time.perf_counter()
    engine.send(go)
    when, seen = engine.wait("bestmove", seconds)
    return when - started, seen


def answer_in(seen: list[str]) -> str:
    """The move in the last line, or nothing."""
    return (seen[-1].split() + [""])[1]


def fault_in(answer: str, board: chess.Board) -> str | None:
    """What is wrong with this move, if anything."""
    legal = {move.uci() for move in board.legal_moves}
    if answer in legal:
        return None
    if answer.lower() in legal:
        return f"illegal move {answer} (it must be {answer.lower()}, in small letters)"
    return f"illegal move {answer or '(none)'}"


# --- What the engine says about itself


def version_in(text: str) -> str | None:
    """The version number in a name, not the 64 of x86-64 or the 2 of AVX2."""
    text = re.sub(r"(?i)(x86|x|amd|arm|aarch|win|linux|bit|avx|sse|bmi|popcnt|v(?=[1-4]\b(?!\.)))[-_]?\d+", " ", text)
    text = re.sub(r"(?i)\b(32|64)[-_ ]?bits?\b", " ", text)
    more = r"(?:[-_.]?(?:alpha|beta|rc|dev)[-_.]?\d*)?"
    for form in (  # the best first: with a dot, by itself, and at last the 12 of toy12, but not the 0 of Lc0
        rf"(\d+(?:\.\d+)+{more})",
        rf"(?<![a-z\d.])v?(\d+{more})(?![a-z\d])",
        r"[a-z](?!0(?!\d))(\d+)",
    ):
        if found := re.search(form, text, re.IGNORECASE):
            return found.group(1)
    return None


OPTION = re.compile(r"option\s+name\s+(.+?)\s+type\s+(\w+)\s*(.*)")
WORDS = {"spin": "default|min|max", "check": "default", "combo": "default|var"}


def read_options(seen: list[str]) -> dict[str, dict]:
    options = {}
    for name, kind, rest in (match.groups() for match in map(OPTION.fullmatch, seen) if match):
        option = options[name] = {"type": kind}
        if kind == "string":  # it may hold any word
            if rest.split(" ")[0] == "default":
                option["default"] = rest[8:].strip()
        elif kind in WORDS:
            _, *parts = re.split(rf"(?:^|\s)({WORDS[kind]})(?=\s|$)", rest)
            for word, value in zip(parts[::2], map(str.strip, parts[1::2])):
                if word == "var":
                    option.setdefault("var", []).append(value)
                elif kind == "combo":
                    option[word] = value
                else:  # as other programs do: in "max 1024 MB" it is 1024
                    option[word] = value.split(" ")[0]
    return options


def check_identity(seen: list[str], file: Path | None) -> list[tuple[str, str]]:
    name = next((line[8:].strip() for line in seen if line.startswith("id name ")), "")
    author = (LOOK, "It does not say its author (`id author ...`). UCI asks for it, and the request needs it.")
    author = [] if about(seen).get("author") else [author]
    notes = []
    if not name:
        return [(FIX, "It does not say its name (`id name ...`)."), *author]
    version = version_in(name)
    if version:
        notes.append((GOOD, f"It says its name and version: {name}"))
    else:
        notes.append((FIX, f"No version number in its name: `id name {name}`. Testers cannot tell versions apart."))
    notes += author
    if file:
        ending = re.fullmatch(r"\.[A-Za-z]{2,4}", file.suffix)  # in toy-1.2-linux, ".2-linux" is none
        in_file = file.stem if ending else file.name
        for word in name.split():  # the 4 of Rubi4 is no version if there is another one
            if version and version not in word and re.fullmatch(r"[A-Za-z]*\d+[A-Za-z]+|[A-Za-z]+\d+", word):
                in_file = re.sub(re.escape(word), "", in_file, flags=re.IGNORECASE)
        in_file = version_in(in_file)
        if not in_file:
            notes.append((LOOK, f"No version number in the file name {file.name}. Testers keep many versions."))
        elif version and re.sub(r"\W", "", in_file) != re.sub(r"\W", "", version):
            notes.append((FIX, f"The file name says {in_file}, the engine says {version}."))
        else:
            notes.append((GOOD, f"The file name has the version: {file.name}"))
    return notes


def number(text: str | None, otherwise: int) -> int:
    return int(text) if text and re.fullmatch(r"[-+]?\d+", text) else otherwise


def fault_in_option(option: dict) -> str | None:
    """Why another program could refuse this option."""
    if option["type"] == "check" and option.get("default") not in ("true", "false"):
        return "has neither true nor false as default"
    if option["type"] == "spin":
        given = {word: option.get(word, "") for word in ("default", "min", "max")}
        missing = [word for word, value in given.items() if not re.fullmatch(r"[-+]?\d+(\.\d+)?", value)]
        if missing:
            return f"has no number for {' and '.join(missing)}"
        value, low, high = map(float, given.values())
        if low > high:
            return f"has {given['min']} as min and {given['max']} as max"
        if not low <= value <= high:
            return f"has {given['default']} as default, but allows {given['min']} to {given['max']}"
    return None


def check_declarations(seen: list[str]) -> list[tuple[str, str]]:
    """Whether other programs understand the options. fastchess plays no game at all if one is wrong."""
    notes, options = [], read_options(seen)
    faults = [f"`{name}` {fault}" for name, option in options.items() if (fault := fault_in_option(option))]
    if faults:
        more = f", and {len(faults) - 3} more" if len(faults) > 3 else ""
        start = "1 option" if len(faults) == 1 else f"{len(faults)} options"
        notes.append((FIX, f"{start} that a program for matches may refuse: {', '.join(faults[:3])}{more}."))
    for name, option in options.items():
        choices = [choice.lower() for choice in option.get("var", [])]
        if option["type"] == "combo" and option.get("default", "").lower() not in ["", *choices]:
            notes.append((LOOK, f"`{name}` has {option['default']} as default, which is not in its list."))
    unread = [line for line in seen if line.split(" ")[0] == "option" and not OPTION.fullmatch(line)]
    return notes + [(LOOK, f"Not a complete option: `{line}`.") for line in unread]


def check_options(options: dict[str, dict]) -> list[tuple[str, str]]:
    notes = []
    by_name = {name.lower(): option for name, option in options.items()}
    size = by_name.get("hash")
    if not size:
        notes.append((LOOK, "No `Hash` option. The lists give every engine the same amount, usually 256 MB."))
    elif size["type"] == "spin" and "max" not in size:
        notes.append((LOOK, "`Hash` does not say how large it may be. The usual setting is 256 MB."))
    else:
        low, high = number(size.get("min"), 1), number(size.get("max"), 0)
        if low <= 256 <= high:
            notes.append((GOOD, f"Hash can be set to 256 MB (default {size.get('default')})."))
        else:
            notes.append((FIX, f"Hash cannot be set to 256 MB, only from {low} to {high}."))
    if number(by_name.get("threads", {}).get("default"), 1) > 1:
        notes.append((LOOK, "It uses more than one thread by default. Most games are played with one."))
    on = [n for n, o in options.items() if o["type"] == "check" and o.get("default", "").lower() == "true"]
    for name in on:
        if re.search(r"book", name, re.IGNORECASE):
            notes.append((LOOK, f"`{name}` is on by default. The lists use their own openings: better off."))
        elif re.search(r"learn", name, re.IGNORECASE):
            notes.append((LOOK, f"`{name}` is on by default. CCRL does not test engines that learn while playing."))
        elif re.search(r"limit.?strength", name, re.IGNORECASE):
            notes.append((FIX, f"`{name}` is on by default, so testers would measure a weaker engine."))
    if len(options) > 25:
        notes.append((LOOK, f"{len(options)} options. Testers need Hash and Threads and have to find them."))
    return notes


# --- The Windows program


def needed_dlls(data: bytes) -> list[str]:
    """Names in the import table of a Windows program."""
    pe = struct.unpack_from("<I", data, 0x3C)[0] if data[:2] == b"MZ" and len(data) >= 0x40 else len(data)
    if data[pe : pe + 4] != b"PE\0\0":
        raise ValueError("not a Windows program")
    sections, optional = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
    head = pe + 24
    wide = struct.unpack_from("<H", data, head)[0] == 0x20B
    table = struct.unpack_from("<I", data, head + (112 if wide else 96) + 8)[0]

    def place(address: int) -> int:
        for i in range(sections):
            size, start, raw, offset = struct.unpack_from("<IIII", data, head + optional + 40 * i + 8)
            if start <= address < start + max(size, raw):
                return address - start + offset
        raise ValueError("damaged import table")

    names = []
    at = place(table) if table else None
    while at is not None:
        name = struct.unpack_from("<I", data, at + 12)[0]
        if not name:
            break
        start = place(name)
        names.append(data[start : data.index(b"\0", start)].decode("ascii", "replace"))
        at += 20
    return names


def check_windows(file: Path) -> list[tuple[str, str]]:
    try:
        names = needed_dlls(file.read_bytes())
    except (ValueError, struct.error, OSError) as error:
        return [(FIX, f"{file.name}: {error}.")]
    beside = {p.name.lower() for p in file.parent.glob("*") if p.suffix.lower() == ".dll"}
    other = [n for n in names if not n.lower().startswith(("api-ms-", "ext-ms-"))]
    other = [n for n in other if n.lower().removesuffix(".dll") not in WINDOWS and n.lower() not in beside]
    if other:
        return [(FIX, f"{file.name} needs {', '.join(other)}, which many computers do not have. Link statically.")]
    return [(GOOD, f"{file.name} needs no extra DLLs.")]


# --- Processes and games


def running() -> dict[int, tuple[int, int, str]]:
    """Every process on this computer: the one that started it, when, and its name."""
    if os.name == "nt":
        when = "$(if ($_.CreationDate) {$_.CreationDate.Ticks} else {0})"
        ask = f'Get-CimInstance Win32_Process | ForEach-Object {{ "$($_.ProcessId) $($_.ParentProcessId) {when} $($_.Name)" }}'
        command, form = ["powershell", "-NoProfile", "-Command", ask], r"\s*(\d+) (\d+) (\d+) (.+)"
    else:  # the time is not needed: there, a process whose parent has ended gets another one
        command, form = ["ps", "-axo", "pid=,ppid=,comm="], r"\s*(\d+)\s+(\d+)()\s+(.+)"
    listed = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False).stdout
    found = [match.groups() for match in map(re.compile(form).fullmatch, listed.splitlines()) if match]
    return {int(p): (int(parent), int(when or 0), Path(name.strip()).name) for p, parent, when, name in found}


def family(process: int) -> set[tuple[int, int]]:
    """This process and all it started, directly or not: number and start time.

    Windows soon gives the number of an ended process to a new one. A process that is older
    than its parent was started by an earlier owner of that number.
    """
    everyone = running()
    if process not in everyone:
        return set()
    found, size = {process}, 0
    while len(found) > size:
        size = len(found)
        found |= {p for p, (parent, when, _) in everyone.items() if parent in found and when >= everyone[parent][1]}
    return {(p, everyone[p][1]) for p in found}


def still_running(processes: set[tuple[int, int]]) -> list[str]:
    """The names of those that have not ended after a few seconds."""
    end = time.perf_counter() + PATIENCE
    while True:
        names = [name for process, (_, when, name) in running().items() if (process, when) in processes]
        if not names or time.perf_counter() > end:
            return sorted(names)
        time.sleep(0.2)


def check_life(command: list[str], options: dict[str, str]) -> list[tuple[str, str]]:
    """Real thinking times once, and whether everything is gone after `quit`."""
    notes = []
    engine = Engine(command)
    try:
        engine.start(options)
        engine.send("ucinewgame")
        took, _ = think(engine, "startpos moves e2e4", "go wtime 100000 btime 100000 winc 1000 binc 1000", 60)
        if took < 0.3:
            notes.append((LOOK, f"With 100 s + 1 s on the clock it moved after {took:.2f} s. Does it read the clock?"))
        else:
            notes.append((GOOD, f"With 100 s + 1 s on the clock it thinks for {took:.1f} s."))
        children = {(p, when) for p, when in family(engine.process.pid) if p != engine.process.pid}
    except Problem as problem:
        engine.quit()
        return [*notes, (FIX, f"It does not play: {problem}.")]
    if not engine.quit():
        notes.append((FIX, f"It does not stop within {PATIENCE} seconds after `quit`."))
    left = still_running(children)
    if left:
        notes.append((FIX, f"{len(left)} of its processes keep running after `quit`: {', '.join(left)}."))
    else:
        notes.append((GOOD, "Nothing keeps running after `quit`."))
    return notes


def long_game() -> list[str]:
    """Moves without a capture, a repeated position or any other end of the game."""
    board, played, choice = chess.Board(), [], random.Random(1)
    while len(played) < 2 * LONG_GAME:
        moves = [move for move in board.legal_moves if not board.is_capture(move) and not move.promotion]
        pawns = [move for move in moves if board.piece_type_at(move.from_square) == chess.PAWN]
        others = [move for move in moves if move not in pawns]
        good = []
        for move in sorted(pawns if board.halfmove_clock > 30 and pawns else others or pawns, key=str):
            board.push(move)
            if not board.is_check() and not board.is_repetition(2) and not board.is_game_over():
                good.append(move)
            board.pop()
        board.push(choice.choice(good))
        played.append(board.peek().uci())
    return played


def check_long_game(command: list[str], options: dict[str, str]) -> list[tuple[str, str]]:
    played = long_game()
    board = chess.Board()
    for move in played:
        board.push_uci(move)
    engine = Engine(command)
    try:
        engine.start(options)
        engine.send("ucinewgame")
        go = "go wtime 5000 btime 5000 winc 100 binc 100"
        _, seen = think(engine, "startpos moves " + " ".join(played), go, 5 + GRACE)
        if fault := fault_in(answer_in(seen), board):
            raise Problem(fault)
    except Problem as problem:
        return [(FIX, f"After {LONG_GAME} moves in one game: {problem}.")]
    finally:
        engine.quit()
    return [(GOOD, f"It still plays after {LONG_GAME} moves in one game.")]


def other_settings(options: dict[str, dict], settings: dict[str, str]) -> tuple[str | None, list[str], list[str]]:
    """What can be tried besides the settings: the option for threads, and those for a network, with and without a file."""
    threads, networks, without = None, [], []
    for name, option in options.items():
        if name in settings:
            continue
        if name.lower() == "threads" and number(option.get("max"), 1) > 1:
            threads = name
        elif option["type"] == "string" and re.search(r"(?i)eval.?file|net|nnue|weight", name):
            (networks if os.path.isfile(option.get("default", "")) else without).append(name)
    return threads, networks, without


def check_settings(command: list[str], options: dict[str, dict], settings: dict[str, str]) -> list[tuple[str, str]]:
    """Whether it still plays with two threads, and with its network in a folder with a space in the name."""
    threads, networks, without = other_settings(options, settings)
    tries = [("2 threads", {threads: "2"})] if threads else []
    files = [Path(options[name]["default"]) for name in networks]
    moved = f"network{'s' * (len(files) > 1)} {', '.join(file.name for file in files)} in another folder"
    notes, folders, copies = [], [], {}
    try:
        try:
            for name, file in zip(networks, files):
                folders.append(tempfile.mkdtemp(prefix="engine ready "))
                if not folders[-1].isascii():
                    raise OSError(f"many engines cannot read the letters in {folders[-1]}")
                for part in file.absolute().parent.glob("*"):  # some have a second file, like net.onnx.data
                    if part.name.startswith(file.name) and part.is_file():
                        shutil.copyfile(part, Path(folders[-1], part.name))
                copies[name] = str(Path(folders[-1], file.name))
            tries += [(f"its {moved}", copies)] if copies else []
        except OSError as error:
            notes.append((LOOK, f"Its {moved} was not tried: {error}."))
        board = chess.Board("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1")
        for what, extra in tries:
            engine = Engine(command)
            try:
                engine.start({**settings, **extra})
                engine.send("ucinewgame")
                go = "go wtime 5000 btime 5000 winc 100 binc 100"
                _, seen = think(engine, "startpos moves e2e4", go, 5 + GRACE)
                fault = fault_in(answer_in(seen), board)
            except Problem as problem:
                fault = str(problem)
            finally:
                engine.quit()
            notes.append((FIX, f"With {what}: {fault}.") if fault else (GOOD, f"It plays with {what}."))
    finally:
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)
    if without:
        text = f"No other network was tried for {', '.join(f'`{name}`' for name in without)}: the default is not a file"
        notes.append((LOOK, f'{text} next to the engine. To try one, add `--option "{without[0]}=FILE"`.'))
    return notes


def check_positions(command: list[str], options: dict[str, str]) -> list[tuple[str, str]]:
    engine, faults, tried = Engine(command), [], 0
    try:
        engine.start(options)
        for what, fen, moves in POSITIONS:
            board, given = chess.Board(fen), f"fen {fen}" + (f" moves {moves}" if moves else "")
            for move in moves.split():
                board.push_uci(move)
            tried += 1
            engine.send("ucinewgame")
            _, seen = think(engine, given, "go wtime 3000 btime 3000 winc 100 binc 100", 3 + GRACE)
            if fault := fault_in(answer_in(seen), board):
                faults.append((what, f"{fault} after `position {given}`."))
    except Problem as problem:
        if not tried:
            return [(FIX, f"It does not start: {problem}.")]
        rest = len(POSITIONS) - tried
        faults.append((what, f"{problem} after `position {given}`." + (f" The other {rest} were not tried." if rest else "")))
    finally:
        engine.quit()
    if not faults:
        return [(GOOD, f"It reads positions given as FEN: {tried} of {tried}.")]
    kinds = ", ".join(dict.fromkeys(what for what, _ in faults))
    return [(FIX, f"{len(faults)} of {len(POSITIONS)} positions given as FEN failed: {kinds}. First: {faults[0][1]}")]


def play(command: list[str], options: dict[str, str], clock: tuple, opening: str) -> dict:
    """One game of the engine against itself."""
    name, seconds, moves_each, increment = clock
    board, played = chess.Board(), opening.split()
    for move in played:
        board.push_uci(move)
    left, turns, unused = {True: seconds, False: seconds}, {True: 0, False: 0}, []
    used = {True: 0.0, False: 0.0}  # since the clock was last refilled
    game = {"clock": name, "problem": None, "moves": 0, "unused": unused, "said": []}
    sides = {}
    try:
        for side in (True, False):
            sides[side] = Engine(command)
            sides[side].start(options)
            sides[side].send("ucinewgame")
        while not board.is_game_over(claim_draw=True) and turns[board.turn] < MOST_MOVES:
            side, engine = board.turn, sides[board.turn]
            go = f"go wtime {max(1, int(1000 * left[True]))} btime {max(1, int(1000 * left[False]))}"
            if moves_each:
                go += f" movestogo {moves_each - turns[side] % moves_each}"
            else:
                go += f" winc {int(1000 * increment)} binc {int(1000 * increment)}"
            took, seen = think(engine, "startpos moves " + " ".join(played), go, left[side] + OVERTIME)
            answer = answer_in(seen)
            game["said"].append((board.copy(stack=False), seen))
            if took > left[side] + GRACE:
                raise Problem(f"lost on time, {1000 * (took - left[side]):.0f} ms too late at move {turns[side] + 1}")
            if fault := fault_in(answer, board):
                raise Problem(f"{fault} in {board.fen()}")
            board.push_uci(answer)
            played.append(answer)
            turns[side] += 1
            left[side] += increment - took
            used[side] += took
            if moves_each and turns[side] % moves_each == 0:
                unused.append(max(0.0, 1 - used[side] / seconds))
                left[side], used[side] = left[side] + seconds, 0.0
        if not moves_each and min(turns.values()) >= 30:
            unused += [max(0.0, left[side] / (seconds + increment * turns[side])) for side in (True, False)]
    except Problem as problem:
        game["problem"] = str(problem)
    finally:
        for engine in sides.values():
            engine.quit()
    game["moves"] = len(played)
    return game


def check_games(games: list[dict]) -> list[tuple[str, str]]:
    notes = []
    for clock in CLOCKS:
        some = [g for g in games if g["clock"] == clock[0]]
        if not some:
            continue
        bad = [g["problem"] for g in some if g["problem"]]
        if bad:
            notes.append((FIX, f"{clock[0]}: {len(bad)} of {len(some)} games failed. First: {bad[0]}."))
        else:
            notes.append((GOOD, f"{clock[0]}: {len(some)} game{'s' * (len(some) != 1)} without a problem."))
        unused = [u for g in some for u in g["unused"]]
        if unused and sum(unused) / len(unused) > 0.6:
            share = sum(unused) / len(unused)
            notes.append((LOOK, f"{clock[0]}: it leaves {share:.0%} of its time unused."))
    return notes


# --- The lines it shows. Only after the games: other games run meanwhile, and their clocks would lose time.


SCORE = re.compile(r"score( (lower|upper)bound)? (cp|mate) [-+]?\d+( |$)")


def words_in(line: str) -> list[str]:
    """The words of a line about its thinking, without the free text at its end."""
    words = line.split()
    words = words[: words.index("string")] if "string" in words else words
    return words if words[:1] == ["info"] else []


def read_line(line: str) -> tuple[list[str], int | None, bool, bool]:
    """The moves it expects, in how many moves it sees mate, whether the score is only a bound, whether it is the best line."""
    words = words_in(line)
    after = {word: words[words.index(word) + 1 :] for word in ("pv", "mate", "multipv") if word in words}
    moves = list(takewhile(re.compile("[a-h][1-8][a-h][1-8][a-zA-Z]?").fullmatch, after.get("pv", [])))
    mate = next((int(word) for word in after.get("mate", [])[:1] if re.fullmatch(r"-?\d+", word)), None)
    return moves, mate, "lowerbound" in words or "upperbound" in words, after.get("multipv", ["1"])[:1] == ["1"]


def faults_in_lines(board: chess.Board, seen: list[str]) -> dict[str, str]:
    """What is wrong with the lines before a move: the kind, and the first example."""
    faults, last = {}, None
    for line in seen:
        moves, mate, bound, best = read_line(line)
        if not moves:
            continue
        example = f"`{line if len(line) <= 200 else line[:200] + ' ...'}` in {board.fen()}"
        if best:
            last = (moves[0], bound, example)
        after, needed = board.copy(stack=False), 0 if not mate or bound else 2 * mate - 1 if mate > 0 else -2 * mate
        try:
            for i, move in enumerate(map(str.lower, moves), 1):
                if after.push_uci(move).uci() != move:
                    raise ValueError("not how this move is written")
                if i == needed and not after.is_checkmate():
                    faults.setdefault("mate", example)
                    break
        except ValueError:
            faults.setdefault("illegal", example)
    if last and not last[1] and last[0].lower() != answer_in(seen).lower():
        faults["other"] = last[2]
    return faults


def check_lines(games: list[dict]) -> list[tuple[str, str]]:
    said = [(board, seen) for game in games for board, seen in game["said"]]
    if not any(read_line(line)[0] for _, seen in said for line in seen):
        words = (line for _, seen in said for line in seen if re.match(r"info (?!.*\bstring\b).*\bpv \S", line))
        unread = next(words, None)
        return [(LOOK, f"Its expected lines are not moves like e2e4. First: `{unread}`.")] if unread else []
    found = [faults_in_lines(board, seen) for board, seen in said]
    notes = []
    for kind, text in (
        ("illegal", "Its expected line has an illegal move"),
        ("mate", "It announces a mate that is none"),
        ("other", "Its last line does not start with the move it plays"),
    ):
        examples = [faults[kind] for faults in found if kind in faults]
        if examples:
            notes.append((LOOK, f"{text} ({len(examples)} of {len(said)} moves). First: {examples[0]}."))
    return notes or [(GOOD, "The lines it expects are legal and start with its move.")]


def check_scores(games: list[dict]) -> list[tuple[str, str]]:
    """Whether another program can read its scores. Some moves have none: those from a book, for example."""
    said = [[line for line in seen if "score" in words_in(line)] for game in games for _, seen in game["said"]]
    wrong = [bad for lines in said if (bad := [line for line in lines if not SCORE.search(" ".join(words_in(line)))])]
    if wrong:
        text = f"Its score is not a whole number, like `cp 12` or `mate 3` ({len(wrong)} of {len(said)} moves)"
        return [(LOOK, f"{text}. First: `{wrong[0][0]}`.")]
    if said and not any(said):
        text = "It never shows a score, like `score cp 12`."
        return [(LOOK, f"{text} Programs for matches use it to end decided games early.")]
    return []


# --- What it says at the end


def about(seen: list[str]) -> dict[str, str]:
    """The name and the author, if the engine says them."""
    return {line.split()[1]: line.split(" ", 2)[2] for line in seen if line.startswith("id ") and line.count(" ") > 1}


def show(notes: list[tuple[str, str, str]], stream) -> None:
    """Colours and emoji on a screen, plain text everywhere else."""
    env = os.environ
    colour = not env.get("NO_COLOR") and (env.get("FORCE_COLOR") or (stream.isatty() and env.get("TERM") != "dumb"))
    emoji = colour and "utf" in (stream.encoding or "").lower() and (os.name != "nt" or "WT_SESSION" in env)
    if colour and os.name == "nt":
        os.system("")  # the old Windows console shows colours only after this
    kinds = [kind for _, kind, _ in notes]
    for _, kind, text in sorted(notes, key=lambda note: ORDER.index(note[1])):
        mark, number_of_colour = MARKS[kind]
        shown = f"\033[{number_of_colour}m{kind}\033[0m" if colour else kind
        print(f"{mark} {shown}" if emoji else shown, text, file=stream)
    print(f"\n{kinds.count(FIX)} to fix, {kinds.count(LOOK)} to look at, {kinds.count(GOOD)} fine.", file=stream)


def as_json(notes: list[tuple[str, str, str]], seen: list[str], games: list[dict], file: Path | None) -> str:
    """The same for other programs. The number of the format changes if they would have to change too."""
    levels, said = {FIX: "fix", LOOK: "look", GOOD: "ok"}, about(seen)
    listed = [
        {"check": check, "level": levels[kind], "text": text}
        for check, kind, text in sorted(notes, key=lambda note: ORDER.index(note[1]))
    ]
    result = {
        "format": 1,
        "tool": "engine-ready",
        "version": __version__,
        "engine": {"name": said.get("name"), "author": said.get("author"), "file": file.name if file else None},
        "ready": all(note["level"] != "fix" for note in listed),
        "counts": {level: sum(note["level"] == level for note in listed) for level in levels.values()},
        "notes": listed,
        "games": [{key: game[key] for key in ("clock", "problem", "moves")} for game in games],
    }
    return json.dumps(result, indent=2) + "\n"


def request(seen: list[str], options: dict[str, dict], notes: list, games: list[dict], chosen: tuple = ()) -> str:
    said = about(seen)
    names = {name.lower() for name in options}
    open_points = sum(kind == FIX for kind, _ in notes)
    played = sum(not g["problem"] for g in games)
    threads = "one or more" if "threads" in names else "one"
    book = [name for name in options if "book" in name.lower()]
    return f"""New engine: {said.get('name', '[name and version]')} (request for testing)

- Engine and version: {said.get('name', '[name and version]')}
- Estimated strength: [Elo, and how you estimated it]
- Author and nationality: {said.get('author', '[your name]')}, [your country]
- Open source: [yes/no, licence, link]
- Homepage: [link]
- Download: [link to a Windows .exe for AVX2, not AVX-512]
- Written by me or with AI: [how much, and with what]
- Evaluation: [hand-written, or a network: your own or borrowed? trained on which data?]
- Based on another engine: [no / which one; thanks to]
- If the source is closed: [may an author the testers trust look at it in private?]
- Settings: Hash {'can be set' if 'hash' in names else 'cannot be set'}, threads: {threads}, own book: {'option ' + ', '.join(book) if book else 'none'}

Checked with engine-ready {__version__}: {played} of {len(games)} short games against itself without a problem, \
{open_points} open point{'' if open_points == 1 else 's'}{f" (with {', '.join(chosen)} set)" if chosen else ''}.
"""


def find_engine(given: list[str]) -> tuple[list[str], Path | None]:
    """The command with full paths, and the file that is the engine."""
    found = shutil.which(given[0]) or given[0]
    command = [str(Path(a).absolute()) if Path(a).is_file() else a for a in [found, *given[1:]]]
    runner = re.match(r"(?i)(java|python|pypy|node|dotnet|mono|ruby)", Path(command[0]).name)
    return command, next((Path(a) for a in command[1 if runner else 0 :] if Path(a).is_file()), None)


def main(given: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs=argparse.REMAINDER, metavar="engine", help="the engine, with its arguments")
    parser.add_argument("--version", action="version", version=f"engine-ready {__version__}")
    parser.add_argument("--games", type=int, default=4, help="games for each of the two clocks (default 4)")
    parser.add_argument("--jobs", type=int, default=max(1, min(4, (os.cpu_count() or 2) // 2)), help="games at a time")
    parser.add_argument("--option", action="append", default=[], metavar="NAME=VALUE", help="set this in every check")
    parser.add_argument("--windows", type=Path, action="append", default=[], help="also look at this Windows .exe")
    parser.add_argument("--json", metavar="FILE", help="also write the result for other programs, - for the screen")
    parser.add_argument("--request", type=Path, default=Path("request.txt"), help="where to write the request")
    args = parser.parse_args(given)
    if not args.command:
        parser.error("which engine?")
    given_options = [option.partition("=") for option in args.option]
    for name, equals, value in given_options:
        if not name or not equals:
            parser.error(f"write NAME=VALUE, not {name}{equals}{value}")
    command, file = find_engine(args.command)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # not every screen can show every name
    out = sys.stderr if args.json == "-" else sys.stdout

    args.request, args.windows = args.request.absolute(), [exe.absolute() for exe in args.windows]
    here = os.getcwd()
    if file:
        os.chdir(file.parent)  # where a chess program would start it
    notes, seen, games = [], [], []

    def add(check: str, found: list[tuple[str, str]]) -> None:
        notes.extend((check, *note) for note in found)

    def finish() -> int:
        show(notes, out)
        if args.json == "-":
            print(as_json(notes, seen, games, file), end="")
        elif args.json:
            Path(here, args.json).write_text(as_json(notes, seen, games, file), encoding="utf-8")
        return int(any(kind == FIX for _, kind, _ in notes))

    for exe in [*args.windows, *([file] if file and file.suffix.lower() == ".exe" else [])]:
        add("dlls", check_windows(exe))
    engine = None
    try:
        engine = Engine(command)
        seen = engine.start({})
    except (OSError, Problem) as error:
        if engine:
            engine.quit()
        add("start", [(FIX, f"It does not start: {error}.")])
        return finish()
    engine.quit()
    options = read_options(seen)
    names, chosen = {name.lower(): name for name in options}, {}
    for given_name, _, value in given_options:
        name = names.get(given_name.lower()) or parser.error(f"the engine has no option {given_name}")
        if value and options[name]["type"] == "string" and os.path.exists(os.path.join(here, value)):
            value = os.path.abspath(os.path.join(here, value))
        chosen[name] = value
    size = names.get("hash")
    settings = {**({size: "64"} if size else {}), **chosen}

    add("identity", check_identity(seen, file))
    add("options", check_declarations(seen) + check_options(options))
    add("clock-and-quit", check_life(command, {**({size: "256"} if size else {}), **chosen}))
    add("long-game", check_long_game(command, settings))
    add("positions", check_positions(command, settings))
    add("settings", check_settings(command, options, settings))
    print(f"Playing {2 * args.games} short games, {args.jobs} at a time ...", file=sys.stderr)
    todo = [(clock, OPENINGS[(i + 4 * j) % len(OPENINGS)]) for j, clock in enumerate(CLOCKS) for i in range(args.games)]
    with ThreadPoolExecutor(args.jobs) as pool:
        games = list(pool.map(lambda t: play(command, settings, *t), todo))
    add("games", check_games(games))
    add("lines", check_lines(games) + check_scores(games))

    result = finish()
    found = [(kind, text) for _, kind, text in notes]
    args.request.write_text(request(seen, options, found, games, tuple(chosen)), encoding="utf-8")
    print(f"\nThe request is in {args.request}. Fill in the [brackets].", file=out)
    return result


if __name__ == "__main__":
    sys.exit(main())
