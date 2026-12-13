# Humanfish
<img width="1385" height="946" alt="humanfish" src="https://github.com/user-attachments/assets/bc256ac8-57da-4d39-8a09-4f889da54112" />

Humanfish is an experimental chess-position difficulty analyzer built around Stockfish.
The first prototype reports how many moves stay close to the best engine score at each
position along several candidate lines.

## Run the prototype on Windows

1. Install Python and `python-chess`:

   ```powershell
   py -m pip install python-chess
   ```

2. Obtain a Stockfish executable (`stockfish.exe`). You can build one from the included
   `Stockfish-master` source or use a Stockfish binary for analysis.

3. From this folder, run a small first analysis:

   ```powershell
   py .\human_difficulty.py "C:\path\to\stockfish.exe" --depth 4 --line-depth 8 --plies 6 --variants 2
   ```

By default, a move counts as good when its expected score under Stockfish's WDL model
is within 50 thousandths (5 percentage points) of the best move. Use `--margin-cp`
to change this threshold. The tool prints the normal Stockfish evaluation and the
difficulty estimate separately.

The analyzer performs a MultiPV search over all legal moves at every measured position.
That can take a long time at high depth or with many candidate lines. Start with the
lower-depth command above.

Stockfish source and its license notices are preserved in `Stockfish-master`. See
`Stockfish-master/Copying.txt` for its GPL-3.0 license.

## Interactive chessboard

The local browser UI lets you play both colors, undo moves, start a new game, and
continuously see Stockfish's current evaluation and principal variations. Candidate
lines are clickable and play their first move on the board. Difficulty counts near-best
moves among a configurable number of Stockfish's leading candidate moves instead of
searching every legal move. The evaluation bar combines Stockfish's raw score with a
human-pressure adjustment; both scores are shown. At the default 50% impact, the adjustment
can move the score by up to 0.50 pawns when only one candidate is good. The left and right arrow
keys undo and redo moves. Settings for search depth, MultiPV variants, line length,
move-count depth, candidate count, human impact, and good-move threshold are in the
collapsible Analysis settings section.
Install the same Python dependency, then run:

```powershell
py .\humanfish_ui.py
```

Open the address printed in the terminal (by default `http://127.0.0.1:8765`).
Stockfish is auto-detected beside the scripts or on Windows PATH. You can still pass
an explicit executable path. Without a detected engine, the board works in play-only mode. The engine re-analyzes
after every move and when a setting changes. Difficulty also refreshes automatically;
its calculation may take longer because it checks legal moves at each sampled position.
Stop the local server with Ctrl+C.
