#!/usr/bin/env python3
"""Estimate chess-line difficulty by counting near-best moves at each ply.

This is an analysis companion for Stockfish. It keeps Stockfish's normal
position score separate from the human-difficulty estimate.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import shutil
from pathlib import Path

try:
    import chess
    import chess.engine
except ImportError as exc:
    raise SystemExit(
        "Missing dependency. Install it with: python -m pip install python-chess"
    ) from exc


def near_best_counts(engine: chess.engine.SimpleEngine, board: chess.Board, depth: int,
                     margin_cp: int, cache: dict[str, tuple[int, int, int]]) -> tuple[int, int, int]:
    """Return (good moves, legal moves, best score cp) from the side to move."""
    key = f"{board.fen()}|{depth}|{margin_cp}"
    if key in cache:
        return cache[key]

    legal_count = board.legal_moves.count()
    if legal_count == 0:
        result = (0, 0, 0)
    else:
        infos = engine.analyse(board, chess.engine.Limit(depth=depth), multipv=legal_count)
        scored = [info["score"].pov(board.turn).score(mate_score=100_000) for info in infos]
        expected = [info["score"].pov(board.turn).wdl(model="sf", ply=board.ply()).expectation()
                    for info in infos]
        best = max(scored)
        best_expected = max(expected)
        good = sum(value >= best_expected - margin_cp / 1000 for value in expected)
        result = (good, legal_count, best)

    cache[key] = result
    return result


def line_difficulty(counts: list[int]) -> float:
    """A transparent scarcity score: one good move=100, two=50, etc."""
    if not counts:
        return 0.0
    return 100.0 * statistics.mean(1.0 / count for count in counts if count > 0)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Count near-best moves at every position along Stockfish PV lines."
    )
    parser.add_argument("engine", type=Path, nargs="?", help="Path to Stockfish (auto-detected if omitted)")
    parser.add_argument("--fen", default=chess.STARTING_FEN, help="Starting position in FEN")
    parser.add_argument("--depth", type=int, default=8, help="Depth for each position's move count")
    parser.add_argument("--line-depth", type=int, default=12, help="Depth used to obtain candidate lines")
    parser.add_argument("--plies", type=int, default=8, help="Positions to score on each candidate line")
    parser.add_argument("--variants", type=int, default=3, help="Candidate lines from the start position")
    parser.add_argument("--margin-cp", type=int, default=50,
                        help="WDL expected-score margin in thousandths (default 50 = 5%%)")
    args = parser.parse_args()

    if args.depth < 1 or args.line_depth < 1 or args.plies < 1 or args.variants < 1:
        parser.error("depth, line-depth, plies, and variants must all be positive")
    if args.margin_cp < 0:
        parser.error("margin-cp cannot be negative")
    engine_path = args.engine
    if engine_path is None:
        local = Path(__file__).resolve().with_name("stockfish.exe")
        found = shutil.which("stockfish.exe") or shutil.which("stockfish")
        engine_path = local if local.is_file() else (Path(found) if found else None)
    if engine_path is None or not engine_path.is_file():
        parser.error("Stockfish not found; put stockfish.exe beside this script, add it to PATH, or pass its path")

    try:
        root = chess.Board(args.fen)
    except ValueError as exc:
        parser.error(f"invalid FEN: {exc}")

    cache: dict[str, tuple[int, int, int]] = {}
    try:
        with chess.engine.SimpleEngine.popen_uci(str(engine_path)) as engine:
            root_lines = engine.analyse(
                root, chess.engine.Limit(depth=args.line_depth), multipv=args.variants
            )

            print(f"Starting position: {root.fen()}")
            print(f"Good move rule: within {args.margin_cp / 10:.1f}% expected score; count depth: {args.depth}")
            for index, info in enumerate(root_lines, start=1):
                pv = info.get("pv", [])
                if not pv:
                    continue
                score = info["score"].pov(root.turn).score(mate_score=100_000)
                board = root.copy()
                counts: list[int] = []
                print(f"\nLine {index}: {board.variation_san(pv)}")
                print(f"  Initial evaluation: {score / 100:+.2f} pawns")

                for ply, move in enumerate(pv[:args.plies], start=1):
                    if move not in board.legal_moves:
                        break
                    good, legal, node_score = near_best_counts(
                        engine, board, args.depth, args.margin_cp, cache
                    )
                    counts.append(good)
                    print(
                        f"  Ply {ply:2}: {'white' if board.turn else 'black':5} {move.uci():5} "
                        f"good moves {good}/{legal}, best {node_score / 100:+.2f}"
                    )
                    board.push(move)

                critical = sum(count == 1 for count in counts)
                print(f"  Difficulty estimate: {line_difficulty(counts):.1f}/100")
                print(f"  Positions with exactly one good move: {critical}/{len(counts)}")
    except (chess.engine.EngineError, OSError) as exc:
        print(f"Engine analysis failed: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
