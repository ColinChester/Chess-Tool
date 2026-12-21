"""Checks that a position is one a person can play and an engine can search.

python-chess accepts any FEN it can parse, including boards with no king or
with the side not to move in check. Stockfish can crash on those, so every
place that hands a user-supplied position to the engine checks it here first.
"""
from __future__ import annotations

from typing import Optional

import chess

_REASONS = [
    (chess.STATUS_NO_WHITE_KING, "White needs a king."),
    (chess.STATUS_NO_BLACK_KING, "Black needs a king."),
    (chess.STATUS_TOO_MANY_KINGS, "Each side can only have one king."),
    (chess.STATUS_TOO_MANY_WHITE_PIECES, "White has more than 16 pieces."),
    (chess.STATUS_TOO_MANY_BLACK_PIECES, "Black has more than 16 pieces."),
    (chess.STATUS_TOO_MANY_WHITE_PAWNS, "White has more than 8 pawns."),
    (chess.STATUS_TOO_MANY_BLACK_PAWNS, "Black has more than 8 pawns."),
    (chess.STATUS_PAWNS_ON_BACKRANK, "Pawns can't stand on the first or eighth rank."),
    (chess.STATUS_OPPOSITE_CHECK,
     "The side not to move is in check — switch the side to move."),
    (chess.STATUS_TOO_MANY_CHECKERS, "This check isn't possible."),
    (chess.STATUS_IMPOSSIBLE_CHECK, "This check isn't possible."),
]


def position_error(board: chess.Board) -> Optional[str]:
    """Human-readable reason a set-up position can't be played, or None."""
    status = board.status()
    if status == chess.STATUS_VALID:
        return None
    for flag, msg in _REASONS:
        if status & flag:
            return msg
    return "That position isn't playable."
