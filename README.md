# Humanfish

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

By default, a move counts as good when its score is no more than 50 centipawns below
the best move in that position. Use `--margin-cp` to change this threshold. The tool
prints the normal Stockfish evaluation and the difficulty estimate separately.

The analyzer performs a MultiPV search over all legal moves at every measured position.
That can take a long time at high depth or with many candidate lines. Start with the
lower-depth command above.

Stockfish source and its license notices are preserved in `Stockfish-master`. See
`Stockfish-master/Copying.txt` for its GPL-3.0 license.
