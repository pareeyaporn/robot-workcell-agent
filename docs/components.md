# 🔩 What each part does

All of this is built and works in simulation. For how the parts fit together, see the [architecture](../README.md#%EF%B8%8F-architecture).

- **Workcell simulation (MuJoCo):** a 7-joint robot arm (Franka Panda model from MuJoCo Menagerie) with a suction gripper, a conveyor belt, three bins (A, B, Reject), and randomly generated parts in three colors and two shapes. Some parts carry visible defects (scratches, chips, cracks). Three cameras: overhead, wrist, and a cinematic front view.
- **Skills:** robot code the agent can call. Each returns success or a specific error, such as `nothing_there` or `too_late`.
  - `pick(x, y, speed)` → approach, touch gently, suction, lift, verify; meets moving parts further along the belt at belt speed
  - `place(bin)` → move, lower, release, verify the part landed in the bin
  - `home()` → fold the arm out of the overhead camera's view
  - `look()` → parts on the table and belt, with id, color, shape, position, speed
  - `pick_part(id)` → pick a part that `look` found, wherever it has moved to since. The wrist camera checks that it is under the cup before touching
  - `inspect(part_id)` → wrist-camera close-up and a defect verdict with confidence
  - `put_back()` → put a held part on a free spot on the table, when a job stops early. The planner cannot call it
  - `report(summary)`, and `skip` and `wait` for the planner
- **Motion:** damped-least-squares inverse kinematics, smooth trajectories, and grasp timing that predicts where a moving part will be. The arm's measured acceleration and torque stay within the real Panda's limits.
- **Perception, two stages:** (1) OpenCV color and shape detection on the overhead image, converted to table coordinates through the camera model, with tracking that keeps ids and measures belt speed; (2) a simple image check, or a vision-language model, reviews wrist-camera close-ups and returns `{defect, type, confidence}`. The agent works only from what the cameras see.
- **Planner agent:**
  - an offline rule-based planner for common instructions, which needs no API key. It says so when it does not understand, and does not guess.
  - an LLM with tool calling, using the same tools. The belt keeps moving while it thinks.
  - a job memory (what's done, what's left, and a count of the parts in each bin) and an event log of every step
- **Safety shield:** checks every motion before the arm moves, and refuses unsafe ones with a reason.
  - joint limits, speed, workspace bounds, table clearance, and no low sideways motion except along the belt
  - follows each planned path in a copy of the simulation first, and refuses it if the arm would hit a bin, the belt, the table or itself, or if a held part would hit a bin's wall. It does not know where loose parts are
  - an operator area, marked with yellow tape, that the arm never crosses at any height
  - joint acceleration, also when it stops early: a Stop now brakes as hard as the real arm may, not harder, so it can take up to 0.2 s
  - at most 200 actions in one job
- **Chaos mode:** at every pick, each kind of trouble can strike seconds later, with a chance you set. The log and the dashboard show it to people; the robot is never told and has to find out for itself.
  - a part slips off the cup: the robot feels it at once, stops, and looks for the part. If it fell into a wrong bin, it says so: it cannot pick from bins
  - a part is knocked off the table: it reports the part as lost
  - a bin's lid closes: the wrist camera sees it, and the robot waits while holding the part
  - the overhead picture is blurred or noisy: it takes the picture again
  - the overhead camera is bumped: it works out the new position from five yellow dots on the table
  - the belt changes speed: it measures the speed at every look
- **Mission control:** our own web page with a small Python server, which only your computer can reach
  - type an instruction, see the plan, and nothing moves until you press Start. The AI shows its plan if you ask, for about half a cent, and then keeps to it
  - live video from seven angles. Drag to turn, scroll to zoom, or let it choose the best angle for each step
  - what the robot is thinking, drawn on the video: the part it is after, its path and the bin
  - every step with its reason, damage close-ups, the parts table, scores, and a big-screen view
  - a Stop that works at any moment, also while the AI is thinking. The arm comes to rest along its checked path and keeps hold of a part it carries
  - replay of any saved job, from any angle and any moment
  - change your mind during a job ("actually, put those in B"). The robot keeps what it knows and plans again
  - it asks one short question when a request is unclear and a wrong guess would matter, with the likely answers as buttons
  - if the AI stops answering, or your credit runs out, the robot puts down what it holds, says why in plain words, and offers to finish with the free planner
  - routines: save an instruction and run it again with one click
  - demos: 15 ready-made scenes that start with one click, from sorting damaged parts to each kind of trouble in chaos mode. Only the one that uses the AI costs money, and it shows its price first
  - voice: press Talk (or the V key), speak, and press again or Enter when done. It shows what it heard, with every correction it made, and nothing moves or changes until you agree. It works for new instructions, changes and answers, and it speaks its questions and results. The speech becomes text on your computer and is not saved
  - accuracy: when the job is over, it is checked against the simulator. The robot never sees the answer

- **Shareable replay page:** `python -m workcell.share` turns saved jobs into a folder of plain files that opens in any browser: no install, server or API key.
