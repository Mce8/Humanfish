#!/usr/bin/env python3
"""Local chessboard UI for Humanfish. Requires python-chess."""

from __future__ import annotations

import argparse
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import chess
import chess.engine
import chess.pgn


ROOT = Path(__file__).resolve().parent
BOARD = chess.Board()
BASE_FEN = chess.STARTING_FEN
REDO_STACK: list[chess.Move] = []
ENGINE: chess.engine.SimpleEngine | None = None
ENGINE_PATH: Path | None = None
LOCK = threading.RLock()
EVAL_CACHE: dict[tuple[str, tuple[tuple[str, int], ...]], dict] = {}
EVAL_CACHE_LIMIT = 512


def game_state() -> dict:
    squares = []
    for rank in range(7, -1, -1):
        for file in range(8):
            piece = BOARD.piece_at(chess.square(file, rank))
            squares.append(
                {"symbol": piece.unicode_symbol(), "type": chess.piece_name(piece.piece_type),
                 "color": "white" if piece.color else "black"}
                if piece else None
            )
    history_board = chess.Board()
    san_moves = []
    for move in BOARD.move_stack:
        san_moves.append(history_board.san(move))
        history_board.push(move)
    moves_text = " ".join(
        (f"{index // 2 + 1}. " if index % 2 == 0 else "") + san
        for index, san in enumerate(san_moves)
    )
    return {
        "squares": squares,
        "turn": "White" if BOARD.turn else "Black",
        "check": BOARD.is_check(),
        "over": BOARD.is_game_over(),
        "result": BOARD.result() if BOARD.is_game_over() else None,
        "moves": [moves_text],
        "moveList": [{"ply": i + 1, "san": san} for i, san in enumerate(san_moves)],
        "fen": BOARD.fen(),
    }


def get_engine() -> chess.engine.SimpleEngine:
    global ENGINE
    if ENGINE is None:
        if ENGINE_PATH is None:
            raise RuntimeError("Start the UI with the path to stockfish.exe to enable analysis.")
        ENGINE = chess.engine.SimpleEngine.popen_uci(str(ENGINE_PATH))
        ENGINE.configure({"Threads": 1, "Hash": 128})
    return ENGINE


def bounded_setting(payload: dict, name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(payload.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def scarcity_score(good_moves: int, candidates: int) -> float:
    if candidates <= 1:
        return 100.0 if good_moves <= 1 else 0.0
    return 100.0 * (candidates - good_moves) / (candidates - 1)


def only_move_difficulty(board: chess.Board, pv: list[chess.Move]) -> tuple[float, str]:
    """Estimate whether the unique strong move is obvious or tactically subtle."""
    if not pv:
        return 100.0, "Only strong move"
    move = pv[0]
    mover = board.piece_at(move.from_square)
    opponent = not board.turn

    if board.is_capture(move) and board.move_stack:
        last = board.peek()
        if board.is_capture(last) and last.to_square == move.to_square:
            return 25.0, "Obvious recapture / trade"

    was_attacked = board.is_attacked_by(opponent, move.from_square)
    after = board.copy()
    after.push(move)
    is_attacked_after = after.is_attacked_by(opponent, move.to_square)
    if was_attacked and not is_attacked_after and not board.is_capture(move):
        return 30.0, "Safe escape for an attacked piece"

    if len(pv) > 1:
        reply = pv[1]
        if (not board.is_capture(move) and after.is_capture(reply)
                and reply.to_square == move.to_square):
            return 100.0, "Subtle sacrifice accepted in the best line"
        if board.is_capture(move) and after.is_capture(reply) and reply.to_square == move.to_square:
            return 35.0, "Clear exchange / trade"

    if after.is_check():
        return 60.0, "Forcing check"
    if board.is_capture(move):
        return 55.0, "Forcing capture"
    if mover and mover.piece_type == chess.KING:
        return 65.0, "King safety move"
    return 85.0, "Quiet unique move"


def analyze_position(payload: dict) -> dict:
    engine = get_engine()
    root = BOARD.copy()
    if root.is_game_over():
        return {"message": "The game is over; there is no position to analyze."}

    depth = bounded_setting(payload, "depth", 14, 1, 30)
    variants = min(bounded_setting(payload, "variants", 3, 1, 8), root.legal_moves.count())
    candidates = min(bounded_setting(payload, "candidates", 5, 1, 12), root.legal_moves.count())
    plies = bounded_setting(payload, "plies", 4, 1, 20)
    count_depth = bounded_setting(payload, "countDepth", 3, 1, 15)
    margin_wdl = bounded_setting(payload, "margin", 50, 0, 500) / 1000
    root_lines = engine.analyse(root, chess.engine.Limit(depth=depth), multipv=variants)
    lines = []
    for info in root_lines:
        pv = info.get("pv", [])
        if not pv:
            continue
        line_board = root.copy()
        san_line = line_board.variation_san(pv)
        score = info["score"].pov(root.turn).score(mate_score=100_000)
        counts = []
        nodes = []
        for move in pv[:plies]:
            legal_count = line_board.legal_moves.count()
            if not legal_count:
                break
            node_infos = engine.analyse(
                line_board, chess.engine.Limit(depth=count_depth),
                multipv=min(candidates, legal_count)
            )
            probabilities = [item["score"].pov(line_board.turn).wdl(model="sf", ply=line_board.ply()).expectation()
                             for item in node_infos]
            best = max(probabilities)
            good = sum(value >= best - margin_wdl for value in probabilities)
            checked = min(candidates, legal_count)
            node_difficulty = scarcity_score(good, checked)
            reason = "Several good moves"
            if good == 1:
                node_difficulty, reason = only_move_difficulty(line_board,
                                                               node_infos[0].get("pv", []))
            counts.append(good)
            nodes.append({"side": "White" if line_board.turn else "Black",
                          "move": move.uci(), "good": good, "difficulty": node_difficulty,
                          "reason": reason, "checked": checked, "legal": legal_count})
            line_board.push(move)
        difficulty = (sum(node["difficulty"] for node in nodes) / len(nodes)) if nodes else 0
        lines.append({"moves": san_line, "firstMove": pv[0].uci(), "score": score / 100,
                      "difficulty": difficulty, "critical": sum(n == 1 for n in counts),
                      "positions": len(counts), "nodes": nodes})
    return {"lines": lines, "candidates": candidates,
            "note": f"Counts within {margin_wdl:.0%} expected-score probability among Stockfish's top {candidates} candidate moves; count depth {count_depth}."}


def evaluate_position(payload: dict) -> dict:
    root = BOARD.copy()
    if root.is_game_over():
        return {"message": f"Game over: {root.result()}", "result": root.result()}
    depth = bounded_setting(payload, "depth", 14, 1, 30)
    variants = min(bounded_setting(payload, "variants", 3, 1, 8), root.legal_moves.count())
    candidates = min(bounded_setting(payload, "candidates", 5, 1, 12), root.legal_moves.count())
    margin_cp = bounded_setting(payload, "margin", 50, 0, 500)
    human_weight = bounded_setting(payload, "humanWeight", 50, 0, 100)
    cache_key = (root.fen(), tuple(sorted((k, int(payload.get(k, default))) for k, default in
                                          (("depth", 14), ("variants", 3), ("candidates", 5), ("margin", 50), ("humanWeight", 50)))))
    if cache_key in EVAL_CACHE:
        return EVAL_CACHE[cache_key]
    infos = get_engine().analyse(root, chess.engine.Limit(depth=depth),
                                 multipv=min(max(variants, candidates), root.legal_moves.count()))
    root_scores = [info["score"].pov(root.turn).score(mate_score=100_000) for info in infos]
    root_wdl = [info["score"].pov(root.turn).wdl(model="sf", ply=root.ply()).expectation() for info in infos]
    best_candidate = max(root_wdl)
    good_candidates = sum(value >= best_candidate - margin_cp / 1000 for value in root_wdl[:candidates])
    checked_candidates = min(candidates, root.legal_moves.count())
    human_difficulty = scarcity_score(good_candidates, checked_candidates)
    human_reason = "Several good candidates" if good_candidates > 1 else ""
    if good_candidates == 1:
        human_difficulty, human_reason = only_move_difficulty(root, infos[0].get("pv", []))
    only_move_difficulty_score, only_move_reason = (human_difficulty, human_reason)
    if good_candidates != 1:
        only_move_difficulty_score, only_move_reason = only_move_difficulty(
            root, infos[0].get("pv", []) if infos else []
        )
    lines = []
    for info in infos[:variants]:
        score = info["score"].pov(chess.WHITE)
        cp = score.score(mate_score=100_000)
        pv = info.get("pv", [])
        san = root.variation_san(pv) if pv else ""
        lines.append({"score": cp, "label": f"M{score.mate()}" if score.is_mate()
                      else f"{cp / 100:+.2f}", "pv": san,
                      "firstMove": pv[0].uci() if pv else None})
    raw_score_cp = lines[0]["score"] if lines else 0
    mate_position = bool(lines and lines[0]["label"].startswith("M"))
    win_chance = root_wdl[0] if root_wdl else 0.5
    tension = max(0.0, 1.0 - abs(win_chance - 0.5) * 2)
    adjustment = 0 if mate_position else round(
        human_difficulty * human_weight / 100 * tension
    ) * (-1 if root.turn else 1)
    human_score_cp = raw_score_cp + adjustment
    result = {"depth": depth, "lines": lines, "rawScore": raw_score_cp,
            "humanScore": human_score_cp, "humanDifficulty": human_difficulty,
            "goodCandidates": good_candidates, "candidateCount": min(candidates, root.legal_moves.count()),
            "humanAdjustment": adjustment, "humanReason": human_reason,
            "winChance": win_chance, "tension": tension,
            "candidateWdl": root_wdl[:candidates],
            "onlyMoveDifficulty": only_move_difficulty_score,
            "onlyMoveReason": only_move_reason}
    if len(EVAL_CACHE) >= EVAL_CACHE_LIMIT:
        EVAL_CACHE.pop(next(iter(EVAL_CACHE)))
    EVAL_CACHE[cache_key] = result
    return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args) -> None:
        pass

    def send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/state":
            with LOCK:
                self.send_json(game_state())
            return
        if parsed.path == "/api/legal":
            from urllib.parse import parse_qs
            square_arg = parse_qs(parsed.query).get("from", [""])[0]
            try:
                origin = chess.parse_square(square_arg)
                with LOCK:
                    targets = [chess.square_name(move.to_square) for move in BOARD.legal_moves
                               if move.from_square == origin]
                self.send_json({"targets": targets})
            except ValueError:
                self.send_json({"error": "Invalid square."}, 400)
            return
        if parsed.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        page = (ROOT / "chessboard.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def do_POST(self) -> None:
        global BOARD, BASE_FEN
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            path = urlparse(self.path).path
            with LOCK:
                if path == "/api/move":
                    move = chess.Move.from_uci(payload["move"])
                    if move not in BOARD.legal_moves:
                        self.send_json({"error": "That move is not legal."}, 400)
                    else:
                        REDO_STACK.clear()
                        BOARD.push(move)
                        self.send_json(game_state())
                elif path == "/api/play-line":
                    move = chess.Move.from_uci(payload["move"])
                    if move not in BOARD.legal_moves:
                        self.send_json({"error": "That suggested move is no longer legal."}, 400)
                    else:
                        REDO_STACK.clear()
                        BOARD.push(move)
                        self.send_json(game_state())
                elif path == "/api/undo":
                    if BOARD.move_stack:
                        REDO_STACK.append(BOARD.pop())
                    self.send_json(game_state())
                elif path == "/api/redo":
                    if REDO_STACK:
                        move = REDO_STACK.pop()
                        if move in BOARD.legal_moves:
                            BOARD.push(move)
                    self.send_json(game_state())
                elif path == "/api/new":
                    BOARD.reset()
                    BASE_FEN = chess.STARTING_FEN
                    REDO_STACK.clear()
                    self.send_json(game_state())
                elif path == "/api/goto":
                    target = bounded_setting(payload, "ply", 0, 0, len(BOARD.move_stack))
                    moves = list(BOARD.move_stack)[:target]
                    BOARD = chess.Board(BASE_FEN)
                    for move in moves: BOARD.push(move)
                    REDO_STACK.clear()
                    self.send_json(game_state())
                elif path == "/api/load":
                    text = str(payload.get("text", "")).strip()
                    try:
                        if text.startswith("[") or "1." in text or "[Event" in text:
                            import io
                            game = chess.pgn.read_game(io.StringIO(text))
                            if game is None:
                                raise ValueError("No valid PGN game found.")
                            BOARD = game.board()
                            BASE_FEN = BOARD.fen()
                            for move in game.mainline_moves(): BOARD.push(move)
                        else:
                            BOARD = chess.Board(text)
                            BASE_FEN = BOARD.fen()
                        REDO_STACK.clear()
                        self.send_json(game_state())
                    except (ValueError, chess.InvalidFenError) as exc:
                        self.send_json({"error": f"Could not load FEN/PGN: {exc}"}, 400)
                elif path == "/api/analyze":
                    self.send_json(analyze_position(payload))
                elif path == "/api/eval":
                    self.send_json(evaluate_position(payload))
                else:
                    self.send_error(404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 500)


PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Humanfish Chess Lab</title><style>
:root{color-scheme:dark;--bg:#101714;--panel:#1a2420;--muted:#a8b7ae;--lime:#c8f169;--light:#e8dfcc;--dark:#758b78}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 18% 0%,#26392e,var(--bg) 60%);color:#f3f5ef;font:16px/1.45 system-ui,Segoe UI,sans-serif;min-height:100vh}
.shell{max-width:1120px;margin:auto;padding:28px 20px 44px}.top{display:flex;justify-content:space-between;align-items:end;gap:16px;margin-bottom:20px}.eyebrow{color:var(--lime);font-size:.75rem;letter-spacing:.18em;text-transform:uppercase}.top h1{font-size:clamp(1.7rem,4vw,2.7rem);margin:.2rem 0}.top p{color:var(--muted);margin:0}.layout{display:grid;grid-template-columns:minmax(320px,640px) minmax(270px,1fr);gap:22px;align-items:start}.card{background:#1a2420eF;border:1px solid #ffffff17;border-radius:20px;padding:18px;box-shadow:0 20px 70px #0005}.status{display:flex;justify-content:space-between;color:var(--muted);margin-bottom:12px}.board{display:grid;grid-template-columns:repeat(8,minmax(0,1fr));grid-template-rows:repeat(8,minmax(0,1fr));aspect-ratio:1;border:8px solid #31453a;border-radius:8px;overflow:hidden}.sq{border:0;position:relative;display:grid;place-items:center;padding:0;cursor:pointer;font-size:clamp(28px,6.6vw,66px);line-height:1}.sq.light{background:var(--light);color:#202722}.sq.dark{background:var(--dark);color:#f7f4e8}.sq.selected{box-shadow:inset 0 0 0 5px var(--lime)}.sq.target:after{content:"";position:absolute;width:24%;height:24%;background:#c8f169;border:2px solid #28372f80;border-radius:50%}.sq.capture:after{width:78%;height:78%;background:transparent;border:4px solid #c8f1a9aa}.piece{filter:drop-shadow(0 2px 1px #0005);z-index:1}.piece.white-piece{color:#fffdf4;-webkit-text-stroke:1px #293129;text-shadow:0 2px 3px #0007}.piece.black-piece{color:#202822;-webkit-text-stroke:.6px #f4eddd;text-shadow:0 2px 3px #0006}.coord{position:absolute;font:10px system-ui;opacity:.72;left:4px;bottom:2px}.controls{display:flex;gap:9px;margin-top:14px;flex-wrap:wrap}button.action{border:1px solid #ffffff22;background:#29372f;color:#f5f6ef;border-radius:10px;padding:10px 14px;font-weight:650;cursor:pointer}button.action.primary{background:var(--lime);color:#192019;border:0}button:hover{filter:brightness(1.12)}button:focus-visible,.sq:focus-visible{outline:3px solid #90c6ff;z-index:2}.panel h2{margin:0 0 10px}.panel p{color:var(--muted);margin:.5rem 0 1rem}.result{margin-top:14px;color:#e8eee8}.line{padding:12px 0;border-top:1px solid #ffffff19}.line strong{color:var(--lime)}.small{font-size:.86rem;color:var(--muted)}.moves{min-height:46px;max-height:140px;overflow:auto;line-height:1.8}.badge{display:inline-block;border:1px solid #ffffff24;border-radius:99px;padding:3px 8px;color:var(--lime);font-size:.8rem;margin-right:6px}.spinner{color:var(--lime)}
@media(max-width:800px){.layout{grid-template-columns:1fr}.shell{padding:16px 12px}.card{padding:12px}.top{align-items:start;flex-direction:column}.sq{font-size:clamp(30px,10vw,62px)}}
.evalbox{display:grid;grid-template-columns:30px 1fr;gap:12px;align-items:stretch;margin:12px 0 16px}.evalbox #evalLines{grid-column:1/-1}.evaltrack{height:190px;background:#1a211e;border:1px solid #ffffff35;border-radius:8px;overflow:hidden;position:relative}.evalwhite{position:absolute;bottom:0;left:0;right:0;height:50%;background:#f4efe2;transition:height .25s}.evaltext{display:flex;flex-direction:column;justify-content:space-between;color:var(--muted);font-size:.75rem;text-align:center}.evalreadout{font-size:1.55rem;font-weight:750;color:#f4efe2}.pvline{padding:7px 0;border-top:1px solid #ffffff19}.settings{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:12px 0}.settings label{font-size:.8rem;color:var(--muted);display:grid;gap:4px}.settings input{width:100%;padding:8px;background:#101714;color:#f5f6ef;border:1px solid #ffffff2a;border-radius:8px}.settings input:focus{outline:2px solid #90c6ff}
</style></head><body><main class="shell"><header class="top"><div><div class="eyebrow">Humanfish · Chess lab</div><h1>Play a position. Find its pressure points.</h1><p>Play both sides on the board, then ask Stockfish how many moves keep each line healthy.</p></div><div class="badge" id="turn">White to move</div></header>
<section class="layout"><div class="card"><div class="status"><span id="hint">Select a piece to begin</span><span id="check"></span></div><div id="board" class="board" role="grid" aria-label="Chessboard"></div><div class="controls"><button class="action" id="undo">Undo</button><button class="action" id="reset">New game</button></div></div><aside class="card panel"><h2>Stockfish evaluation</h2><div class="evalreadout" id="evalScore">Waiting for engine…</div><div class="small" id="evalDepth"></div><div class="evalbox"><div class="evaltext"><span>Black</span><span>White</span></div><div class="evaltrack" aria-label="Evaluation bar"><div class="evalwhite" id="evalWhite"></div></div><div id="evalLines"></div></div><h2>Analysis settings</h2><div class="settings"><label>Search depth<input id="depth" type="number" min="1" max="30" value="12"></label><label>Variants / lines<input id="variants" type="number" min="1" max="8" value="3"></label><label>Positions per line<input id="plies" type="number" min="1" max="20" value="6"></label><label>Move-count depth<input id="countDepth" type="number" min="1" max="15" value="4"></label><label>Good-move margin (cp)<input id="margin" type="number" min="0" max="500" value="50"></label></div><p class="small">Stockfish keeps evaluating the current position. Difficulty analysis checks each legal move and may take longer.</p><button class="action primary" id="analyze">Analyze difficulty</button><div class="moves" id="moves">No moves yet.</div><div id="result" class="result"><span class="small">Difficulty details will appear here.</span></div></aside></section></main>
<script>
const boardEl=document.querySelector('#board'),hintEl=document.querySelector('#hint'),resultEl=document.querySelector('#result');let state=null,selected=null,legal=[],evalRequest=0;
async function api(url,data={}){const r=await fetch(url,{method:url==='/api/state'?'GET':'POST',headers:{'Content-Type':'application/json'},body:url==='/api/state'?undefined:JSON.stringify(data)});const d=await r.json();if(!r.ok)throw Error(d.error||'Request failed');return d}
function settings(){return Object.fromEntries(['depth','variants','plies','countDepth','margin'].map(id=>[id,Number(document.querySelector('#'+id).value)]))}
async function refreshEval(){const request=++evalRequest;document.querySelector('#evalScore').textContent='Analyzing…';try{const d=await api('/api/eval',settings());if(request!==evalRequest)return;if(d.message){document.querySelector('#evalScore').textContent=d.message;document.querySelector('#evalDepth').textContent='';document.querySelector('#evalLines').innerHTML='';return}const first=d.lines[0];document.querySelector('#evalScore').textContent=first.label;document.querySelector('#evalDepth').textContent='Depth '+d.depth+' · score from White perspective';document.querySelector('#evalWhite').style.height=Math.max(0,Math.min(100,50+first.score/20))+'%';document.querySelector('#evalLines').innerHTML=d.lines.map((l,i)=>`<div class="pvline"><b>${i+1}.</b> ${l.label} <span class="small">${l.pv}</span></div>`).join('')}catch(e){if(request===evalRequest)document.querySelector('#evalScore').textContent=e.message}}
function render(s){state=s;selected=null;legal=[];boardEl.innerHTML='';for(let i=0;i<64;i++){const b=document.createElement('button');const rank=7-Math.floor(i/8),file=i%8,square=String.fromCharCode(97+file)+(rank+1),piece=s.squares[i];b.className='sq '+((Math.floor(i/8)+file)%2?'dark':'light');b.setAttribute('role','gridcell');b.setAttribute('aria-label',(piece?piece.color+' '+piece.symbol+' ':'empty ')+square);b.dataset.square=square;b.innerHTML=(piece?'<span class="piece '+piece.color+'-piece">'+piece.symbol+'</span>':'')+((file===0||rank===0)?'<span class="coord">'+(file===0?rank+1:'')+(rank===0?String.fromCharCode(97+file):'')+'</span>':'');b.onclick=()=>clickSquare(square,b);boardEl.appendChild(b)}
 document.querySelector('#turn').textContent=s.over?'Game over':s.turn+' to move';document.querySelector('#check').textContent=s.check?'Check!':'';document.querySelector('#hint').textContent=s.over?`Result: ${s.result}`:'Select a piece to move';document.querySelector('#moves').textContent=s.moves[0]||'No moves yet.';refreshEval();}
async function clickSquare(sq,el){if(selected&&legal.includes(sq)){let promo='';const rank=sq[1];const from=selected;const src=boardEl.querySelector(`[data-square="${from}"]`);if(src&&src.textContent.includes('♙')&&rank==='8'||src&&src.textContent.includes('♟')&&rank==='1')promo=prompt('Promote to (q, r, b, n)','q')||'q';try{render(await api('/api/move',{move:from+sq+promo}))}catch(e){hintEl.textContent=e.message}return}
 const legalMoves=state.turn==='White'?['♙','♖','♘','♗','♕','♔']:['♟','♜','♞','♝','♛','♚'];if(!el.textContent||!legalMoves.some(p=>el.textContent.includes(p))){selected=null;legal=[];render(state);return}selected=sq;
 try{const fen=state.fen;const r=await fetch('/api/legal?from='+sq);const d=await r.json();legal=d.targets||[]}catch{};[...boardEl.children].forEach(tile=>{if(tile.dataset.square===selected)tile.classList.add('selected');if(legal.includes(tile.dataset.square))tile.classList.add('target')});hintEl.textContent=`${sq} selected · choose a highlighted destination`;}
document.querySelector('#undo').onclick=async()=>render(await api('/api/undo'));document.querySelector('#reset').onclick=async()=>{render(await api('/api/new'));resultEl.innerHTML='<span class="small">New game started.</span>'};document.querySelector('#analyze').onclick=async()=>{resultEl.innerHTML='<span class="spinner">Analyzing difficulty… MultiPV checks every legal move at each selected position.</span>';try{const d=await api('/api/analyze',settings());if(d.message){resultEl.textContent=d.message;return}resultEl.innerHTML='<div class="small">'+d.note+'</div>'+d.lines.map((l,i)=>`<div class="line"><strong>Line ${i+1}</strong> · eval ${l.score>=0?'+':''}${l.score.toFixed(2)} · difficulty ${l.difficulty.toFixed(0)}/100<br>${l.moves}<br><span class="small">${l.critical}/${l.positions} positions have exactly one good move</span></div>`).join('')}catch(e){resultEl.textContent=e.message}};
['depth','variants'].forEach(id=>document.querySelector('#'+id).addEventListener('change',refreshEval));
api('/api/state').then(render);
</script></body></html>'''


def main() -> None:
    global ENGINE_PATH
    parser = argparse.ArgumentParser(description="Start the Humanfish local chessboard UI")
    parser.add_argument("engine", type=Path, nargs="?", help="Path to stockfish.exe (optional for play-only mode)")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    ENGINE_PATH = args.engine.resolve() if args.engine else None
    if ENGINE_PATH is None:
        local = ROOT / "stockfish.exe"
        found = shutil.which("stockfish.exe") or shutil.which("stockfish")
        ENGINE_PATH = local if local.is_file() else (Path(found).resolve() if found else None)
    if args.engine and not ENGINE_PATH.is_file():
        parser.error(f"Stockfish executable not found: {ENGINE_PATH}")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Humanfish is ready at http://127.0.0.1:{args.port} (press Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if ENGINE is not None:
            ENGINE.quit()


if __name__ == "__main__":
    main()
