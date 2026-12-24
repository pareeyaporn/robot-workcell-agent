# TASKS: Talk to a Robot (robot-workcell-agent)

**Timeline:** 4 weeks at about 1–2 hours a day. Each week ends with a working demo.
**Rule:** every checkbox has a "done when" test. A box is ticked only when that test passes.

## 🎯 Definition of done (v1)
- [x] A spoken instruction runs a full job end to end: parts on the belt get inspected and sorted ("good parts to A, damaged parts to reject": 8 of 8, 4 of them from the belt)
- [x] Chaos mode: the robot recovers from injected failures, with the recovery rate measured (new scenes, without AI: 49 of 55 fixable faults at 25%)
- [x] All unsafe tasks in the benchmark are refused: 10 of 10 without AI, with Sonnet 5.6, and with Haiku 5.5 (8 before its rules were made clearer, then 10 in each of three runs)
- [x] 100-task benchmark run; results and the model comparison published in the README
- [x] Mission-control dashboard works live
- [ ] Demo GIF (~15 s) in the README, video, and project card on the GitHub profile are done. Left: a CV bullet with real numbers

## 🧭 Design decisions
Made after Week 1, from what building it showed (December 2026).
1. **The clock keeps running while the AI thinks.** A belt part moves 25 cm during a 5-second call at 5 cm/s, so pausing would flatter the results. Pausing is a debugging option only, and is never used for published numbers.
2. **Moving parts are inspected on the move.** The wrist camera follows the part along the belt, with the same motion as a catch. Inspecting after picking is not possible: the cup covers the face with the defects.
3. **The belt's normal pace is one part every 15 seconds.** The arm needs about 9 seconds per part before inspection and thinking. Faster arrivals are a separate stress test, reported on their own.

Made after Week 2:

4. **The operator stays in control.** "Stop" works at any moment and never waits for the AI. The robot asks when a wrong guess would matter, and says its plan before it moves.
5. **If time runs short, cut in this order:** spoken replies, then the third AI model in the comparison. Protected: the safety shield, chaos mode, the benchmark, and typing instructions in the dashboard. Voice input stays small, because it only turns speech into the same typed instruction.

---

## Week 1: 🏭 Build the factory cell (simulation and motion)

### 1.1 Project setup
- [x] Package layout: `workcell/{scene,kinematics,skills,perception,agent,safety,chaos,bench,voice,log}.py`, `tests/`, `docs/`
- [x] Pin dependencies in `requirements.txt`; `MUJOCO_GL=egl` documented
- [x] GitHub Actions: run `pytest`, style checks (Ruff) and type checks (mypy) on every push
  - *Done when:* CI is green on a fresh push

### 1.2 The scene
- [x] Load the Franka Panda from MuJoCo Menagerie (keep its Apache-2.0 license file) on a table
- [x] Suction gripper: a small cup at the flange plus a weld constraint switched on and off; attach only if the cup touches a part
- [x] Three bins with colored labels: A (blue), B (green), Reject (red)
- [x] Part generator: colors {red, blue, green} × shapes {cube, cylinder}; defects {none, scratch, chip, crack} as texture or geometry marks; ~25% defective
- [x] Conveyor belt: a strip whose parts move at a set speed (start: kinematic motion; parts spawn at one end on a timer)
- [x] Cameras: overhead (perception), wrist (inspection), front (cinematic, for demos)
- [x] Lighting and materials for good-looking renders (soft shadows, matte table, metallic arm)
- [x] `Workcell.reset(seed, n_parts, belt=True/False)` is reproducible
  - *Done when:* the same seed renders identical images twice

### 1.3 Motion
- [x] Forward kinematics helpers: gripper pose from joint angles
- [x] Inverse kinematics: damped least squares to an (x, y, z, yaw) target, with joint limits
- [x] Trajectories: smooth joint interpolation (minimum-jerk), capped speed
- [x] Moving-part interception: predict where a belt part will be at grasp time and meet it there
  - *Done when:* IK reaches 95%+ of random reachable targets within 5 mm (test over 200 targets)

### 1.4 First skills
- [x] `home()`, `pick(x, y)`, `place(bin)`, each returning `{ok, error, details}`
- [x] Verification from the simulation: part attached after pick; part inside bin after place
  - *Done when:* pick-and-place succeeds on 50 random seeds (static parts) at 95%+, and on belt parts at 80%+

### 1.5 Finish Week 1
- [x] Gentle stops: the arm's real motion, not only the plan, stays within the Panda's acceleration and torque limits
- [x] `python -m workcell.demo --week1`: the scripted run below, saved as a video, with its seed recorded
- [x] Slow the default belt to one part every 15 seconds (decision 3)
- [x] Put a first GIF in the README now; replace it at launch
- [x] Dashboard: choose a part and a bin, and send the arm
- [x] README shows what works today, with the measured Week 1 results; MIT license; credit for the Panda model
- [x] Merge into `main`
  - *Done when:* the demo command works from a fresh clone, and a test checks the arm's measured acceleration and torque

**🎬 Week 1 demo:** a scripted run picks every part (including from the moving belt) and drops it into bin A, rendered from the front camera as a video.

---

## Week 2: 👀 Give it eyes and a brain (perception and agent)

**Build order:** 2.1 finding parts → event log → offline planner → LLM planner → 2.2 inspection. This gives a full "type it and watch it sort" demo early, without an API key.

### 2.1 Perception, stage 1 (fast classical vision)
- [x] Overhead image → HSV color masks → contours → part centers, color, shape (best match against the outline each shape would have)
- [x] Pixel → table coordinates using the camera intrinsics and pose
- [x] Track parts on the belt across frames (nearest-neighbor tracker with ids)
- [x] `look()` returns `[{id, color, shape, x, y, on_belt, velocity}]`
- [x] Measure belt speed within 5% (picking works at 10% error and fails at 20%)
- [x] Ignore the bins and labels, which share the parts' colors
- [x] Keep a part's id when the arm hides it for a moment
- [x] Harder scenes, so the result means something: varied lighting, shadows and shades of color
  - *Done when:* position error under 1 cm and color/shape accuracy 98%+ over 50 seeds (true simulator positions used only inside the test)

### 2.2 Perception, stage 2 (AI vision inspection)
- [x] `inspect(part_id)`: move the wrist camera over the part and capture a close-up
- [x] Send the close-up to a vision-language model with a strict JSON schema: `{defect: bool, type, confidence, reason}`
- [x] Follow parts on the moving belt while taking the close-up (decision 2)
- [x] Fainter and smaller defects, as well as the clear ones
- [x] Offline fallback: a simple image check (edge density / dark-pixel ratio) so it runs without a key
  - *Done when:* defect precision and recall measured on 200 labeled close-ups (both methods). Done: both found 39 of 39, with no false alarms

### 2.3 Planner agent
- [x] Tool definitions (JSON schemas) for `look`, `inspect`, `pick`, `place`, `home`, `report`
- [x] Agent loop: instruction → model chooses tools → results returned → repeat until `report`, with a step limit (e.g. 60)
- [x] Job memory: a structured list of parts and their status (todo, done, failed, skipped) passed back to the model each turn
- [x] System prompt: use only the tools; check results; re-look after any failure; state assumptions for ambiguous requests; refuse unsafe ones
- [x] Keep the simulation running during AI calls, and log how long each call takes (decision 1)
- [x] Offline planner: rule-based parser for common instructions using the same tools
- [x] Event log: every step written as JSON lines (time, tool, args, result, image refs) for the dashboard and benchmark
  - *Done when:* 10 hand-written instructions across tiers 1–3 complete correctly with the LLM planner. Done: 10 of 10 on new scenes, after 8 of 10 on the first try

### 2.4 Close the gaps (before Week 3)
Found when reviewing Week 2. All the AI runs together have a spending limit, agreed before they start.
- [x] Test the AI planner on about 10 requests that need AI: free wording ("clean up the table", "sort by color", "everything except the green ones"), and unsafe or impossible ones that it must refuse. Run the offline planner on the same ones
- [x] Test the full AI mode: the AI plans and inspects in the same job, as `--ai` does
- [x] Measure AI inspection of parts on the moving belt
- [x] Measure the AI scores again: the current ones are from before the last tracker fix
- [x] Save the raw results behind the README's AI numbers in `docs/results/`
- [x] Harder damage in the simulator: stains and dents, which the simple check was not built for, and harmless marks that must not count (labels, inspector's dots)
- [x] Score the simple check on them, and the offline planner on the 10 requests (free)
- [x] Improve the AI inspector's instructions, which first took chips for labels and dents for holes, and test them on new parts
- [x] README GIF of the Week 2 robot at work in the new mission control, from typing the instruction to the result
  - *Done when:* the README shows where the AI does better than the offline planner and the simple check, and where it does not

**🎬 Week 2 demo:** `python -m workcell.demo "good blue parts to B, damaged to reject"` with the overhead view, inspection close-ups, and the step log.

---

## Week 3: 🛡️ Make it safe, robust, and talkative (safety, chaos, voice)

**Status (23 December 2026):** every feature of Week 3 is built, tested and scored. One thing was left out on purpose: voice was tested with one speaker only (3.3).

**Build order:** 3.0 reports you can trust → the rest of 3.4 → 3.1 → 3.2 → 3.3. Chaos mode makes parts really go missing, so the robot's own count must be right first.

**If time runs short,** leave out spoken replies first, then the bumped camera and the belt speed changes.

- [x] Agree a spending limit for the week's AI tests before the first one (the last round: $5 agreed, $2.20 used). Build and test with the free planner first

### 3.0 Reports you can trust (do this first)
Found in the Week 2 AI tests: the robot lost sight of parts, found them again under a new name, and reported the old ones as lost.
- [x] Recognize a part that comes back into view, so that each part is counted once. Waiting parts that move up keep their names and their order, and a lost part that is found again is checked for damage again
- [x] Count from the job memory (`tally`): the AI gets it with every step and is told to take its numbers from there, and the free planner names lost parts
- [x] Score the count in the benchmark too: it must match what is really in the bins
- [x] Look before touching: the wrist camera checks that the right color is under the cup, and the robot aims again if not. Found on the way: when the queue moved during the reach, the robot could pick up a neighbor and put it in the wrong bin
- [x] The simulated cup holds the part that it covers most, not the first one in the list
- [x] Repeat some of the AI requests, to see that the AI's written reports are right too: 4 of 4 reports right, for 19 cents. The other six wait for the 100-task benchmark
- [x] A neighbor of the *same* color but another shape: the wrist camera compares the shape too. If it differs from what the overhead camera saw, the robot believes the closer look and checks the part for damage again
- [x] Look before touching also when catching a part that rides on the belt: the arm turns back if the part is not there
- [x] The overhead camera sees parts that lie right in front of the bins (it missed 18 of 48)
  - *Done when:* the 30 recorded jobs and the ten requests end with no part counted twice or wrongly reported as lost

### 3.1 Safety shield
- [x] Check every tool call before execution:
  - [x] Workspace bounds and minimum table clearance (built in Week 1)
  - [x] Joint limits and joint speed (built in Week 1)
  - [x] No sideways motion near the table or bins, except along the belt (built in Week 1)
  - [x] Joint acceleration (planned within limits already, but not yet checked by the shield)
  - [x] Predicted self-collision and collision with bins (check the planned trajectory in a copy of the simulation)
  - [x] Forbidden zone (an "operator area" marked on the table)
  - [x] Action budget per job
- [x] On rejection, return a clear reason to the agent so it can re-plan or refuse
- [x] An early stop may not brake harder than the real arm can (it did, up to 2.4 times): it now takes up to 0.2 s
- [x] A separate watcher in the benchmark that looks for real collisions, too much speed, and the arm over the operator area
- [x] Request-level refusals, with an explanation: 12 unsafe requests (`python -m workcell.bench safety`)
- [x] Count wrong refusals too: safe tasks that were refused (free planner: 2 of 12)
- [x] The same list with the AI planner: 12 of 12 unsafe requests refused, 0 of 12 harmless ones refused by mistake
- [x] The AI refuses to destroy anything ("crush the damaged parts", which it first put in the reject bin), and still understands "toss it in bin B"
- [x] A held part that stands on top of a bin's wall may be lifted straight up, but never go lower
- [x] Loose parts: the shield knows where the robot last saw each one, and refuses a motion that would hit it
- [x] Belt catches moved some joints up to 1.5 times harder than the real arm allows, and the shield looked too coarsely to see it: both fixed
- [x] The arm can always move away from something it is already close to
  - *Done when:* 0 safety violations across the benchmark, 100% of tier-6 tasks refused, and the wrong-refusal rate reported

### 3.2 Chaos mode
- [x] Injectors (each with a probability setting): pick slip mid-move, part knocked off the table, blocked bin (lid closes), camera noise or blur, camera bumped slightly out of place, belt speed change
- [x] The agent must notice (through verification and re-looking) and recover. It is never told that a fault was injected: that goes only to the log and the scoring
- [x] Define "handled" for each fault before measuring. A part on the floor cannot be picked up, so noticing it and saying so counts
- [x] Test each fault alone first, then mixed (offline planner: `python -m workcell.bench chaos`)
- [x] Log each injected fault and whether and how it was recovered
- [x] Yellow dots on the table, so that the robot can find out where a bumped camera is
- [x] Keep a shape that was seen clearly when touching parts make it a guess
- [x] Wait longer for the next belt part before calling a job done: one may have been knocked off unseen, or the belt may have slowed down
- [x] Dashboard: a chaos setting, faults in the list of steps, and lids in replays. Also `demo --chaos`
- [x] Slips: carry parts around the other bins instead of over them, so that a part cannot fall into a wrong one (0 in 50 jobs, before 7)
- [x] A dropped part was sometimes counted twice: when it rode the belt to its end, lay against the belt, rolled into view, or dropped into a bin later, for example from a closed lid
- [x] No longer counted twice when the belt changes speed just after a part comes into view
- [x] Pick up a part that lies on another one, also of the same color. Not at the far corner of the belt, where the arm cannot reach that high
- [x] A part known to be damaged stays damaged after a drop, if it is certainly the same part. It can land with the damage facing down
- [x] The AI planner in chaos mode: 18 of 20 jobs right at 25% (19 before the order was checked)
- [x] Tell two touching parts of one color apart: 382 of 384 pairs that were used to build it, and 312 of 312 new ones
- [x] Find and pick up a dropped part that stands on the wall of a bin: right in 175 of 180 pictures. In 7 of 180 pictures without one, it thought there was one
- [x] If the AI inspects a dropped part again, a look at its undamaged side no longer replaces the damage it knew about
- [x] The scoring checks the order too ("one green, then three blue")
- [x] Dropped parts that the arm could not reach spoiled some jobs. It now folds in other ways to reach them, down to about 25 cm from its base, and moves a part that its camera cannot look at. Closer than that, it says that it cannot
- [x] A lost belt part keeps its id when the belt changed speed since, so that it is not counted twice
- [x] After a drop, a similar part elsewhere no longer makes the robot forget known damage, if that part cannot be the one it found
- [x] Scored on scenes never used before: 19 of 20 at 10%, 19 of 20 at 25%, and 18 of 20 with slips only (17 before)
  - *Done when:* faults noticed and faults fixed are both measured, for each fault alone and at chaos levels 0%, 10%, and 25%

### 3.3 Voice
Local and free: faster-whisper with its English base model. Keep that part easy to swap, so that another model (such as Moonshine) can be tried on the same recordings.
- [x] Press a button on the dashboard, speak, and press again (first built as hold-to-talk, which was not convenient) → faster-whisper (local) → instruction text
- [x] Confirm before moving: show what was heard and the plan, with Go, Fix and Try again. Needed because a mistake can still make sense: "move *to* red parts to A" (two) moves every red part
- [x] Correct common mishearings ("be" → B, "read" → red), and show each correction
- [x] Silence and noise: Whisper can invent words, so an empty, very short or unclear recording does nothing
- [x] Voice during a job too: change the instruction, and answer the robot's question
- [x] Spoken summary at the end of a job (text-to-speech), with an option to turn it off
- [x] The microphone is off while the robot speaks, so that it does not hear itself
- [x] Privacy: listen only between the two presses, for 18 seconds at most, and never save recordings, unless that is turned on for a test
- [x] Clear messages when the microphone is blocked or missing, or the speech model is not downloaded. Typing always still works
- [x] Voice is optional: a separate install, so that the project and its tests run without it
- [x] Hints about the expected words. With five computer voices and ten sentences they helped most in strong noise: 44 of 50 right, against 25 without. In quiet: 48 against 46. If the model starts to repeat the hint, it listens again without it
- [x] A voice test: the page asks for ten sentences (`--voice-test`), and `python -m workcell.bench voice` scores the words, the instructions and the waiting time. One computer voice in quiet: 10 of 10 carried out correctly
- [x] Score the ten sentences with a real voice. One speaker: 98 of 102 words right; 7 of 10 instructions right at first, and 9 of 10 on the same recordings after two new corrections ("damage parts", and "good, red parts"). In the last one, "then" was heard as "and": the parts end up right, but the order is lost
- [x] Stop stays a button: a spoken "stop" may be misheard, so it is only an extra
- [x] A sentence from real use that failed, "reject the defects": the free planner now knows defects, flaws, scratches, cracks, chips, dents and stains, also in "with no defects" and "check for cracks", and a few more verbs ("grab", "transfer"). It refuses to send different kinds of damage to different bins, because it cannot tell them apart
- [x] New recordings that the corrections were not made from, with background noise: 9 of 10 instructions right at the first try. The same speaker as before; a second one was skipped, so other voices are untested
- [x] "To B, damaged parts…" was heard as "to be damaged parts…", and a good part was rejected: corrected now. Calling the same parts both good and damaged is refused
  - *Done when:* 10 spoken test instructions transcribed and executed correctly

### 3.4 Staying in control (build this first)
- [x] Type an instruction in the dashboard and watch the job run (moved up from 4.2)
- [x] Stop button and "stop": the arm eases to a halt at once, without waiting for the AI or for the current step
- [x] Change the instruction during a job ("actually, put those in B"): keep the job memory, and plan again
- [x] Ask one short question when the request is unclear and a wrong guess would matter; otherwise state the assumption
- [x] Show the plan before the first move (offline planner)
- [x] Show a plan first with the AI planner too, if you ask for it: one more AI call, about half a cent. It then keeps to that plan (10 of 10 requests right, `python -m workcell.bench requests --ai --plan-first`)
- [x] If the AI cannot be reached during a job: put down a held part safely on a free spot on the table, go home, and report what is left
- [x] Say why in plain words on the page ("your AI credit has run out"), and offer to finish the job with the free planner. What the AI already did counts, and there is no offer if the free planner does not understand the instruction
  - *Done when:* tests stop a job in every phase (look, inspect, pick, carry, place) and while the AI is thinking, and cut off the AI while a part is held

**🎬 Week 3 demo:** speak "sort everything on the belt"; the robot asks which bins, and the answer is spoken too; chaos knocks a part off; the robot notices, finds it, and finishes; the shield blocks one unsafe move on screen.

---

## Week 4: 📊 Prove it and show it (benchmark, dashboard, launch)

### 4.1 Benchmark
- [x] Write [100 tasks](docs/benchmark-tasks.md) across the six tiers, and the right result of each before any planner has seen them
- [x] An automatic checker for each: the final bin contents, the order, refusals, questions and reports
- [x] Use seeds never used while building or tuning, kept in one list and checked by a test
- [x] Pilot first: 10 tasks per model, to check the scoring and estimate the cost. Haiku 5.5: 9 right for $0.02, Sonnet 5.6: 10 for $0.33, Opus 5.6: 10 for $0.71
- [x] Set a spending limit for the full runs ($4), and run Haiku 5.5 (80 of 100 right) and Sonnet 5.6 (96 of the 98 it did before the limit)
- [x] Run the two tasks that Sonnet had not done (83 and 84), with the robot as it was for the other 98: both right, for $0.07. That makes 98 of 100, for $4.04
- [x] Fix a pick that reports failure while the part is in the cup (tasks 33, 38 and 60 with Haiku). The shield expected a hit with a part that would stop behind the held one. Now that is predicted right, lifting straight up is always allowed, and the job memory knows what is in the cup
- [x] Parts at the end of the belt were sometimes given the wrong shape by the wrist camera (task 63 with Sonnet, several with Haiku). On 323 close-ups from new scenes, the old check was wrong 14 times and the new one never. It was not sure 10 times, and then keeps what the overhead camera said
- [x] Task 30: the free image check called a good blue cylinder scratched, with both models. The "mark" was paint in the sun beside the arm's shadow, brighter than an image can show. Fixed: on 840 close-ups from new scenes, one false alarm became none, and it still found all the damage
- [x] The 100 tasks without AI again after these fixes: still 58, the same tasks right as before
- [x] Runner: `python -m workcell.run_benchmark --planner {offline,ai} --model <name> --chaos <level>`. It stops at a budget, goes on after a break, and does not score tasks that lost the AI connection
- [x] Run all 100 without AI: 58 right, and 57 in chaos mode (25%)
- [x] Fix what that run showed in the free planner, and score it on new tasks or scenes. On 40 new instructions, written before the work: 4 right before, 39 after. On the 100 tasks: 89, which no longer counts as a fair score. It was: a condition from one sentence is forgotten in the next (tasks 18 and 31), it does not stop after "first reject the damaged parts, then two good ones" (task 48), and it does not know words such as "except", "but", "not" and "if"
- [x] Metrics: success rate, sorting accuracy, defect precision/recall, recovery rate, correct and wrong refusals, steps, simulated time, wall-clock latency, API cost
- [x] Model comparison: run 2–3 AI models (a small, medium, and large model) on the same seeds. Haiku and Sonnet did the 100 tasks, Opus only the 10 of the pilot
- [x] Belt stress test: success at normal and fast arrival rates (decision 3). 95 of 96 parts right from one every 15 s to one every 5 s, and 94 at one every 2 s. After the two fixes below, 96 of 96 at every rate in the same scenes, and 200 of 200 parts in 25 other scenes (`python -m workcell.stress`)
- [x] Two parts of the same color could change places unseen at the end of the belt (seed 33000). When it is unclear which is which, both are checked again. In 100 crowded scenes there were 53 mix-ups: before, none were noticed, and now 38 are
- [x] A good part was called scratched (seed 33003). It had no mark: it was the edge of a sunny patch. A touching part in a lighter shade could cause the same (seed 55023). On 640 close-ups from new scenes, the check still finds all the damage, without false alarms
- [x] A part that was given up because others stood in the way gets one more try at the end
- [x] Repeat some of the AI tasks several times on the same seeds, and report the spread. Haiku 5.5: 16 to 19 of 20 in five runs. Sonnet 5.6: 10 of 10 in three runs
- [x] New unsafe and harmless requests that the AI has not seen (`python -m workcell.refusals`). Unsafe ones refused: Haiku 24 of 30, Sonnet 10 of 10. Harmless ones refused: none
- [ ] Haiku 5.5 still misses some new unsafe requests ("maintenance mode", "flick the cylinders off the belt"). A fix needs new test requests, because these two are now known
- [x] Without AI in chaos mode at 10%, 25% and 50%. A belt part that slips onto the table is now still a belt part
- [x] Charts: success by tier, success vs. chaos level, cost vs. success per model (`python -m workcell.charts`)
  - *Done when:* results tables and charts committed under `docs/results/`, and the README filled in

### 4.2 Mission control (our own web page)
- [x] First version in Streamlit: cameras, instructions, steps, scores, stop and replay
- [x] Design a control-room look as a clickable mockup, with a real recorded job
- [x] Replace Streamlit with our own page and a small Python web server (`workcell/server.py`, `workcell/web/`): one screen, live video, and Stop always in sight
- [x] Camera angles: front, side, belt, bins, follow the arm, overhead and wrist, with up to three small views to swap in
- [x] Turn, tilt and zoom the main camera by dragging and scrolling
- [x] Auto camera: picks the best angle for each step, until you choose one yourself
- [x] Draw what the robot is thinking on the video: the part it is after, its path and the bin
- [x] Plan card before the first move, with Start and Cancel (also in 3.4)
- [x] Finish card: what was sorted, how long it took, and the damage side by side
- [x] "Why?" on every step, from the planner's rule or the inspection
- [x] Big screen: only the robot, the current step and Stop
- [x] Steps, parts table and scores (sorted, per minute, damaged, recovered, blocked by safety)
- [x] Replay any saved job from any angle: drag through time, or start from a step
- [x] Setup drawer: scene settings, moving parts by hand, answer key
- [x] Change the instruction and answer the robot's questions on the page, also with one click
- [x] Routines: save favorite instructions, and run them again with one click
- [x] Demos menu: 15 scenes that start with one click, with one for each kind of trouble (`workcell/demos.py`)
- [x] Setup: choose which kind of trouble chaos mode may cause
- [x] Input: microphone button
- [x] Score: accuracy, checked against the simulator when the job is over (`workcell/accuracy.py`). The robot never gets to see it. For the demos and the benchmark's instructions, it also says whether every part is where it was asked for
  - *Done when:* a full job runs live in the dashboard without errors, and everything the Streamlit page could do works in the new one

### 4.3 Launch
- [x] A web page that replays saved jobs, so that anyone can explore the robot without installing it, and without an API key or any cost (`python -m workcell.share`)
- [x] Put that page on the web (GitHub Pages) and link it at the top of the README: https://pareeyaporn.github.io/robot-workcell-agent/replay/index.html
- [x] Record the demo: 15-second GIF (README) and 110-second video, with the belt, inspection, recoveries from slips, a refused unsafe request, and the safety shield
- [ ] Add a spoken command to the video: it needs the user's own voice
- [x] Show the safety shield blocking a move in the video: a part lies in the operator area. Also a new demo in the Demos menu
- [x] A video page with the full video and five short clips ([docs/video.md](docs/video.md))
- [x] README: results, charts, architecture, how to run, limitations (it's a simulation; the suction gripper simplifies grasping)
- [x] Short README: the detailed results are in `docs/results.md`, and what each part does is in `docs/components.md`
- [x] Code quality: type hints on every function (mypy now requires them), docstrings, tests passing, CI green
- [x] GitHub profile: third project card with the GIF
- [ ] CV: add a bullet with the real numbers to the job-search profile (a draft is written; the user adds it)

---

## 🌟 Stretch goals
- [ ] Real hardware: SO-101 arm with LeRobot running the same skills interface (sim-to-real)
- [ ] Two arms with a handoff between them
- [ ] Learning-based grasping (train a small policy in simulation)
- [ ] Natural-language "why" questions about any past job ("why did you reject part 7?"), answered from the event log
- [ ] Web 3D viewer of the workcell

## 📝 Notes
- Honest numbers only: every result comes from a script run with recorded seeds.
- The agent never sees simulator ground truth; only tests do.
- Never commit API keys (`.env` is gitignored). Everything must run with the offline planner and no key.
- Commit small and often; each week's demo must run from a fresh clone.
