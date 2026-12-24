# CLAUDE.md: robot-workcell-agent

Read TASKS.md first: it is the build plan, and its checkboxes are the source of truth for progress.

## Ground rules
- **Honest results only.** Every number in the README and `docs/results.md` (success rate, steps, recovery) comes from running `tests/` or the evaluation script. Never estimate or round up.
- **The skills and planners use the cell only through `workcell/cell.py`**, never the simulator directly. A new need goes into that interface first.
- **The agent acts only through skills** (`look`, `inspect`, `pick`, `place`, `home`, `report`). Skills report real success or failure from the simulation.
- **Every action passes the safety shield** (`workcell/safety.py`) before the arm moves. Never add a code path that bypasses it.
- **Perception uses the camera image.** True simulator positions are allowed only in tests, in `workcell/bench.py` (to check results) and in `workcell/scripted.py` (demos and manual controls without an agent), never in the agent's inputs.
- **No API keys in code or commits.** Keys live in `.env` (gitignored). Everything must also run with the offline planner and no key.
- **Reproducible:** scenes take a `seed`; demos and evaluations record their seeds.
- Small commits with clear messages (`sim: add bins`, `skills: pick with suction check`). Run `pytest`, `ruff check .` and `mypy` before pushing.

## Layout
- `workcell/` the package:
  - cell: `layout` (all measurements), `cell` (the interface the skills use), `scene` (the MuJoCo version of it), `chaos` (the same cell, but things go wrong: the robot must never be told)
  - robot: `kinematics`, `safety`, `skills`, `perception` (find and track parts), `inspection` (check for damage)
  - planning: `tools` (toolbox, job memory, `run_job`), `offline_planner`, `ai_planner`, `operator` (changes, questions and answers during a job), `ai` (model requests)
  - running it: `demo`, `server` and `web/` (the dashboard and its page), `live` (runs the cell for it), `replay` and `recording` (saved jobs), `routines` (saved instructions), `demos` (ready-made scenes for its Demos menu), `share` (makes the page in `docs/replay/` that replays jobs without a server; make it again after changing `web/replay.*`, `web/style.css` or the views), `views` (its cameras and drawings), `mission` (turns the event log into steps, reasons and scores), `voice` (speech to text on this computer; optional, and the tests run without its packages), `scripted`, `bench`, `benchmark` (the 100 tasks and what counts as right; run it to renew `docs/benchmark-tasks.md`), `wording` (40 more instructions, to score the offline planner on new ones), `run_benchmark` (runs and scores them), `refusals` (new unsafe and harmless requests for the AI; never change its rules to fit them), `stress` (parts arriving faster), `accuracy` (checks a finished job for the dashboard: never show it to the robot), `charts` (draws the README's charts from `docs/results/`), `log`
- `tests/` pytest
- `docs/` images, GIFs, notes, and the video page (`video.md`, with its files in `video/`)
- Mission control: `python -m workcell.server`. Plain HTML, CSS and JavaScript, with no build step and nothing loaded from the internet. Stop must be reachable at all times, so nothing may cover it. The server listens on this computer only and refuses other websites, because a request can move the robot and spend money on AI. Check changes in a real browser; the tests cannot see the page
- `README.md` stays short: the key results only. All results and what went wrong go in `docs/results.md`, and what each part does in `docs/components.md`
- `docs/results/` raw results behind those numbers

## Rendering
Set `MUJOCO_GL=egl` for offscreen rendering on headless Linux (CI does this). Leave it unset on macOS, where `egl` crashes MuJoCo on import.
