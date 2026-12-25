"""Parse a chess.com game (PGN + metadata) into a structured form.

We pull out the moves and the per-move clock annotations ([%clk h:mm:ss]) that
chess.com embeds, which power the time-management analysis. python-chess plays
through every move to read a PGN, which used to be nearly all the work of a
report. A PGN laid out exactly as chess.com writes them is read as plain text
instead (`_read_plain`), and python-chess reads anything else.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Dict, List, NamedTuple, Optional, Tuple

import chess
import chess.pgn

_CLK_RE = re.compile(r"\[%clk\s+(\d+):(\d{2}):(\d+(?:\.\d+)?)\]")


def _clk_to_seconds(comment: str) -> Optional[float]:
    m = _CLK_RE.search(comment or "")
    if not m:
        return None
    h, mm, ss = m.groups()
    return int(h) * 3600 + int(mm) * 60 + float(ss)


def _base_increment(time_control: str) -> tuple[int, int]:
    """Parse a TimeControl tag like '180', '180+2', or '1/86400' (daily)."""
    if not time_control:
        return (0, 0)
    if "/" in time_control:  # daily games: moves/seconds
        try:
            return (int(time_control.split("/")[1]), 0)
        except (ValueError, IndexError):
            return (0, 0)
    if "+" in time_control:
        try:
            base, inc = time_control.split("+", 1)
            return (int(base), int(inc))
        except ValueError:
            return (0, 0)
    try:
        return (int(time_control), 0)
    except ValueError:
        return (0, 0)


@dataclass
class MoveInfo:
    ply: int
    color: bool            # chess.WHITE / chess.BLACK
    san: str
    clock: Optional[float]  # seconds remaining after the move
    spent: Optional[float]  # seconds spent on this move


@dataclass
class ParsedGame:
    # identity / meta
    url: str = ""
    uuid: str = ""
    end_time: int = 0
    time_class: str = ""
    time_control: str = ""
    base: int = 0
    increment: int = 0
    rated: bool = True
    eco: str = ""
    opening_name: str = ""
    termination: str = ""

    # the user's perspective (filled by analysis layer)
    user_color: Optional[bool] = None
    user_result: str = ""          # 'win' | 'loss' | 'draw'
    user_rating: int = 0
    opp_rating: int = 0
    user_accuracy: Optional[float] = None
    opp_accuracy: Optional[float] = None

    # play
    moves: List[MoveInfo] = field(default_factory=list)
    total_plies: int = 0
    final_fen: str = ""
    lost_on_time: bool = False

    @property
    def user_moves(self) -> List[MoveInfo]:
        return [m for m in self.moves if m.color == self.user_color]

    @property
    def is_daily(self) -> bool:
        """A daily (correspondence) game: days per move, so its clock says
        nothing about time management or time pressure."""
        return self.time_class == "daily" or "/" in self.time_control

    @property
    def has_live_clock(self) -> bool:
        """A live game whose PGN recorded the clock after each move."""
        return bool(self.base) and not self.is_daily and any(
            m.clock is not None for m in self.moves)

    @property
    def reached_move15(self) -> bool:
        """Both sides played 15 moves (30 plies). For a shorter game, the
        engine's `move15_eval` is really the final position's evaluation."""
        return self.total_plies >= 30


_OPENING_FROM_URL = re.compile(r"openings/([^/?#]+)")


def _opening_name(game: dict) -> str:
    url = game.get("eco")  # chess.com puts the opening URL under 'eco' sometimes
    eco_url = ""
    # The PGN header ECOUrl is the reliable source.
    pgn = game.get("pgn", "")
    m = re.search(r'\[ECOUrl\s+"([^"]+)"\]', pgn)
    if m:
        eco_url = m.group(1)
    elif isinstance(url, str) and "openings/" in url:
        eco_url = url
    m2 = _OPENING_FROM_URL.search(eco_url)
    if not m2:
        return ""
    slug = m2.group(1)
    # Trim the move list so we keep just the readable opening family. chess.com
    # appends the line as "...-4.g3-Nf6...", "...8.Re1...", or a bare "...-4".
    # Opening-name words never start with a digit, so cut at the first such token.
    slug = slug.split("...")[0]
    words = []
    for tok in slug.split("-"):
        if tok[:1].isdigit():
            break
        words.append(tok)
    return " ".join(words).strip()


class _Record(NamedTuple):
    """What a report needs from the PGN itself."""
    eco: str
    termination: str
    moves: List[Tuple[str, Optional[float]]]    # (SAN, clock after the move)
    final_fen: str
    white_first: bool = True


_HEADER_RE = re.compile(r'\[([A-Za-z0-9]\w*) "([^"\\\r]*)"\]', re.ASCII)
# Headers of a game that doesn't start from the usual position, or isn't chess.
_SPECIAL_HEADERS = {"SetUp", "FEN", "Variant"}
# One move as chess.com writes it: `12... Nxf6+ {[%clk 0:02:58.5]} `.
_PLAIN_MOVE_RE = re.compile(
    r"(\d{1,4})(\.\.\.|\.) "
    r"([KQRBN][a-h]?[1-8]?x?[a-h][1-8][+#]?"
    r"|(?:[a-h]x)?[a-h](?:[2-7]|[18]=[QRBN])[+#]?"
    r"|O-O(?:-O)?[+#]?) "
    r"(?:\{\[%clk (\d{1,5}):(\d{2}):(\d{1,2}(?:\.\d{1,3})?)\]\} )?", re.ASCII)
_RESULTS = {"1-0", "0-1", "1/2-1/2"}
# The two move counters are missing from games finished before about January 2025.
_FEN_RE = re.compile(r"(?!\S*\d\d)((?:[pnbrqkPNBRQK1-8]+/){7}[pnbrqkPNBRQK1-8]+) ([wb]) "
                     r"(-|[KQkq]+) -(?: \d{1,4} (\d{1,4}))?", re.ASCII)


def _read_plain(game: dict) -> Optional[_Record]:
    """Read the PGN as text, or None if anything about it is unusual.

    The moves aren't replayed, so nothing here proves they are legal. As a check,
    the final position chess.com sends with the game must fit them: whose turn it
    is, the move number, one piece gone per capture, and the castling rights that
    are left. Stockfish's code replays every move itself, so an illegal one never
    reaches the engine.

    A final position with an en passant square is left to python-chess, which
    keeps the square only if the capture is legal."""
    pgn_text, fen = game["pgn"], game.get("fen")
    if not isinstance(pgn_text, str) or not isinstance(fen, str):
        return None
    if game.get("initial_setup") not in (None, "", chess.STARTING_FEN):
        return None
    head, blank, body = pgn_text.partition("\n\n")
    position = _FEN_RE.fullmatch(fen)
    if not blank or position is None:
        return None

    headers: Dict[str, str] = {}
    for line in head.split("\n"):
        header = _HEADER_RE.fullmatch(line)
        if header is None or header[1] in headers or header[1] in _SPECIAL_HEADERS:
            return None
        headers[header[1]] = header[2]

    moves: List[Tuple[str, Optional[float]]] = []
    at = captures = quiet = 0       # quiet: plies since a capture or pawn move
    kings_moved = set()             # 0 for White, 1 for Black
    while (m := _PLAIN_MOVE_RE.match(body, at)) is not None:
        number, dots, san, h, mm, ss = m.groups()
        ply = len(moves)
        if int(number) != ply // 2 + 1 or dots != ("..." if ply % 2 else "."):
            return None
        captures += "x" in san
        quiet = 0 if "x" in san or san[0] in "abcdefgh" else quiet + 1
        if san[0] in "KO":
            kings_moved.add(ply % 2)
        moves.append((san, None if h is None else int(h) * 3600 + int(mm) * 60 + float(ss)))
        at = m.end()
    if not moves or body[at:].rstrip("\n") not in _RESULTS:
        return None

    placement, turn, castling, move_number = position.groups()
    next_number = len(moves) // 2 + 1
    if (turn != "wb"[len(moves) % 2] or int(move_number or next_number) != next_number
            or sum(c.isalpha() for c in placement) != 32 - captures):
        return None
    ranks = placement.split("/")
    if any(sum(int(c) if c.isdigit() else 1 for c in rank) != 8 for rank in ranks):
        return None
    # A right lasts until its king moves, or its rook leaves the corner or is
    # taken there. Older games from chess.com can still list it after that.
    rights = "".join(right for right, side, corner, piece in (
        ("K", 0, "h1", ranks[7][-1]), ("Q", 0, "a1", ranks[7][0]),
        ("k", 1, "h8", ranks[0][-1]), ("q", 1, "a8", ranks[0][0]))
        if side not in kings_moved and corner not in body and piece == "Rr"[side])
    if castling != (rights or "-"):
        return None
    return _Record(headers.get("ECO", ""), headers.get("Termination", ""), moves,
                   f"{placement} {turn} {castling} - {quiet} {next_number}")


def _read_with_python_chess(pgn_text: str) -> Optional[_Record]:
    """Read any PGN, replaying its main line."""
    node = chess.pgn.read_game(io.StringIO(pgn_text))
    if node is None:
        return None
    board = node.board()
    moves = []
    for nd in node.mainline():
        moves.append((board.san(nd.move), _clk_to_seconds(nd.comment)))
        board.push(nd.move)
    return _Record(node.headers.get("ECO", ""), node.headers.get("Termination", ""),
                   moves, board.fen(), node.board().turn == chess.WHITE)


def parse_game(game: dict, username: str) -> Optional[ParsedGame]:
    """Convert a raw chess.com game dict into a ParsedGame from `username`'s view."""
    pgn_text = game.get("pgn")
    if not pgn_text:
        return None
    record = _read_plain(game) or _read_with_python_chess(pgn_text)
    if record is None:
        return None

    uname = username.lower()
    white = game.get("white", {})
    black = game.get("black", {})
    if white.get("username", "").lower() == uname:
        user_color, opp = chess.WHITE, black
        me = white
    elif black.get("username", "").lower() == uname:
        user_color, opp = chess.BLACK, white
        me = black
    else:
        return None  # game doesn't belong to this user

    base, inc = _base_increment(game.get("time_control", ""))
    pg = ParsedGame(
        url=game.get("url", ""),
        uuid=game.get("uuid", "") or game.get("url", ""),
        end_time=game.get("end_time", 0),
        time_class=game.get("time_class") or "",
        time_control=game.get("time_control") or "",
        base=base,
        increment=inc,
        rated=game.get("rated", True),
        opening_name=_opening_name(game),
        user_color=user_color,
        user_rating=me.get("rating", 0),
        opp_rating=opp.get("rating", 0),
    )

    acc = game.get("accuracies") or {}
    if acc:
        if user_color == chess.WHITE:
            pg.user_accuracy, pg.opp_accuracy = acc.get("white"), acc.get("black")
        else:
            pg.user_accuracy, pg.opp_accuracy = acc.get("black"), acc.get("white")

    pg.eco = record.eco
    pg.termination = record.termination

    # Result from the user's perspective.
    res = me.get("result", "")
    if res == "win":
        pg.user_result = "win"
    elif res in {"checkmated", "resigned", "timeout", "lose", "abandoned",
                 "kingofthehill", "threecheck", "bughousepartnerlose"}:
        pg.user_result = "loss"
    else:  # agreed, repetition, stalemate, insufficient, 50move, timevsinsufficient
        pg.user_result = "draw"
    pg.lost_on_time = (res == "timeout")

    # Track the clocks to work out the time spent per move.
    base_clock = float(base) if base else None
    prev_clock = {chess.WHITE: base_clock, chess.BLACK: base_clock}
    for i, (san, clock) in enumerate(record.moves):
        color = record.white_first == (i % 2 == 0)
        spent = None
        if clock is not None and prev_clock[color] is not None:
            # time spent = previous clock - current clock + increment gained
            spent = prev_clock[color] - clock + inc
            if spent < 0:
                spent = None
        if clock is not None:
            prev_clock[color] = clock
        pg.moves.append(MoveInfo(ply=i + 1, color=color, san=san, clock=clock, spent=spent))

    pg.total_plies = len(pg.moves)
    pg.final_fen = record.final_fen
    return pg
