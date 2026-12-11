"""
Professional poker decision engine with HIVE coordination.

Features:
- Monte Carlo equity calculation (treys)
- Preflop ranges (Skansky/Chubukov)
- Postflop strategy (pot odds, implied odds)
- HIVE collective decisions
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

try:
    from treys import Card, Evaluator, Deck
    HAS_TREYS = True
except ImportError:
    HAS_TREYS = False


class ActionType(str, Enum):
    FOLD = "fold"
    CHECK = "check"
    CALL = "call"
    BET = "bet"
    RAISE = "raise"
    ALL_IN = "all_in"


@dataclass
class Decision:
    action: ActionType
    reasoning: str = ""
    confidence: float = 0.5
    bet_size: Optional[float] = None
    button: str = ""
    xy: tuple = (0, 0)
    size: str = ""  # for bet sizing: "third", "half", "three_quarter", "pot"
    unread: bool = False

    @property
    def decision(self) -> "Decision":
        """play_phone / bot_instance read choice.decision.action.value"""
        return self


# Same shape as Decision so older imports keep working.
VisionAction = Decision


# Preflop hand rankings (0-100, higher = stronger)
PREFLOP_RANKINGS = {
    "AA": 100, "KK": 97, "QQ": 94, "JJ": 91, "TT": 88,
    "AKs": 87, "99": 85, "88": 82, "AQs": 81, "77": 79,
    "AKo": 78, "AJs": 77, "66": 76, "KQs": 75, "ATs": 74,
    "55": 73, "QJs": 72, "KTs": 71, "AQo": 70, "44": 69,
    "JTs": 68, "A9s": 67, "KQo": 66, "33": 65, "ATo": 64,
    "KJs": 63, "QJo": 62, "A8s": 61, "T9s": 60, "22": 59,
    "KTo": 58, "A7s": 57, "A5s": 56, "A4s": 55, "A3s": 54,
    "A2s": 53, "98s": 52, "87s": 51, "76s": 50, "65s": 49,
}

_RANK_CHAR = {14: "A", 13: "K", 12: "Q", 11: "J", 10: "T"}
_SIZE_PRESETS = {"third", "half", "three_quarter", "pot"}


def _rank_char(n: int) -> str:
    return _RANK_CHAR.get(n, str(n))


def _get_preflop_rank(hole_cards: List[str]) -> float:
    """Get preflop hand strength (0-100)."""
    if len(hole_cards) < 2:
        return 0.0

    rank_order = {str(i): i for i in range(2, 10)}
    rank_order.update({"T": 10, "J": 11, "Q": 12, "K": 13, "A": 14})

    r1 = rank_order.get(hole_cards[0][0], 2)
    r2 = rank_order.get(hole_cards[1][0], 2)
    s1 = hole_cards[0][1]
    s2 = hole_cards[1][1]

    high = max(r1, r2)
    low = min(r1, r2)
    suited = (s1 == s2)
    pair = (r1 == r2)

    if pair:
        c = _rank_char(high)
        key = f"{c}{c}"
    else:
        key = f"{_rank_char(high)}{_rank_char(low)}{'s' if suited else 'o'}"

    return PREFLOP_RANKINGS.get(key, 30.0)


def _treys_equity(hole_cards: List[str], board: List[str], num_simulations: int = 1000) -> float:
    """Monte Carlo equity using treys."""
    if not HAS_TREYS or len(hole_cards) < 2:
        return 0.5

    evaluator = Evaluator()

    def to_treys(card_str: str) -> int:
        return Card.new(card_str)

    try:
        hero_hand = [to_treys(hole_cards[0]), to_treys(hole_cards[1])]
    except Exception:
        return 0.5

    board_treys = []
    for c in board:
        try:
            board_treys.append(to_treys(c))
        except Exception:
            pass

    used = set(hole_cards + board)
    deck = Deck()
    deck.cards = [c for c in deck.cards if Card.int_to_str(c) not in used]

    wins = 0
    valid_sims = 0

    for _ in range(num_simulations):
        try:
            deck_copy = list(deck.cards)
            needed_board = 5 - len(board_treys)
            if needed_board > len(deck_copy):
                continue
            run_board = board_treys + random.sample(deck_copy, needed_board)
            deck_remaining = [c for c in deck_copy if c not in run_board[len(board_treys):]]
            if len(deck_remaining) < 2:
                continue
            opp_hand = random.sample(deck_remaining, 2)

            hero_score = evaluator.evaluate(run_board, hero_hand)
            opp_score = evaluator.evaluate(run_board, opp_hand)

            if hero_score < opp_score:
                wins += 1
            valid_sims += 1
        except Exception:
            continue

    return wins / valid_sims if valid_sims else 0.5


def _detect_hand_strength(hole_cards: List[str], board: List[str]) -> Dict[str, float]:
    """Detect made hands and draws."""
    result = {
        "pair": 0.0,
        "two_pair": 0.0,
        "trips": 0.0,
        "straight": 0.0,
        "flush": 0.0,
        "full_house": 0.0,
        "quads": 0.0,
        "straight_draw": 0.0,
        "flush_draw": 0.0,
    }

    if len(board) < 3:
        return result

    all_cards = hole_cards + board
    ranks = [c[0] for c in all_cards]
    suits = [c[1] for c in all_cards]

    rank_counts = Counter(ranks)
    suit_counts = Counter(suits)

    for count in rank_counts.values():
        if count == 2:
            result["pair"] = max(result["pair"], 0.5)
        elif count == 3:
            result["trips"] = max(result["trips"], 0.8)
        elif count == 4:
            result["quads"] = 1.0

    pairs = sum(1 for c in rank_counts.values() if c == 2)
    if pairs >= 2:
        result["two_pair"] = 0.7

    if result["trips"] > 0 and result["pair"] > 0:
        result["full_house"] = 0.9

    for _suit, count in suit_counts.items():
        if count >= 5:
            result["flush"] = 1.0
        elif count == 4:
            result["flush_draw"] = 0.6

    rank_order = {str(i): i for i in range(2, 10)}
    rank_order.update({"T": 10, "J": 11, "Q": 12, "K": 13, "A": 14})
    numeric_ranks = sorted(set(rank_order.get(r, 2) for r in ranks))

    for i in range(len(numeric_ranks) - 4):
        if numeric_ranks[i + 4] - numeric_ranks[i] == 4:
            result["straight"] = 0.9
            break

    if result["straight"] == 0:
        for i in range(len(numeric_ranks) - 3):
            if numeric_ranks[i + 3] - numeric_ranks[i] == 3:
                result["straight_draw"] = 0.5
                break

    return result


def legal_actions(state: Any) -> List[str]:
    buttons = getattr(state, "buttons", {}) or {}
    text = {k: (v or "").lower() for k, v in (getattr(state, "button_text", {}) or {}).items()}
    legal: List[str] = []
    if "fold" in buttons:
        legal.append("fold")
    if "check_call" in buttons:
        cc = text.get("check_call", "")
        if "call" in cc or any(ch.isdigit() for ch in cc) or getattr(state, "call_amount", 0) > 0:
            legal.append("call")
        elif "chec" in cc or "heck" in cc:
            legal.append("check")
        else:
            legal.append("unknown")
    if "bet" in buttons:
        bet_text = text.get("bet", "")
        if "check_call" not in buttons and "all" in bet_text:
            legal.append("call")
        else:
            legal.append("raise" if "raise" in bet_text else "bet")
    return legal


def _is_allin_call(state: Any) -> bool:
    buttons = getattr(state, "buttons", {}) or {}
    bet_text = ((getattr(state, "button_text", {}) or {}).get("bet") or "").lower()
    return "check_call" not in buttons and "all" in bet_text


def _normalize_size(size: str) -> str:
    if not size:
        return ""
    if size in _SIZE_PRESETS:
        return size
    if size in ("two_thirds", "2/3"):
        return "half"
    return "three_quarter"


def decide(
    state: Any,
    hive_equity: Optional[float] = None,
    hive_decision: Optional[Dict] = None,
    iterations: int = 1000,
) -> Optional[Decision]:
    """
    Professional poker decision with HIVE coordination.

    Args:
        state: GameState with hero_cards, board_cards, pot, call_amount, buttons
        hive_equity: Collective equity from HIVE (optional)
        hive_decision: Collective decision from HIVE (optional)

    Returns:
        Decision with action, button coords, bet sizing
    """
    hero_cards = getattr(state, "hero_cards", [])
    board = getattr(state, "board_cards", [])
    pot = float(getattr(state, "pot", 0.0) or 0.0)
    call_amount = float(getattr(state, "call_amount", 0.0) or 0.0)
    buttons = getattr(state, "buttons", {}) or {}

    if not hero_cards:
        return None
    if "fold" not in buttons:
        return None
    if "check_call" not in buttons and not _is_allin_call(state):
        return None

    # HIVE override: if we have collective decision, use it
    if hive_decision and hive_equity is not None:
        action_str = hive_decision.get("action", "fold")
        strategy = hive_decision.get("strategy", "")
        button_map = {
            "fold": "fold",
            "check": "check_call",
            "call": "check_call",
            "raise": "bet",
            "bet": "bet",
            "all_in": "bet",
        }
        button = button_map.get(action_str, "fold")
        try:
            hive_action = ActionType(action_str)
        except ValueError:
            hive_action = ActionType.FOLD
            button = "fold"
        if button in buttons:
            size = _normalize_size("three_quarter" if action_str in ("raise", "bet") else "")
            return Decision(
                action=hive_action,
                reasoning=f"HIVE collective: {action_str} (equity={hive_equity:.0%}, strategy={strategy})",
                confidence=0.95,
                bet_size=pot * 1.5 if action_str == "raise" else None,
                button=button,
                xy=tuple(buttons[button]),
                size=size,
            )

    if len(board) >= 3:
        equity = _treys_equity(list(hero_cards), list(board), num_simulations=iterations)
        hand_strength = _detect_hand_strength(list(hero_cards), list(board))
    else:
        equity = _get_preflop_rank(list(hero_cards)) / 100.0
        hand_strength = {}

    if call_amount > 0:
        pot_odds = call_amount / (pot + call_amount)
    else:
        pot_odds = 0.0

    # QUADS / STRAIGHT → ALL-IN
    if hand_strength.get("quads", 0) >= 1.0 or hand_strength.get("straight", 0) >= 0.9:
        if "bet" in buttons:
            return Decision(
                action=ActionType.ALL_IN,
                reasoning=f"QUADS/STRAIGHT! equity={equity:.0%} ALL-IN",
                confidence=1.0,
                button="bet",
                xy=tuple(buttons["bet"]),
                size="pot",
            )

    # FULL HOUSE / FLUSH → RAISE BIG
    if hand_strength.get("full_house", 0) >= 0.9 or hand_strength.get("flush", 0) >= 1.0:
        if "bet" in buttons:
            return Decision(
                action=ActionType.RAISE,
                reasoning=f"FULL HOUSE/FLUSH! equity={equity:.0%} raise 2x pot",
                confidence=0.95,
                bet_size=pot * 2.0,
                button="bet",
                xy=tuple(buttons["bet"]),
                size="pot",
            )

    # TRIPS / TWO PAIR → RAISE
    if hand_strength.get("trips", 0) >= 0.8 or hand_strength.get("two_pair", 0) >= 0.7:
        if "bet" in buttons:
            return Decision(
                action=ActionType.RAISE,
                reasoning=f"TRIPS/TWO PAIR equity={equity:.0%} raise 1.5x pot",
                confidence=0.9,
                bet_size=pot * 1.5,
                button="bet",
                xy=tuple(buttons["bet"]),
                size="three_quarter",
            )

    # STRONG DRAW (flush + straight) → RAISE (not on river)
    if (
        len(board) < 5
        and hand_strength.get("flush_draw", 0) >= 0.6
        and hand_strength.get("straight_draw", 0) >= 0.5
    ):
        if "bet" in buttons:
            return Decision(
                action=ActionType.RAISE,
                reasoning=f"COMBO DRAW equity={equity:.0%} raise",
                confidence=0.85,
                bet_size=pot * 0.75,
                button="bet",
                xy=tuple(buttons["bet"]),
                size="three_quarter",
            )

    # TOP PAIR GOOD KICKER → BET/RAISE
    if hand_strength.get("pair", 0) >= 0.5 and equity >= 0.65:
        if "bet" in buttons:
            return Decision(
                action=ActionType.BET,
                reasoning=f"TOP PAIR equity={equity:.0%} bet 0.75x pot",
                confidence=0.8,
                bet_size=pot * 0.75,
                button="bet",
                xy=tuple(buttons["bet"]),
                size="three_quarter",
            )

    # PREFLOP: premium hands (AA, KK, QQ, AKs) → RAISE
    if len(board) == 0:
        preflop_rank = _get_preflop_rank(list(hero_cards))
        if preflop_rank >= 85:
            if "bet" in buttons:
                return Decision(
                    action=ActionType.RAISE,
                    reasoning=f"PREMIUM hand (rank={preflop_rank:.0f}) raise 3x BB",
                    confidence=0.95,
                    bet_size=max(call_amount * 3, pot * 0.75),
                    button="bet",
                    xy=tuple(buttons["bet"]),
                    size="three_quarter",
                )
        elif preflop_rank >= 70:
            if "bet" in buttons and call_amount > 0:
                return Decision(
                    action=ActionType.RAISE,
                    reasoning=f"STRONG hand (rank={preflop_rank:.0f}) raise",
                    confidence=0.85,
                    bet_size=call_amount * 2.5,
                    button="bet",
                    xy=tuple(buttons["bet"]),
                    size="three_quarter",
                )
            if "check_call" in buttons:
                return Decision(
                    action=ActionType.CALL,
                    reasoning=f"STRONG hand (rank={preflop_rank:.0f}) call",
                    confidence=0.8,
                    button="check_call",
                    xy=tuple(buttons["check_call"]),
                )

    # POT ODDS DECISION
    if equity > pot_odds + 0.1:
        if "bet" in buttons and equity >= 0.7:
            return Decision(
                action=ActionType.BET,
                reasoning=f"equity={equity:.0%} > pot_odds={pot_odds:.0%} bet",
                confidence=0.8,
                bet_size=pot * 0.66,
                button="bet",
                xy=tuple(buttons["bet"]),
                size="half",
            )
        if "check_call" in buttons:
            return Decision(
                action=ActionType.CALL,
                reasoning=f"equity={equity:.0%} > pot_odds={pot_odds:.0%} call",
                confidence=0.75,
                button="check_call",
                xy=tuple(buttons["check_call"]),
            )
        if "check" in buttons:
            return Decision(
                action=ActionType.CHECK,
                reasoning=f"equity={equity:.0%} check",
                confidence=0.7,
                button="check_call",
                xy=tuple(buttons.get("check_call", buttons.get("check", (0, 0)))),
            )

    # MARGINAL → CHECK/CALL if cheap
    if equity >= pot_odds and call_amount < pot * 0.3:
        if "check_call" in buttons:
            return Decision(
                action=ActionType.CALL,
                reasoning=f"marginal equity={equity:.0%} cheap call",
                confidence=0.6,
                button="check_call",
                xy=tuple(buttons["check_call"]),
            )

    # WEAK → FOLD
    if "fold" in buttons:
        return Decision(
            action=ActionType.FOLD,
            reasoning=f"weak equity={equity:.0%} < pot_odds={pot_odds:.0%} fold",
            confidence=0.7,
            button="fold",
            xy=tuple(buttons["fold"]),
        )

    if "check_call" in buttons:
        return Decision(
            action=ActionType.CHECK,
            reasoning="fallback check",
            confidence=0.5,
            button="check_call",
            xy=tuple(buttons["check_call"]),
        )

    return None
