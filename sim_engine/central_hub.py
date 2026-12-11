"""
Central Hub for Multi-Agent State Synchronization.

WebSocket-based coordination for HIVE multi-bot poker:
- Agent registration & heartbeat
- Encrypted state sync
- Hole card sharing (Roadmap5 Phase 2)
- Collective equity calculation (treys Monte Carlo)
- Collective decision broadcast

Educational Use Only: Designed for controlled research environments.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set

import websockets
from cryptography.fernet import Fernet
from pydantic import BaseModel, Field


class AgentStatus(str, Enum):
    CONNECTED = "connected"
    ACTIVE = "active"
    IDLE = "idle"
    DISCONNECTED = "disconnected"


class MessageType(str, Enum):
    REGISTER = "register"
    STATE_SYNC = "state_sync"
    DECISION_REQUEST = "decision_request"
    DECISION_RESPONSE = "decision_response"
    HEARTBEAT = "heartbeat"
    ERROR = "error"
    CARD_SHARE = "card_share"
    COLLECTIVE_EQUITY = "collective_equity"


class AgentStateMessage(BaseModel):
    agent_id: str = Field(..., min_length=1)
    message_type: str  # accept raw string, not enum, for flexibility
    timestamp: float = Field(default_factory=time.time)
    state_data: Dict[str, Any] = Field(default_factory=dict)
    environment_id: Optional[str] = None
    requires_sync: bool = False


@dataclass
class AgentConnection:
    agent_id: str
    websocket: websockets.WebSocketServerProtocol
    status: AgentStatus = AgentStatus.CONNECTED
    environment_id: Optional[str] = None
    last_heartbeat: float = field(default_factory=time.time)
    state_data: Dict[str, Any] = field(default_factory=dict)


# Preflop equity кэш (рассчитан один раз)
PREFLOP_EQUITY_CACHE = {
    "AA": 0.85, "KK": 0.82, "QQ": 0.80, "JJ": 0.77, "TT": 0.75,
    "AKs": 0.67, "AQs": 0.66, "AJs": 0.65, "ATs": 0.64,
    "AKo": 0.65, "AQo": 0.64, "AJo": 0.63,
    "99": 0.72, "88": 0.69, "77": 0.66, "66": 0.63,
    "KQs": 0.63, "KJs": 0.62, "KTs": 0.61,
    "QJs": 0.60, "QTs": 0.59, "JTs": 0.58,
    "T9s": 0.57, "98s": 0.56, "87s": 0.55, "76s": 0.54,
}


def _get_preflop_key(hole_cards: List[str]) -> str:
    """Быстрый ключ для preflop hands."""
    if len(hole_cards) < 2:
        return ""

    rank_order = {str(i): i for i in range(2, 10)}
    rank_order.update({"T": 10, "J": 11, "Q": 12, "K": 13, "A": 14})

    r1, r2 = rank_order.get(hole_cards[0][0], 2), rank_order.get(hole_cards[1][0], 2)
    s1, s2 = hole_cards[0][1], hole_cards[1][1]

    high, low = max(r1, r2), min(r1, r2)
    suited = "s" if s1 == s2 else "o"

    rank_char = {14: "A", 13: "K", 12: "Q", 11: "J", 10: "T"}

    if r1 == r2:
        return f"{rank_char.get(high, str(high))}{rank_char.get(high, str(high))}"
    else:
        return f"{rank_char.get(high, str(high))}{rank_char.get(low, str(low))}{suited}"


class CentralHub:
    def __init__(
        self,
        host: str = "localhost",
        port: int = 8765,
        encryption_key: Optional[bytes] = None,
        heartbeat_interval: float = 30.0,
        heartbeat_timeout: float = 90.0,
    ):
        self.host = host
        self.port = port
        self.encryption_key = encryption_key or Fernet.generate_key()
        self.cipher = Fernet(self.encryption_key)
        self.agents: Dict[str, AgentConnection] = {}
        self._connections = self.agents
        self.environments: Dict[str, Set[str]] = {}
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self.heartbeat_interval = heartbeat_interval
        self.heartbeat_timeout = heartbeat_timeout
        self.message_queue: asyncio.Queue = asyncio.Queue()
        self.server: Optional[websockets.WebSocketServer] = None

    # ---- crypto helpers ----
    def encrypt_state(self, state_data: Dict[str, Any]) -> str:
        return self.cipher.encrypt(json.dumps(state_data).encode()).decode()

    def decrypt_state(self, encrypted_data: str) -> Dict[str, Any]:
        return json.loads(self.cipher.decrypt(encrypted_data.encode()).decode())

    # ---- registration ----
    async def register_agent(
        self,
        websocket: websockets.WebSocketServerProtocol,
        agent_id: str,
        environment_id: Optional[str] = None,
    ) -> None:
        connection = AgentConnection(
            agent_id=agent_id,
            websocket=websocket,
            environment_id=environment_id,
            status=AgentStatus.ACTIVE,
        )
        self.agents[agent_id] = connection
        if environment_id:
            self.environments.setdefault(environment_id, set()).add(agent_id)

        response = {
            "message_type": MessageType.REGISTER.value,
            "status": "success",
            "agent_id": agent_id,
            "encryption_key": self.encryption_key.decode(),
            "agents_in_environment": len(self.environments.get(environment_id, set())),
        }
        await websocket.send(json.dumps(response))
        print(f"[HUB] + {agent_id} in env={environment_id}", flush=True)

    # ---- state sync ----
    async def handle_state_sync(self, agent_id: str, message: AgentStateMessage) -> None:
        if agent_id not in self.agents:
            return
        agent = self.agents[agent_id]
        environment_id = message.environment_id or agent.environment_id
        if not environment_id:
            return
        agent.state_data = message.state_data
        agents_in_env = self.environments.get(environment_id, set())
        if len(agents_in_env) >= 2:
            await self._sync_environment_state(environment_id, agents_in_env)

    async def _sync_environment_state(self, environment_id: str, agent_ids: Set[str]) -> None:
        collective_state = {}
        planned_actions = []
        for agent_id in agent_ids:
            agent = self.agents.get(agent_id)
            if not agent:
                continue
            collective_state[agent_id] = agent.state_data
            if "planned_action" in agent.state_data:
                planned_actions.append({"agent_id": agent_id, "action": agent.state_data["planned_action"]})

        conflicts = self._detect_action_conflicts(planned_actions)
        collective_probs = self._calculate_collective_probabilities(collective_state)

        sync_message = {
            "message_type": MessageType.STATE_SYNC.value,
            "environment_id": environment_id,
            "timestamp": time.time(),
            "collective_probabilities": collective_probs,
            "conflicts_detected": conflicts,
            "agent_count": len(agent_ids),
        }
        for agent_id in agent_ids:
            agent = self.agents.get(agent_id)
            if agent:
                try:
                    await agent.websocket.send(json.dumps(sync_message))
                except websockets.exceptions.ConnectionClosed:
                    await self._handle_disconnect(agent_id)

    def _detect_action_conflicts(self, planned_actions: List[Dict[str, Any]]) -> List[str]:
        conflicts = []
        exclusive_actions = {}
        for action_data in planned_actions:
            action = action_data["action"]
            action_type = action.get("type")
            if action_type == "increment" and action.get("exclusive_resource"):
                resource = action["exclusive_resource"]
                if resource in exclusive_actions:
                    conflicts.append(
                        f"Conflict: {action_data['agent_id']} and {exclusive_actions[resource]} both claim {resource}"
                    )
                else:
                    exclusive_actions[resource] = action_data["agent_id"]
        return conflicts

    def _calculate_collective_probabilities(self, collective_state: Dict[str, Dict[str, Any]]) -> Dict[str, float]:
        equities = [s["equity"] for s in collective_state.values() if "equity" in s]
        confidences = [s["confidence"] for s in collective_state.values() if "confidence" in s]
        result: Dict[str, float] = {}
        if equities:
            result["average_equity"] = sum(equities) / len(equities)
            result["equity_variance"] = sum((e - result["average_equity"]) ** 2 for e in equities) / len(equities)
        if confidences:
            result["average_confidence"] = sum(confidences) / len(confidences)
        return result

    # ---- heartbeat ----
    async def handle_heartbeat(self, agent_id: str) -> None:
        if agent_id in self.agents:
            self.agents[agent_id].last_heartbeat = time.time()
            response = {
                "message_type": MessageType.HEARTBEAT.value,
                "status": "ack",
                "timestamp": time.time(),
            }
            try:
                await self.agents[agent_id].websocket.send(json.dumps(response))
            except websockets.exceptions.ConnectionClosed:
                await self._handle_disconnect(agent_id)

    async def _handle_disconnect(self, agent_id: str) -> None:
        if agent_id not in self.agents:
            return
        agent = self.agents[agent_id]
        if agent.environment_id and agent.environment_id in self.environments:
            self.environments[agent.environment_id].discard(agent_id)
            if self.environments[agent.environment_id]:
                await self._broadcast_agent_status(agent.environment_id, agent_id, AgentStatus.DISCONNECTED)
        del self.agents[agent_id]
        # clear partial card shares
        for session in self._sessions.values():
            session.get("hole_cards", {}).pop(agent_id, None)
        print(f"[HUB] - {agent_id}", flush=True)

    async def _broadcast_agent_status(self, environment_id: str, agent_id: str, status: AgentStatus) -> None:
        message = {
            "message_type": "agent_status_change",
            "agent_id": agent_id,
            "status": status.value,
            "timestamp": time.time(),
        }
        for other_agent_id in self.environments.get(environment_id, set()):
            if other_agent_id != agent_id and other_agent_id in self.agents:
                try:
                    await self.agents[other_agent_id].websocket.send(json.dumps(message))
                except websockets.exceptions.ConnectionClosed:
                    pass

    async def _heartbeat_monitor(self) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_interval)
            current_time = time.time()
            disconnected = [
                aid for aid, a in self.agents.items()
                if current_time - a.last_heartbeat > self.heartbeat_timeout
            ]
            for aid in disconnected:
                await self._handle_disconnect(aid)

    # ---- main client handler ----
    async def handle_client(self, websocket: websockets.WebSocketServerProtocol) -> None:
        agent_id: Optional[str] = None
        try:
            async for message_raw in websocket:
                try:
                    message_data = json.loads(message_raw)
                    message = AgentStateMessage(**message_data)

                    if message.message_type == MessageType.REGISTER.value or message.message_type == "register":
                        agent_id = message.agent_id
                        await self.register_agent(websocket, agent_id, message.environment_id)

                    elif agent_id is None:
                        await websocket.send(json.dumps({
                            "message_type": MessageType.ERROR.value,
                            "error": "Agent not registered",
                        }))
                        continue

                    elif message.message_type == MessageType.STATE_SYNC.value or message.message_type == "state_sync":
                        await self.handle_state_sync(agent_id, message)

                    elif message.message_type == MessageType.HEARTBEAT.value or message.message_type == "heartbeat":
                        await self.handle_heartbeat(agent_id)

                    elif message.message_type == MessageType.CARD_SHARE.value or message.message_type == "card_share":
                        await self.handle_card_share(agent_id, message, websocket)

                except Exception as e:
                    try:
                        await websocket.send(json.dumps({
                            "message_type": MessageType.ERROR.value,
                            "error": str(e),
                        }))
                    except Exception:
                        pass
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            if agent_id:
                await self._handle_disconnect(agent_id)

    # ---- CARD SHARE (HIVE) ----
    async def handle_card_share(
        self,
        agent_id: str,
        message: AgentStateMessage,
        websocket: websockets.WebSocketServerProtocol,
    ) -> None:
        """
        Receive hole cards from an agent, store in session,
        and when all agents in the environment have shared —
        calculate collective equity and broadcast decisions.
        """
        environment_id = message.environment_id
        if not environment_id:
            agent = self.agents.get(agent_id)
            environment_id = agent.environment_id if agent else None
        if not environment_id:
            return

        state_data = message.state_data
        hole_cards: List[str] = state_data.get("hole_cards", [])
        hand_id: str = state_data.get("hand_id", "")
        board: List[str] = state_data.get("board", [])
        pot: float = float(state_data.get("pot", 0))

        # get or create session
        session_key = f"{environment_id}:{hand_id}" if hand_id else environment_id
        if session_key not in self._sessions:
            self._sessions[session_key] = {"hole_cards": {}, "board": [], "pot": 0.0, "environment_id": environment_id}
        session = self._sessions[session_key]

        # validate: no duplicate cards across agents
        existing_cards: Set[str] = set()
        for aid, cards in session["hole_cards"].items():
            if aid != agent_id:
                existing_cards.update(cards)
        for c in hole_cards:
            if c in existing_cards:
                await websocket.send(json.dumps({
                    "type": "CARD_SHARE_RESULT",
                    "status": "error",
                    "error": f"Duplicate card '{c}' already held by another agent",
                }))
                return

        # store
        session["hole_cards"][agent_id] = hole_cards
        session["board"] = board
        session["pot"] = pot

        # count agents in environment
        agents_in_env = self.get_environment_agents(environment_id)
        total_agents = max(len(agents_in_env), len(session["hole_cards"]))
        shared_count = len(session["hole_cards"])

        # collect all known cards
        collective_cards: List[str] = []
        for cards in session["hole_cards"].values():
            collective_cards.extend(cards)

        exchange_complete = shared_count >= total_agents and total_agents >= 2

        result = {
            "status": "ok",
            "agent_id": agent_id,
            "hand_id": hand_id,
            "collective_known_cards": collective_cards,
            "collective_equity": 0.5,
            "agents_shared": shared_count,
            "agents_total": total_agents,
            "exchange_complete": exchange_complete,
        }

        # Отправляем быстрый ответ сразу
        await websocket.send(json.dumps({"type": "CARD_SHARE_RESULT", "data": result}))

        print(
            f"[HIVE] {agent_id} shared {hole_cards} | "
            f"session {session_key}: {shared_count}/{total_agents}",
            flush=True,
        )

        # Если все боты поделились — считаем решения в фоне (не блокируем)
        if exchange_complete:
            # Быстрый расчёт (preflop lookup или 80 MC)
            equity = self._calculate_collective_equity(collective_cards, board)
            result["collective_equity"] = equity
            decisions = self._compute_collective_decisions(
                collective_cards=collective_cards,
                board=board,
                pot=pot,
                agents=agents_in_env,
                equity=equity,
            )

            # Broadcast решений (async, не ждём)
            asyncio.create_task(self.broadcast_decision(environment_id, decisions))

            # Очистка сессии через 3 сек
            asyncio.get_event_loop().call_later(3.0, self._sessions.pop, session_key, None)

    def _compute_collective_decisions(
        self,
        collective_cards: List[str],
        board: List[str],
        pot: float,
        agents: List[str],
        equity: float,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Threshold-based HIVE strategy:
        - equity >= 0.65 → aggressive (raise/all-in) for BTN/CO, call for others
        - 0.45 <= equity < 0.65 → protective (check/call)
        - equity < 0.45 → passive (fold/check)
        """
        decisions: Dict[str, Dict[str, Any]] = {}
        for aid in agents:
            if equity >= 0.65:
                decisions[aid] = {
                    "action": "raise",
                    "amount": pot * 1.5,
                    "strategy": "hive_aggressive",
                }
            elif equity >= 0.45:
                decisions[aid] = {
                    "action": "call",
                    "amount": 0.0,
                    "strategy": "hive_protective",
                }
            else:
                decisions[aid] = {
                    "action": "fold",
                    "amount": 0.0,
                    "strategy": "hive_passive",
                }
        return decisions

    async def broadcast_decision(self, environment_id: str, decisions: Dict[str, Dict[str, Any]]) -> None:
        msg = {
            "type": "DECISION",
            "environment_id": environment_id,
            "decisions": decisions,
            "timestamp": time.time(),
        }
        encrypted = self.encrypt_state(msg)
        payload = json.dumps({"type": "DECISION", "data": encrypted})
        for agent_id in self.get_environment_agents(environment_id):
            agent = self.agents.get(agent_id)
            if agent:
                try:
                    await agent.websocket.send(payload)
                except Exception:
                    pass
        print(f"[HIVE] broadcast decisions to {len(decisions)} agents: {decisions}", flush=True)

    # ---- equity calculation (treys Monte Carlo) ----
    def _calculate_collective_equity(self, known_cards: List[str], board: List[str]) -> float:
        """Быстрый расчёт equity с кэшем."""
        if not known_cards:
            return 0.50

        # Preflop — мгновенный lookup
        if len(board) == 0 and len(known_cards) == 2:
            key = _get_preflop_key(known_cards)
            return PREFLOP_EQUITY_CACHE.get(key, 0.50)

        # Postflop — MC с уменьшенным числом симуляций
        try:
            return self._treys_equity(known_cards, board, num_simulations=80)
        except Exception:
            return 0.50

    @staticmethod
    def _treys_equity(hole_cards: List[str], board: List[str], num_simulations: int = 80) -> float:
        """Monte Carlo equity — оптимизировано для скорости."""
        from treys import Card, Evaluator, Deck

        evaluator = Evaluator()

        def to_treys(card_str: str) -> int:
            return Card.new(card_str)

        team_hands: List[List[int]] = []
        for i in range(0, len(hole_cards) - 1, 2):
            try:
                team_hands.append([to_treys(hole_cards[i]), to_treys(hole_cards[i + 1])])
            except Exception:
                continue

        if not team_hands:
            return 0.50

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
        import random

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

                best_team_score = min(
                    evaluator.evaluate(run_board, hand)
                    for hand in team_hands
                    if all(c not in run_board for c in hand)
                )
                opp_score = evaluator.evaluate(run_board, opp_hand)

                if best_team_score < opp_score:
                    wins += 1
                valid_sims += 1
            except Exception:
                continue

        return wins / valid_sims if valid_sims else 0.50

    # ---- utility ----
    def get_environment_agents(self, environment_id: str) -> List[str]:
        return [a.agent_id for a in self.agents.values() if a.environment_id == environment_id]

    def is_agent_connected(self, agent_id: str) -> bool:
        conn = self.agents.get(agent_id)
        return conn is not None and conn.status != AgentStatus.DISCONNECTED

    def get_session_cards(self, environment_id: str) -> Dict[str, List[str]]:
        session = self._sessions.get(environment_id, {})
        return dict(session.get("hole_cards", {}))

    def clear_session_cards(self, environment_id: str) -> None:
        session = self._sessions.get(environment_id, {})
        session.pop("hole_cards", None)

    async def broadcast_collective_state(self, environment_id: str, collective_data: Dict[str, Any]) -> None:
        message = {
            "type": MessageType.COLLECTIVE_EQUITY.value,
            "environment_id": environment_id,
            "data": collective_data,
            "timestamp": time.time(),
        }
        encrypted_msg = self.encrypt_state(message)
        for conn in self._connections.values():
            if conn.environment_id == environment_id:
                try:
                    await conn.websocket.send(encrypted_msg)
                except Exception:
                    pass

    async def broadcast_table_found(self, finder_agent_id: str, table_info: Dict[str, Any],
                                    environment_id: Optional[str] = None) -> None:
        msg = {"type": "TABLE_FOUND", "finder": finder_agent_id, "table": table_info, "timestamp": time.time()}
        encrypted = self.encrypt_state(msg)
        payload = json.dumps({"type": "TABLE_FOUND", "data": encrypted})
        targets = list(self.agents.values())
        if environment_id:
            targets = [a for a in targets if a.environment_id == environment_id]
        for conn in targets:
            if conn.agent_id == finder_agent_id:
                continue
            try:
                await conn.websocket.send(payload)
            except Exception:
                pass

    async def wait_for_agents(self, environment_id: str, required_count: int = 3, timeout: float = 30.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            count = sum(
                1 for a in self.agents.values()
                if a.environment_id == environment_id and a.status in (AgentStatus.ACTIVE, AgentStatus.IDLE)
            )
            if count >= required_count:
                return True
            await asyncio.sleep(0.5)
        return False

    async def reconnect_check(self, environment_id: str) -> Dict[str, bool]:
        return {aid: self.is_agent_connected(aid) for aid in self.get_environment_agents(environment_id)}

    # ---- server lifecycle ----
    async def start(self) -> None:
        self.server = await websockets.serve(self.handle_client, self.host, self.port)
        asyncio.create_task(self._heartbeat_monitor())
        print(f"Central Hub started on ws://{self.host}:{self.port}", flush=True)

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()


async def main():
    hub = CentralHub(host="localhost", port=8765)
    await hub.start()
    await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())