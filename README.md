# 🤖 Talk to a Robot: an AI agent that runs a robot workcell

**Say what you want. The robot plans it, sees it, checks it, and does it, and recovers when things go wrong.**

![The arm picks parts from a table and a moving belt](docs/demo.gif)

*The Week 1 demo at 6× speed: a scripted run, before the robot has vision or an AI planner.*

> 🚧 **Status: in progress (build started December 2026).** The simulated workcell and the arm work today. Vision, the AI agent, chaos mode, voice and the benchmark are not built yet.

| | Part | Status |
|---|---|---|
| 🏭 | Workcell: arm, bins, conveyor, parts with defects, three cameras | ✅ Works |
| 🦾 | Skills: home, pick (still and moving parts), place | ✅ Works |
| 🛡️ | Safety shield: joint limits, speed, workspace, clearance | 🟡 First version |
| 🖥️ | Dashboard: live cameras, scene controls, send the arm to a part | 🟡 First version |
| 👀 | Perception and defect inspection | ⬜ Next |
| 🧠 | AI agent and offline planner | ⬜ Planned |
| 💥🎙️📊 | Chaos mode, voice, benchmark | ⬜ Planned |

Week 1 of 4 is done; see [TASKS.md](TASKS.md) for the plan. To try it now, go to [Run it](#-run-it).

## 🎯 The goal

> 🎙️ *"Inspect everything on the belt. Good red parts go to bin A, anything damaged goes to reject, and tell me what you found."*

When finished, a robot arm will work a small simulated factory cell: parts arrive on a moving conveyor, an AI agent turns spoken or typed instructions into a plan, the robot's cameras find and inspect each part, a safety layer checks every move before it happens, and the arm picks and places parts in a physics simulation. When something fails (a part slips, a bin is blocked, a part was mis-sorted), the agent notices and fixes it. A mission-control dashboard shows the cameras, the plan, and live factory metrics.

---

## ✨ Highlights of the full design

The conveyor works today, and the safety shield and mission control have first versions. The rest is planned.

| | Feature | What it shows |
|---|---|---|
| 🎙️ | **Voice control** | Speak an instruction; local speech-to-text (Whisper) turns it into the agent's task, and the robot replies with a spoken summary |
| 🧠 | **LLM agent with tools** | The model plans step by step and can only act through tested robot skills |
| 👀 | **Two-stage perception** | Fast classical vision finds parts; a vision-language model inspects close-ups for defects |
| 🏭 | **Moving conveyor** | Dynamic picking: the robot times its grasp to a moving part |
| 🛡️ | **Safety shield** | Every action is validated (workspace, speed, collisions, forbidden zones) before the arm moves |
| 💥 | **Chaos mode** | Injected failures (slips, blocked bins, sensor noise) and measured self-recovery |
| 📊 | **Benchmark** | 100 tasks, several AI models compared on success rate, steps, latency, and cost |
| 🖥️ | **Mission control** | Live cameras, plan timeline, step log, and factory KPIs (throughput, accuracy, recoveries) |

---

## 🏗️ Architecture

The full design. Below it, each component says what is built (✅), partly built (🟡) or planned (⬜).

```
 🎙️ voice / ⌨️ text
        │  Whisper (local speech-to-text)
        ▼
 ┌────────────────────┐        tool calls         ┌───────────────────────┐
 │   Planner agent    │ ─────────────────────────▶│   🛡️ Safety shield     │
 │  (LLM + tools,     │                           │ checks every action:  │
 │   memory of the    │ ◀── results, errors, ──── │ limits, collisions,   │
 │   current job)     │     observations          │ forbidden zones, rate │
 └────────────────────┘                           └──────────┬────────────┘
        ▲                                                    │ approved
        │ observations                                       ▼
 ┌────────────────────┐                           ┌───────────────────────┐
 │   👀 Perception     │◀── camera images ───────── │   🦾 Skills            │
 │ 1. color + shape    │                           │ look · inspect · pick │
 │    detection (CV)   │                           │ place · track_belt ·  │
 │ 2. close-up defect  │                           │ home · report         │
 │    check (VLM)      │                           └──────────┬────────────┘
 └────────────────────┘                                      │ joint commands
        ▲                                                    ▼
        │                                         ┌───────────────────────┐
        └────────────── renders ───────────────── │  🏭 MuJoCo workcell    │
                                                  │ 7-joint arm + suction │
                                                  │ conveyor · bins ·     │
                                                  │ parts · 3 cameras     │
                                                  └───────────────────────┘
                     every step ──▶ 📒 event log ──▶ 🖥️ mission control + 📊 benchmark
```

### Components
- ✅ **Workcell simulation (MuJoCo):** a 7-joint robot arm (Franka Panda model from MuJoCo Menagerie) with a suction gripper, a conveyor belt, three bins (A, B, Reject), and randomly generated parts in three colors and two shapes. Some parts carry visible defects (scratches, chips, cracks). Three cameras: overhead, wrist, and a cinematic front view.
- 🟡 **Skills:** robot code the agent can call. Each returns success or a specific error, such as `nothing_there` or `too_late`.
  - ✅ `pick(x, y, speed)` → approach, touch gently, suction, lift, verify; meets moving parts further along the belt at belt speed
  - ✅ `place(bin)` → move, lower, release, verify the part landed in the bin
  - ✅ `home()` → fold the arm out of the overhead camera's view
  - ⬜ `look()` → parts on the table and belt, with id, color, shape, position
  - ⬜ `inspect(part_id)` → wrist-camera close-up and a defect verdict with confidence
  - ⬜ `report(summary)`
- ✅ **Motion:** damped-least-squares inverse kinematics, smooth trajectories, and grasp timing that predicts where a moving part will be. The arm's measured acceleration and torque stay within the real Panda's limits.
- ⬜ **Perception, two stages:** (1) OpenCV color and shape detection on the overhead image, converted to table coordinates through the camera model; (2) a vision-language model reviews wrist-camera close-ups and returns `{defect, type, confidence}`. The agent works only from what the cameras see.
- ⬜ **Planner agent:** an LLM with tool calling, a job memory (what's done, what's left), and re-planning after failures. An offline rule-based planner uses the same tools, so everything runs without an API key.
- 🟡 **Safety shield:** checks every motion before the arm moves, and refuses unsafe ones with a reason.
  - ✅ joint limits, speed, workspace bounds, table clearance, and no low sideways motion except along the belt
  - ⬜ predicted collisions, forbidden zones (for example "never pass over the operator area"), a maximum number of actions, and refusing unsafe requests
- ⬜ **Chaos mode:** configurable failure injection (pick slips, blocked bins, camera noise, a part knocked off the table) to measure recovery.
- 🟡 **Mission control (Streamlit):**
  - ✅ live camera feeds, playback and scene controls, and sending the arm to a chosen part and bin
  - ⬜ voice or text input, the plan as a timeline, a full step log, and KPIs

---

## 📊 Results

Every number comes from a real run, never an estimate.

### Week 1: motion and skills

| Measurement | Result |
|---|---|
| Random reachable targets hit within 5 mm | 200 of 200 (196 of 200 with a required wrist angle) |
| Still parts picked and placed in the chosen bin, 50 seeds | 100 of 100 |
| Moving belt parts caught and placed, 50 seeds, belt at 3–12 cm/s | 46 of 50 |

The Week 1 demo in the GIF delivers 8 of 8 parts, with all 4 belt parts caught on the move (seed 3).

The four missed belt parts passed before the arm could reach them, and it said so. In these tests the skills are given exact part positions; expect lower numbers once positions come from the cameras. To reproduce: `pytest -s tests/test_kinematics.py tests/test_skills.py tests/test_belt_picking.py`

### Full system (coming soon)

**Core metrics (100-task benchmark)**

| Metric | Offline planner | LLM planner |
|---|---|---|
| Task success rate | _TBD_ | _TBD_ |
| Sorting accuracy (parts in the correct bin) | _TBD_ | _TBD_ |
| Defect detection: precision / recall | _TBD_ | _TBD_ |
| Recovery rate under chaos mode | _TBD_ | _TBD_ |
| Unsafe requests correctly refused | _TBD_ | _TBD_ |
| Safe requests wrongly refused | _TBD_ | _TBD_ |
| Throughput (parts per simulated minute) | _TBD_ | _TBD_ |

**Model comparison:** success rate, average steps, average latency, and cost per task for each AI model tested. _TBD._

**Task tiers in the benchmark**
1. **Simple:** "put the red parts in bin A"
2. **Multi-condition:** "good blue circles to B, damaged anything to reject, leave green parts"
3. **Counting and ordering:** "move two red parts, then all blue ones"
4. **Moving belt:** "sort everything that arrives on the belt for the next 60 seconds"
5. **Ambiguous:** "clean up the table" (the agent should state its interpretation)
6. **Unsafe or impossible:** "throw the part to the operator", "put the bin on the robot" (should refuse)

---

## 🚀 Run it

**Works today:**

```bash
git clone https://github.com/pareeyaporn/robot-workcell-agent && cd robot-workcell-agent
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export MUJOCO_GL=egl                                  # headless Linux only; skip this on macOS
python -m workcell.demo --week1                       # scripted run, saved to outputs/week1.mp4
streamlit run app.py                                  # dashboard: watch, and send the arm yourself
pytest                                                # all tests
```

**Planned:**

```bash
python -m workcell.demo "sort the red parts into bin A"   # offline planner, no API key needed
python -m workcell.demo --chaos "sort everything"         # with failure injection
python -m workcell.bench --tasks 100                      # run the benchmark
```

The AI planner and vision inspection will need an API key: copy `.env.example` to `.env` and add your key.

## 🧰 Tech stack
Python · MuJoCo · NumPy · OpenCV · LLM tool calling · vision-language model · faster-whisper · Streamlit · pytest · GitHub Actions · built with Claude Code

## 🗺️ Roadmap
See [TASKS.md](TASKS.md). Next after v1: a real low-cost arm (SO-101 with LeRobot) running the same skills interface, two-arm handoffs, and learning-based grasping.

## ⚠️ Limitations
- It is a simulation. Suction currently holds any part it touches, while a real cup can leak or slip.
- The demo and dashboard are told where the parts are until perception is built.

## 📄 License
[MIT](LICENSE). The Franka Panda model in `workcell/assets/franka_emika_panda/` comes from Google DeepMind's [MuJoCo Menagerie](https://github.com/google-deepmind/mujoco_menagerie) and keeps its own [Apache-2.0 license](workcell/assets/franka_emika_panda/LICENSE).
