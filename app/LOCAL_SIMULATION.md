# Local coordination in Poker Bots

Run `python app/main.py --simulation`, or double-click `Poker Simulation.bat`.
This opens the existing interface without the phone scanner, ADB, phone workers
or automatic phone startup. Press **Запустить симуляцию** in the local panel.
The normal app also exposes this panel via **Локальная симуляция**; its phone
workers remain independent. Simulation does not consume their screenshots or cards.

The local table uses the existing `sim_engine.hand_eval` card evaluator. All three
seats are software agents. Two share a team; the sparring agent always continues.
Reduced rules: 1-chip ante, 2 chips to continue each street, fold/call only,
no blinds, raises, all-ins or side pots. Cards are shuffled from a unique 52-card
deck; showdown pays the pot, splitting ties deterministically. This is a working
training scenario, not full no-limit Hold'em or evidence of strategy profitability.

Each team agent submits an immutable snapshot with table, hand and revision IDs.
The coordinator requires both current snapshots and chooses the strongest active
team holding using the existing street-dependent hand-strength heuristic. Other
active team members fold. Folded bots still publish their generated state. The
independent comparison policy always calls; `changed_actions` counts actual
differences from this reference, not measured profit improvement.

The UI shows cards, stacks, board, the common plan ID, its leader, sources, applied
actions, accepted-message count and applied-plan count. `STATE_RECEIVED`,
`PLAN_CREATED`, `ACTION_APPLIED`, and `SHOWDOWN` events are persisted as UTF-8 JSONL
under `runs/local_simulation/<session>.jsonl`. An error is shown as `error`, not
as successful coordination. Reusing the seed reproduces cards and decisions.

Headless smoke run:

```text
python -m app.simulation_runner --seed 42 --hands 3 --interval 0.01
python -m pytest tests/test_local_coordination.py -q
```

`tools/play_phone.py` is intentionally unchanged: it is the live ADB worker, not
the entry point for this local simulator. The app integrates the local session
through `BotRunner.simulation` and the `simulation_*` API methods.
