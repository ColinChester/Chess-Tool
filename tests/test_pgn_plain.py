"""The quick reader for games laid out the way chess.com writes them must give
exactly what python-chess gives, and leave every other layout to python-chess."""
import random

import chess
import pytest

from chessstats import pgn
from chessstats.pgn import parse_game
from conftest import raw_game

HEADERS = ('[Event "Live Chess"]\n[Site "Chess.com"]\n[White "alice"]\n[Black "bob"]\n'
           '[Result "1-0"]\n[ECO "C20"]\n'
           '[ECOUrl "https://www.chess.com/openings/Kings-Pawn-Opening-2.Nf3"]\n'
           '[TimeControl "180+2"]\n[Termination "alice won by resignation"]\n')


def game_of(board, clocks=True, seed=0, **extra):
    """`board`'s moves as a chess.com game."""
    rng, replay, text = random.Random(seed), chess.Board(), []
    for i, move in enumerate(board.move_stack):
        # Hours as in a daily game, tenths or whole seconds, and a few moves without one.
        seconds = f"{rng.randint(0, 599) / 10:04.1f}" if rng.random() < .7 else f"{rng.randint(0, 59):02}"
        clock = f"{{[%clk {rng.choice((0, 0, 1, 71))}:{rng.randint(0, 59):02}:{seconds}]}} "
        if not clocks or rng.random() < .1:
            clock = ""
        text.append(f"{i // 2 + 1}{'...' if i % 2 else '.'} {replay.san(move)} {clock}")
        replay.push(move)
    result = rng.choice(("1-0", "0-1", "1/2-1/2"))
    return raw_game(f"{HEADERS}\n{''.join(text)}{result}\n",
                    fen=board.fen(), initial_setup=chess.STARTING_FEN, **extra)


def random_board(seed):
    """A random legal game, long enough to castle, promote, capture en passant
    and need every kind of disambiguation somewhere among the seeds."""
    rng, board = random.Random(seed), chess.Board()
    for _ in range(rng.randint(1, 260)):
        moves = list(board.legal_moves)
        if not moves:
            break
        special = [m for m in moves if m.promotion or board.is_castling(m) or board.is_en_passant(m)]
        board.push(rng.choice(special or moves))
    return board


def played(*sans):
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return board


def with_python_chess(game, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(pgn, "_read_plain", lambda game: None)
        return parse_game(game, "alice")


def test_same_as_python_chess(monkeypatch):
    seen, quick = set(), 0
    for seed in range(80):
        game = game_of(random_board(seed), clocks=seed % 5 > 0, seed=seed)
        quick += pgn._read_plain(game) is not None
        parsed = parse_game(game, "alice")
        assert parsed == with_python_chess(game, monkeypatch), seed
        for move in parsed.moves:
            seen |= {c for c in ("O-O", "O-O-O", "=", "+", "#") if move.san.rstrip("+#") == c or c in move.san}
            seen |= {"from square"} if len(move.san.strip("+#").replace("x", "")) == 4 and move.san[0] in "NRQB" else set()
    assert seen == {"O-O", "O-O-O", "=", "+", "#", "from square"}
    assert quick > 70       # the rest end with an en passant square


def test_older_games_without_move_counters(monkeypatch):
    for seed in range(40):
        game = game_of(random_board(seed), seed=seed)
        game["fen"] = game["fen"].rsplit(" ", 2)[0]
        assert (pgn._read_plain(game) is None) == (not game["fen"].endswith("-"))
        assert parse_game(game, "alice") == with_python_chess(game, monkeypatch), seed


def test_ordinary_game_skips_python_chess(monkeypatch):
    monkeypatch.setattr(chess.pgn, "read_game", lambda *a, **k: pytest.fail("used python-chess"))
    parsed = parse_game(game_of(played("e4", "e5", "Nf3", "Nc6")), "alice")
    assert [m.san for m in parsed.moves] == ["e4", "e5", "Nf3", "Nc6"]
    assert (parsed.eco, parsed.termination) == ("C20", "alice won by resignation")
    assert parsed.opening_name == "Kings Pawn Opening"


def test_unicode_long_games_and_no_initial_setup(monkeypatch):
    shuffle = played(*("Nf3", "Nf6", "Ng1", "Ng8") * 110)       # 220 full moves
    for setup in (None, "", chess.STARTING_FEN):
        game = {**game_of(shuffle), "initial_setup": setup}
        game["pgn"] = game["pgn"].replace("alice won", "Zoë ♞ won")
        assert pgn._read_plain(game) is not None
        assert parse_game(game, "alice") == with_python_chess(game, monkeypatch)


GAME = game_of(played("e4", "d5", "exd5", "Qxd5", "Nc3", "Qa5"))
ROOK_TAKEN = game_of(played("b3", "g6", "Bb2", "a6", "Bxh8", "a5"))


def edited(old, new, **extra):
    assert old in GAME["pgn"]
    return {**GAME, "pgn": GAME["pgn"].replace(old, new, 1), **extra}


@pytest.mark.parametrize("game", [
    pytest.param({k: v for k, v in GAME.items() if k != "fen"}, id="no final position"),
    pytest.param({**GAME, "fen": 5}, id="final position is not text"),
    pytest.param({**GAME, "fen": GAME["fen"].replace(" w ", " b ")}, id="wrong side to move"),
    pytest.param({**GAME, "fen": GAME["fen"][:-1] + "9"}, id="wrong move number"),
    pytest.param({**GAME, "fen": chess.STARTING_FEN.replace("0 1", "0 4")}, id="captures don't fit"),
    pytest.param({**GAME, "fen": GAME["fen"].replace(" KQkq ", "  ")}, id="no castling field"),
    pytest.param({**GAME, "fen": GAME["fen"].replace(" KQkq ", " KQ ")}, id="castling right missing"),
    pytest.param({**game_of(played("e4", "e5", "Ke2", "Ke7", "Ke1", "Ke8")),
                  "fen": game_of(played("e4", "e5", "Ke2", "Ke7", "Ke1", "Ke8"))["fen"].replace(" - - ", " KQkq - ")},
                 id="castling after the king moved and came back"),
    pytest.param({**GAME, "fen": GAME["fen"].replace("/8/", "/44/", 1)}, id="split empty rank"),
    pytest.param({**GAME, "fen": GAME["fen"].replace("/8/", "/7/", 1)}, id="short rank"),
    pytest.param(edited("[ECO \"C20", "[ECO \"C20\r"), id="line break in a header"),
    pytest.param({**GAME, "initial_setup": "8/8/8/8/8/8/8/K1k5 w - - 0 1"}, id="other start"),
    pytest.param(edited("[ECO ", '[SetUp "1"]\n[ECO '), id="SetUp header"),
    pytest.param(edited("[ECO ", '[Variant "Atomic"]\n[ECO '), id="variant header"),
    pytest.param(edited("[ECO ", '[ECO "A00"]\n[ECO '), id="repeated header"),
    pytest.param(edited('"alice"', r'"al\"ice"'), id="escaped quote"),
    pytest.param(edited("Nc3", "Nc3!"), id="annotation"),
    pytest.param(edited("Nc3", "Nc3 $1"), id="numeric annotation"),
    pytest.param(edited("3. Nc3", "(2... Nf6) 3. Nc3"), id="variation"),
    pytest.param(edited("[%clk", "[%eval 0.3] [%clk"), id="other comment"),
    pytest.param(edited("3. ", "4. "), id="wrong number in the moves"),
    pytest.param(edited("Qa5", "Ke9"), id="no such square"),
    pytest.param(edited("Qa5", "d1"), id="promotion without a piece"),
    pytest.param({**GAME, "pgn": GAME["pgn"].rsplit(" ", 1)[0] + " *\n"}, id="unfinished"),
    pytest.param({**GAME, "pgn": GAME["pgn"].replace("\n", "\r\n")}, id="Windows line ends"),
    pytest.param({**GAME, "pgn": GAME["pgn"] + "\n" + GAME["pgn"]}, id="two games"),
    pytest.param({**GAME, "pgn": GAME["pgn"].replace("1. e4", "1" * 5000 + ". e4")}, id="huge number"),
    pytest.param(game_of(played("Nf3", "e5", "Nc3", "e4", "d4")), id="en passant possible"),
    # What chess.com sent before 2025: White has taken the h8 rook, but k is still there.
    pytest.param({**ROOK_TAKEN, "fen": ROOK_TAKEN["fen"].replace(" KQq ", " KQkq ")}, id="castling without a rook"),
])
def test_anything_unusual_goes_to_python_chess(game, monkeypatch):
    assert pgn._read_plain(game) is None
    assert parse_game(game, "alice") == with_python_chess(game, monkeypatch)


def test_illegal_move_that_loses_no_piece_never_reaches_the_engine():
    """The quick reader can't see that a move is illegal. The engine's code
    replays the moves and stops there, as it does for any bad move."""
    game = edited("Nc3", "Nd4")
    assert [m.san for m in parse_game(game, "alice").moves][4] == "Nd4"
    with pytest.raises(ValueError):
        played("e4", "d5", "exd5", "Qxd5", "Nd4")
