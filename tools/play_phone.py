"""
Play one table on a phone over ADB with HIVE-coordinated vision bot.

Solo mode (no hub):
    python tools/play_phone.py --serial e2d0507 --tap

HIVE mode (connects to CentralHub, shares cards, gets collective decisions):
    python tools/play_phone.py --serial e2d0507 --tap --agent-id bot_1 --team-id hive_1 --table-id table_1

Without --tap it only prints what it would press.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
import traceback
from pathlib import Path

import cv2
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge.emulator.adb_backend import ADBBackend  # noqa: E402
from bridge.safety import SafetyConfig, SafetyFramework, SafetyMode  # noqa: E402
from bridge.vision.yolo_engine import VisionEngine, find_words  # noqa: E402


# ---------------------------------------------------------------------------
# args
# ---------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--serial", required=True)
    p.add_argument("--tap", action="store_true", help="really tap the phone")
    p.add_argument("--interval", type=float, default=0.2)
    p.add_argument("--save-dir", default="", help="save a screenshot of every decision")
    p.add_argument("--log", default="", help="write warnings and errors to this file")
    p.add_argument("--stop-loss", type=float, default=0.5,
                   help="stop when the stack falls below this share of the session start")
    p.add_argument("--take-profit", type=float, default=1.5,
                   help="stop when the stack reaches this multiple of the session start")
    # HIVE coordination
    p.add_argument("--agent-id", default="", help="Bot ID for CentralHub (empty = solo mode)")
    p.add_argument("--team-id", default="hive_team_1", help="Team identifier")
    p.add_argument("--table-id", default="table_1", help="Table / environment identifier")
    p.add_argument("--hub", default="ws://localhost:8765", help="CentralHub WebSocket URL")
    return p.parse_args(argv)


# ---------------------------------------------------------------------------
# globals
# ---------------------------------------------------------------------------
STOP_FILE = Path("runs/live_play/STOPPED")
session_start_stack = 0.0

# Bet panel presets (bottom row after tapping Bet), as fractions of the screen.
PRESET_X = {"third": 0.121, "half": 0.281, "three_quarter": 0.432, "pot": 0.585}
PRESET_Y = 0.936

# No turn for this long usually means a win/info popup covers the table.
IDLE_TAP_SEC = 60
JOIN_CHECK_SEC = 20
last_action_at = time.time()
last_join_check = 0.0
unread_retries = 0

hand_pot = {"hero": None, "board": 0, "pot": 0.0}
aggressor_streets: set = set()

REPORT_EVERY = 5
hands: list = []
current_hand: dict = {}
last_decision = ""


_HIVE_LOOP: asyncio.AbstractEventLoop | None = None
_hive_log_at = 0.0
_hive_retry_at = 0.0


def _ensure_loop() -> asyncio.AbstractEventLoop:
    """One loop for the whole process — Queue/Lock/recv must stay on it."""
    global _HIVE_LOOP
    if _HIVE_LOOP is not None and not _HIVE_LOOP.is_closed():
        return _HIVE_LOOP
    try:
        _HIVE_LOOP = asyncio.get_running_loop()
    except RuntimeError:
        _HIVE_LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_HIVE_LOOP)
    return _HIVE_LOOP


# ---------------------------------------------------------------------------
# HIVE state
# ---------------------------------------------------------------------------
class HiveClient:
    """Async WebSocket client that talks to CentralHub."""

    def __init__(self, hub_url: str, agent_id: str, team_id: str, table_id: str):
        self.hub_url = hub_url
        self.agent_id = agent_id
        self.team_id = team_id
        self.table_id = table_id
        self.ws = None
        self.connected = False
        self.last_decision: dict | None = None
        self._recv_queue: asyncio.Queue | None = None
        self._recv_task: asyncio.Task | None = None
        self._send_lock: asyncio.Lock | None = None

    async def connect(self) -> bool:
        try:
            import websockets
            if self._recv_task:
                self._recv_task.cancel()
                self._recv_task = None
            if self.ws:
                try:
                    await self.ws.close()
                except Exception:
                    pass
            self._recv_queue = asyncio.Queue()
            self._send_lock = asyncio.Lock()
            self.ws = await websockets.connect(self.hub_url, ping_interval=20, ping_timeout=30)
            reg = {
                "agent_id": self.agent_id,
                "message_type": "register",
                "environment_id": self.table_id,
                "state_data": {"team_id": self.team_id},
            }
            await self.ws.send(json.dumps(reg))
            raw = await asyncio.wait_for(self.ws.recv(), timeout=5.0)
            data = json.loads(raw)
            if data.get("status") == "success":
                self.connected = True
                print(f"[HIVE] registered as {self.agent_id} in env {self.table_id}", flush=True)
                self._recv_task = asyncio.create_task(self._recv_loop())
                return True
        except Exception as e:
            print(f"[HIVE] connect failed: {e}", flush=True)
            self.connected = False
        return False

    async def _recv_loop(self) -> None:
        """Background listener — puts messages into queue, no concurrent recv."""
        try:
            async for raw in self.ws:
                try:
                    msg = json.loads(raw)
                    if self._recv_queue is not None:
                        await self._recv_queue.put(msg)
                except json.JSONDecodeError:
                    pass
        except Exception:
            self.connected = False

    async def _process_queue(self):
        """Process one message from queue (non-blocking)."""
        try:
            while not self._recv_queue.empty():
                msg = await asyncio.wait_for(self._recv_queue.get(), timeout=0.01)
                t = msg.get("type") or msg.get("message_type")
                if t in ("DECISION", "decision"):
                    data = msg.get("data") or msg
                    if isinstance(data, str):
                        continue
                    decisions = data.get("decisions", {})
                    agent_action = decisions.get(self.agent_id)
                    if agent_action:
                        self.last_decision = agent_action
                        print(
                            f"[HIVE] decision for {self.agent_id}: "
                            f"{agent_action.get('action', '?')} "
                            f"(strategy={agent_action.get('strategy', '')})",
                            flush=True,
                        )
                elif t in ("STATE_SYNC", "state_sync", "COLLECTIVE_EQUITY", "collective_equity"):
                    eq = (msg.get("data") or {}).get("collective_equity")
                    if eq is not None:
                        print(f"[HIVE] collective equity: {eq:.1%}", flush=True)
        except asyncio.TimeoutError:
            pass

    async def share_cards(self, hole_cards: list[str], board: list[str],
                          pot: float, stack: float, hand_id: str) -> dict | None:
        """Send hole cards to hub and return the response."""
        if not self.connected or self.ws is None or self._recv_queue is None or self._send_lock is None:
            return None

        async with self._send_lock:
            try:
                msg = {
                    "agent_id": self.agent_id,
                    "message_type": "card_share",
                    "environment_id": self.table_id,
                    "state_data": {
                        "hole_cards": list(hole_cards),
                        "board": list(board),
                        "pot": pot,
                        "stack": stack,
                        "hand_id": hand_id,
                        "team_id": self.team_id,
                    },
                }
                await self.ws.send(json.dumps(msg))

                # clock is short — do not sit on the hub (was 10s)
                deadline = time.monotonic() + 0.5
                while time.monotonic() < deadline:
                    try:
                        resp = await asyncio.wait_for(
                            self._recv_queue.get(),
                            timeout=max(0.01, deadline - time.monotonic()),
                        )
                    except asyncio.TimeoutError:
                        break
                    t = resp.get("type") or resp.get("message_type")
                    if t in ("CARD_SHARE_RESULT", "DECISION"):
                        return resp
                return None
            except Exception as e:
                print(f"[HIVE] share_cards error: {e}", flush=True)
                self.connected = False
                return None

    async def close(self) -> None:
        self.connected = False
        if self._recv_task:
            self._recv_task.cancel()
        if self.ws:
            try:
                await self.ws.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# helpers (unchanged from original)
# ---------------------------------------------------------------------------
def _is_preaction(image, xy) -> bool:
    x, y = xy
    patch = image[max(0, y - 12): y + 12, max(0, x - 30): x + 30]
    if patch.size == 0:
        return False
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    return float(hsv[..., 1].mean()) < 60


def _fix_pot(state):
    hero = tuple(state.hero_cards)
    board = len(state.board_cards)
    same_hand = hero and hero == hand_pot["hero"] and board >= hand_pot["board"]
    prev = hand_pot["pot"]
    jump_limit = 4 * prev + 2 * state.call_amount + 2000
    if same_hand and (state.pot < prev or state.pot > jump_limit):
        state.pot = prev
    stack = state.hero_stack or hand_pot.get("stack", 0.0)
    if not same_hand and stack and state.pot > 3 * stack + 2 * state.call_amount:
        state.pot = 0.0
    if hero:
        hand_pot.update(hero=hero, board=board, pot=max(state.pot, hand_pot["pot"] if same_hand else 0.0))
    last = hand_pot.get("stack", 0.0)
    if last and state.hero_stack <= 0:
        state.hero_stack = last
    elif last and 0 < state.hero_stack < 0.2 * last and hand_pot.get("low_reads", 0) < 3:
        hand_pot["low_reads"] = hand_pot.get("low_reads", 0) + 1
        state.hero_stack = last
    elif state.hero_stack > 0:
        hand_pot.update(stack=state.hero_stack, low_reads=0)


def _track_hand(state, choice, save_dir):
    hero = tuple(state.hero_cards)
    if not hero:
        return
    if current_hand.get("hero") != hero:
        if current_hand and state.hero_stack > 0:
            hands.append(dict(current_hand, end=state.hero_stack))
            if len(hands) % REPORT_EVERY == 0:
                _report(save_dir)
        current_hand.clear()
        current_hand.update(hero=hero, board=(), actions=[], start=state.hero_stack)
    if len(state.board_cards) >= len(current_hand["board"]):
        current_hand["board"] = tuple(state.board_cards)
    street = {0: "pre", 3: "flop", 4: "turn", 5: "river"}.get(len(state.board_cards), "?")
    act = f"{street}:{choice.decision.action.value}"
    if not current_hand["actions"] or current_hand["actions"][-1] != act:
        current_hand["actions"].append(act)


def _join_field(val) -> str:
    if not val:
        return ""
    if isinstance(val, dict):
        val = val.values()
    parts = []
    for x in val:
        if isinstance(x, (list, tuple)):
            parts.append(str(x[0]) if x else "")
        else:
            parts.append(str(x))
    return " ".join(parts)


def _report(save_dir):
    last = hands[-REPORT_EVERY:]
    delta = [h["end"] - h["start"] for h in last]
    lines = [
        f"=== report {time.strftime('%H:%M:%S')}: {len(hands)} hands, "
        f"session {hands[-1]['end'] - session_start_stack:+.0f} "
        f"(stack {hands[-1]['end']:.0f} from {session_start_stack:.0f}), last {REPORT_EVERY}: {sum(delta):+.0f}"
    ]
    for h, d in zip(last, delta):
        hero_str = _join_field(h.get("hero", []))
        board_str = _join_field(h.get("board", []))
        actions_str = _join_field(h.get("actions", []))
        lines.append(
            f"   {hero_str:6s} board {board_str:15s} "
            f"{actions_str:40s} {d:+.0f}"
        )
    text = "\n".join(lines)
    print(text, flush=True)
    if save_dir:
        with open(save_dir / "report.log", "a", encoding="utf-8") as f:
            f.write(text + "\n")


def _publish(args, save_dir, image, state, choice, paused):
    global last_decision
    if not save_dir:
        return
    if choice is not None:
        last_decision = (
            f"{time.strftime('%H:%M:%S')} {choice.decision.action.value.upper()} "
            f"| {choice.decision.reasoning[:70]}"
        )
    h, w = image.shape[:2]
    small = cv2.resize(image, (280, int(h * 280 / w)))
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 50])
    if ok:
        tmp = save_dir / "latest.tmp.jpg"
        tmp.write_bytes(buf.tobytes())
        tmp.replace(save_dir / "latest.jpg")
    status = {
        "serial": args.serial,
        "agent_id": args.agent_id,
        "time": time.time(),
        "tap": args.tap,
        "paused": paused,
        "hero": state.hero_cards,
        "board": state.board_cards,
        "position": getattr(state, "hero_blind", "") or "",
        "pot": state.pot,
        "stack": state.hero_stack,
        "session_start": session_start_stack,
        "hands": len(hands),
        "our_turn": choice is not None,
        "last_decision": last_decision,
        "hive_mode": bool(args.agent_id),
    }
    tmp = save_dir / "status.tmp.json"
    tmp.write_text(json.dumps(status), encoding="utf-8")
    tmp.replace(save_dir / "status.json")


def _bet(phone, shape, choice):
    h, w = shape[:2]
    preset = (int(w * PRESET_X[choice.size]), int(h * PRESET_Y))
    phone.click(*choice.xy)
    time.sleep(0.35)
    phone.click(*preset)
    time.sleep(0.2)
    ok = phone.click(*choice.xy)
    print(f"   bet {choice.size}: open {choice.xy} preset {preset} confirm -> {ok}", flush=True)


def _preview(save_dir, image):
    """Write latest.jpg immediately so the UI does not wait for a decision."""
    if not save_dir or image is None:
        return
    h, w = image.shape[:2]
    small = cv2.resize(image, (280, int(h * 280 / w)))
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 50])
    if not ok:
        return
    tmp = save_dir / "latest.tmp.jpg"
    tmp.write_bytes(buf.tobytes())
    tmp.replace(save_dir / "latest.jpg")


def _read_frame(phone, engine, save_dir=None):
    image = phone.capture()
    if image is None:
        return None, None
    try:
        _preview(save_dir, image)
    except OSError:
        pass
    state = engine.get_game_state(image)
    if "fold" in state.buttons and _is_preaction(image, state.buttons["fold"]):
        state.buttons = {}
    _fix_pot(state)
    return image, state


# ---------------------------------------------------------------------------
# decision logic (HIVE only)
# ---------------------------------------------------------------------------
def _make_hive_decision(state, hive: HiveClient | None, hand_id: str) -> "Decision | None":
    """HIVE coordination ONLY — no solo fallback."""
    from sim_engine.vision_decision import decide as hive_decide

    global _hive_log_at, _hive_retry_at
    if hive is None:
        return None
    if not hive.connected:
        now = time.time()
        if now - _hive_retry_at > 3.0:
            _hive_retry_at = now
            try:
                _ensure_loop().run_until_complete(hive.connect())
            except Exception as exc:
                if now - _hive_log_at > 10:
                    _hive_log_at = now
                    print(f"[HIVE] reconnect failed: {exc}", flush=True)
        if not hive.connected:
            if now - _hive_log_at > 10:
                _hive_log_at = now
                print("[HIVE] not connected — waiting for hub", flush=True)
            return None

    buttons = getattr(state, "buttons", {}) or {}
    if "fold" not in buttons:
        return None

    hero_cards = getattr(state, "hero_cards", [])
    if not hero_cards:
        return None

    # Отправляем карты в хаб (макс 0.5 сек ожидания)
    start = time.time()
    resp = _ensure_loop().run_until_complete(
        hive.share_cards(
            hole_cards=list(hero_cards),
            board=list(state.board_cards),
            pot=state.pot,
            stack=state.hero_stack,
            hand_id=hand_id,
        )
    )
    elapsed = time.time() - start

    if resp is None:
        print(f"[HIVE] no response after {elapsed:.2f}s — FOLD (safety)", flush=True)
        # Если хаб не ответил — фолд (безопаснее чем играть индивидуально)
        buttons = getattr(state, "buttons", {})
        if "fold" in buttons:
            from sim_engine.vision_decision import Decision, ActionType
            return Decision(
                action=ActionType.FOLD,
                reasoning=f"HIVE timeout ({elapsed:.2f}s) — safety fold",
                confidence=0.5,
                button="fold",
                xy=buttons["fold"],
            )
        return None

    # Парсим ответ от хаба
    data = resp.get("data") or resp
    if isinstance(data, str):
        data = {}

    hive_equity = data.get("collective_equity")
    decisions = data.get("decisions", {})
    my_decision = decisions.get(hive.agent_id)

    if my_decision:
        return hive_decide(state, hive_equity=hive_equity, hive_decision=my_decision)

    # Если хаб ответил но без индивидуального решения — используем collective equity
    if hive_equity is not None:
        return hive_decide(state, hive_equity=hive_equity)

    return None


# ---------------------------------------------------------------------------
# step
# ---------------------------------------------------------------------------
def _step(args, phone, engine, save_dir, last_key, turn, hive: HiveClient | None, hand_id_holder: list):
    global last_action_at, last_join_check, unread_retries, session_start_stack, last_decision

    image, state = _read_frame(phone, engine, save_dir)
    if image is None:
        print("no screenshot — is the phone connected?", flush=True)
        time.sleep(1)
        return last_key, turn

    paused = bool(save_dir and (save_dir / "PAUSE").exists())
    if paused:
        state.buttons = {}

    street = (tuple(state.hero_cards), len(state.board_cards))
    state.we_were_aggressor = street in aggressor_streets

    # detect new hand → new hand_id
    hero = tuple(state.hero_cards)
    if hero and (not hand_id_holder[0] or (last_key and hero != last_key[0])):
        hand_id_holder[0] = f"hand_{int(time.time())}"

    key = (tuple(state.hero_cards), tuple(state.board_cards), state.call_amount)
    if key == last_key and "fold" in (state.buttons or {}):
        try:
            _publish(args, save_dir, image, state, None, paused)
        except OSError:
            pass
        time.sleep(0.05)
        return last_key, turn

    choice = _make_hive_decision(state, hive, hand_id_holder[0])

    if choice is not None and choice.size:
        aggressor_streets.add(street)

    if choice is None:
        if state.buttons:
            last_action_at = time.time()
        idle = time.time() - last_action_at
        if args.tap and idle > JOIN_CHECK_SEC and time.time() - last_join_check > JOIN_CHECK_SEC:
            last_join_check = time.time()
            xy = find_words(image, ("join", "rejoin"))
            if xy and xy[1] > image.shape[0] * 0.15:
                if save_dir:
                    cv2.imwrite(str(save_dir / f"join_{int(time.time())}.png"), image)
                phone.click(*xy)
                print(f"   sat out: tapped join at {xy}", flush=True)
                time.sleep(2)
                return None, turn
        if args.tap and idle > IDLE_TAP_SEC:
            h, w = image.shape[:2]
            if save_dir:
                cv2.imwrite(str(save_dir / f"idle_{int(time.time())}.png"), image)
            phone.click(w // 2, int(h * 0.45))
            print(f"   idle {IDLE_TAP_SEC}s: tapped table center to close popups", flush=True)
            last_action_at = time.time()
        time.sleep(0.05)
        try:
            _publish(args, save_dir, image, state, None, paused)
        except OSError:
            pass
        return None, turn

    if choice.unread and unread_retries < 1:
        unread_retries += 1
        print(f"   check/call label unread, re-reading ({unread_retries})", flush=True)
        return last_key, turn
    unread_retries = 0

    if state.hero_stack > 0:
        if not session_start_stack:
            session_start_stack = state.hero_stack
        elif state.hero_stack > session_start_stack * 5:
            session_start_stack = state.hero_stack
        ratio = state.hero_stack / session_start_stack
        if ratio < args.stop_loss or ratio >= args.take_profit:
            kind = "STOP-LOSS" if ratio < args.stop_loss else "TAKE-PROFIT"
            msg = f"{kind}: stack {state.hero_stack:.0f} from session start {session_start_stack:.0f} ({ratio:.0%})"
            STOP_FILE.write_text(msg + "\n")
            print(msg + " - stopping, leave the table", flush=True)
            raise KeyboardInterrupt

    last_action_at = time.time()
    if args.tap and choice.size:
        _bet(phone, image.shape, choice)
    elif args.tap:
        ok = phone.click(*choice.xy)
        print(f"   tap {choice.button} {choice.xy} -> {ok}", flush=True)

    _track_hand(state, choice, save_dir)
    key = (tuple(state.hero_cards), tuple(state.board_cards), state.call_amount)
    if key != last_key:
        turn += 1
        if save_dir:
            cv2.imwrite(
                str(save_dir / f"{time.strftime('%m%d_%H%M')}_{turn:04d}_{choice.decision.action.value}.png"), image
            )
        print(
            f"#{turn} {time.strftime('%H:%M:%S')} hero={state.hero_cards} "
            f"board={state.board_cards} stack={state.hero_stack:.0f} pot={state.pot:.0f} "
            f"call={state.call_amount:.0f} -> "
            f"{choice.decision.action.value.upper()} [{choice.button} {choice.xy}] "
            f"| {choice.decision.reasoning[:80]}",
            flush=True,
        )
    try:
        _publish(args, save_dir, image, state, choice, paused)
    except OSError:
        pass
    if args.tap:
        time.sleep(0.15)
    return key, turn


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    global STOP_FILE
    args = parse_args(argv)

    if args.save_dir:
        STOP_FILE = Path(args.save_dir) / "STOPPED"
    if STOP_FILE.exists():
        print(f"{STOP_FILE} exists ({STOP_FILE.read_text().strip()}) - delete it to play again")
        return 3

    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(name)s %(message)s",
        filename=args.log or None,
    )

    mode = SafetyMode.UNSAFE if args.tap else SafetyMode.DRY_RUN
    safety = SafetyFramework(SafetyConfig(mode=mode, enable_kill_switch=False))
    phone = ADBBackend(serial=args.serial, safety=safety, timeout=3.0)
    engine = VisionEngine.from_config(
        yaml.safe_load(open("config/bots.yaml", encoding="utf-8"))
    )
    engine.fast_text = True
    if engine.detector._stub or engine.classifier._stub:
        print("model load failed - exiting so the runner restarts", flush=True)
        return 1

    print(f"phone={args.serial} tap={'ON' if args.tap else 'off (watch only)'}  Ctrl+C to stop", flush=True)

    save_dir = Path(args.save_dir) if args.save_dir else None
    if save_dir:
        save_dir.mkdir(parents=True, exist_ok=True)

    # HIVE client setup
    hive: HiveClient | None = None
    if args.agent_id:
        hive = HiveClient(args.hub, args.agent_id, args.team_id, args.table_id)
        try:
            ok = _ensure_loop().run_until_complete(hive.connect())
            if not ok:
                print("[HIVE] connection failed — will retry", flush=True)
        except Exception as e:
            print(f"[HIVE] connection error: {e} — will retry", flush=True)
    else:
        print("[HIVE] no --agent-id, waiting (no solo play)", flush=True)

    hand_id_holder: list[str] = [""]
    last_key = None
    turn = 0

    try:
        while True:
            last_key, turn = _step(args, phone, engine, save_dir, last_key, turn, hive, hand_id_holder)
    except (Exception, SystemExit):
        print("step error:\n" + traceback.format_exc(), flush=True)
        return 1
    finally:
        if hive:
            _ensure_loop().run_until_complete(hive.close())
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("stopped")