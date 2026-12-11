"""In-process training table. No device, network, OCR or live-input adapters.

Reduced Hold'em rules: three seats, one-chip ante, fixed two-chip continuation
on each street, no raises/side pots. The team retains its strongest active
holding; the other member folds. This demonstrates coordination, not optimal play.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import random

from sim_engine.hand_eval import DECK, best_rank, hand_strength


@dataclass(frozen=True)
class Observation:
    table: str
    hand: int
    revision: int
    bot: str
    hole: tuple[str, ...]
    board: tuple[str, ...]
    active: bool


class LocalTable:
    TEAM = ("sim-bot-1", "sim-bot-2")
    OPPONENT = "sim-opponent"
    TABLE = "local-training-1"
    STREETS = ("preflop", "flop", "turn", "river")

    def __init__(self, seed: int = 42):
        self.seed = seed
        self.rng = random.Random(seed)
        self.seats = (*self.TEAM, self.OPPONENT)
        self.stacks = {seat: 1000 for seat in self.seats}
        self.hand = 0
        self.revision = 0
        self.street_index = -1
        self.holes: dict[str, tuple[str, ...]] = {}
        self.board: list[str] = []
        self.deck: list[str] = []
        self.active: set[str] = set()
        self.pot = 0
        self.finished = True
        self.messages: dict[str, Observation] = {}
        self.last_plan: dict = {}
        self.last_actions: dict = {}
        self.messages_received = 0
        self.plans_applied = 0
        self.changed_actions = 0

    def _event(self, kind: str, **fields) -> dict:
        return {"event": kind, "table": self.TABLE, "hand": self.hand,
                "revision": self.revision, **fields}

    def _new_hand(self) -> list[dict]:
        if min(self.stacks.values()) < 9:
            raise RuntimeError("Недостаточно учебных фишек; начните новую сессию")
        self.hand += 1
        self.revision += 1
        self.deck = list(DECK)
        self.rng.shuffle(self.deck)
        self.holes = {seat: (self.deck.pop(), self.deck.pop()) for seat in self.seats}
        self.board = []
        self.active = set(self.seats)
        self.pot = 3
        for seat in self.seats:
            self.stacks[seat] -= 1
        self.street_index = 0
        self.finished = False
        self.messages.clear()
        self.last_plan = {}
        self.last_actions = {}
        return [self._event("HAND_STARTED", seed=self.seed, ante=1)]

    def receive(self, observation: Observation) -> None:
        """Accept only this table's current generated snapshot, once per bot."""
        if (observation.table != self.TABLE or observation.hand != self.hand
                or observation.revision != self.revision or observation.bot not in self.TEAM
                or observation.hole != self.holes[observation.bot]
                or observation.board != tuple(self.board)
                or observation.active != (observation.bot in self.active)
                or observation.bot in self.messages):
            raise ValueError("Foreign, stale, duplicate or invalid simulation observation")
        self.messages[observation.bot] = observation
        self.messages_received += 1

    def coordinate(self) -> dict:
        if set(self.messages) != set(self.TEAM):
            raise ValueError("Waiting for both simulation bots")
        eligible = [bot for bot in self.TEAM if self.messages[bot].active]
        leader = max(eligible, key=lambda bot: hand_strength(
            self.messages[bot].hole, self.messages[bot].board))
        decisions = {bot: ("call" if bot == leader else "fold")
                     for bot in eligible}
        return {"id": f"{self.TABLE}/{self.hand}/{self.revision}",
                "leader": leader, "decisions": decisions,
                "received_from": sorted(self.messages), "revision": self.revision,
                "reason": "Продолжает сильнейшая активная рука команды; остальные сохраняют фишки"}

    def _settle(self) -> list[dict]:
        while len(self.board) < 5:
            self.board.append(self.deck.pop())
        ranks = {seat: best_rank([*self.holes[seat], *self.board]) for seat in self.active}
        best = max(ranks.values())
        winners = sorted(seat for seat, rank in ranks.items() if rank == best)
        share, remainder = divmod(self.pot, len(winners))
        paid = self.pot
        for index, seat in enumerate(winners):
            self.stacks[seat] += share + (index < remainder)
        self.pot = 0
        self.finished = True
        return [self._event("SHOWDOWN", winners=winners, paid=paid,
                            ranks={seat: list(rank) for seat, rank in ranks.items()})]

    def step(self) -> list[dict]:
        if self.finished:
            return self._new_hand()
        if self.street_index == 4:
            return self._settle()
        self.revision += 1
        self.messages.clear()
        target = (0, 3, 4, 5)[self.street_index]
        while len(self.board) < target:
            self.board.append(self.deck.pop())
        events = []
        for bot in self.TEAM:
            message = Observation(self.TABLE, self.hand, self.revision, bot,
                                  self.holes[bot], tuple(self.board), bot in self.active)
            self.receive(message)
            events.append(self._event("STATE_RECEIVED", observation=asdict(message)))
        plan = self.coordinate()
        self.last_plan = plan
        events.append(self._event("PLAN_CREATED", **plan))
        self.last_actions = {bot: "fold" for bot in self.TEAM if bot not in self.active}
        for bot, action in plan["decisions"].items():
            # Independent reference policy at this training table always continues.
            changed = action != "call"
            self.changed_actions += int(changed)
            self.last_actions[bot] = action
            if action == "fold":
                self.active.remove(bot)
            else:
                self.stacks[bot] -= 2
                self.pot += 2
            events.append(self._event("ACTION_APPLIED", bot=bot, action=action,
                                      independent_action="call", changed=changed, plan_id=plan["id"]))
        # A local deterministic sparring agent; no external player data.
        self.stacks[self.OPPONENT] -= 2
        self.pot += 2
        self.last_actions[self.OPPONENT] = "call"
        self.plans_applied += 1
        self.street_index += 1
        return events

    def snapshot(self) -> dict:
        return {"mode": "local_simulation", "table": self.TABLE, "seed": self.seed,
                "hand": self.hand, "revision": self.revision,
                "street": "showdown" if self.finished else self.STREETS[max(0, self.street_index - 1)],
                "board": list(self.board), "pot": self.pot, "plan": self.last_plan,
                "messages_received": self.messages_received, "plans_applied": self.plans_applied,
                "changed_actions": self.changed_actions,
                "players": [{"id": seat, "team": seat in self.TEAM,
                             "hole": list(self.holes.get(seat, ())), "stack": self.stacks[seat],
                             "active": seat in self.active, "action": self.last_actions.get(seat, "—")}
                            for seat in self.seats]}
