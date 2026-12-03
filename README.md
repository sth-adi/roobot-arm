# Key-fetcher robot arm (UWE GDIP)

The user asks for a key; the AI only **chooses an action from a fixed menu**; our code does all the motion maths and safety from stored box coordinates, then hands each step to Sam's low-level program (`sam_arm.exe`), which drives the arm board.

## Run it (Windows)

| Double-click | What it does |
|---|---|
| `Start Training (real arm).bat` | Training on the real arm: the controller's sticks move it through Sam's exe; switch on **Training** on the user page, drive to a spot, press *Save here*. Arm must start at home |
| `Start Training.bat` | Practice with a virtual arm (nothing real moves) |
| `Start UI and AI Monitor (real exe).bat` | Asks for the COM port, runs everything with Sam's real exe and opens the user page (:8000) |
| `Start UI and AI Monitor (fake exe).bat` | Same, with a stand-in exe (no arm needed) |
| `Update and Start.bat` | Pulls the latest code from GitHub, then starts |

By hand: `python launch.py [--controller | --train --exe tools\sam\sam_arm.exe --exe-port COM5 --exe-baud 115200 | --fake-exe]`. Needs Python plus `pip install -r requirements.txt` (pygame for the controller window). Put `GROQ_API_KEY` in `.env` to use the Groq model; without it the keyword fallback is used.

## What is where

* `index.html` + `server.py` (port 8000): the **user page** and the arm's front door `/arm/...` (`request`, `job`, `state`, `stop`, `boxes`, `teach`, `led`). **Training** switch at the top: save key positions with the controller, rename saved locations.
* `dashboard/`: `interface.py` front door, `assistant.py`/`agent.py` the AI prompts and fallback, `routes.py` route generator, `jobs.py` job runner and recovery, `trainer.py` training mode (sticks move the arm), `boxes.py` saved coordinates, `planner.py` safety checks, `lowlevel.py` `ExeSender` (one exe run per step, stdin interface), `contract.py` message shapes.
* `controller_client.py`, `controller_gui.py`: Xbox controller (and its pygame window) used in training mode to move the arm and save points.
* `tools/sam/`: Sam's exe and notes. `tools/fake_sam_exe.py`: stand-in with the same stdin interface.
* `firmware/sam/`: Sam's firmware and backend source (reference; `sim/test_planner.py` checks our planner against his kinematics).
* `sim/`: tests (`python -m pytest -q sim`).
* `docs/LED_INTEGRATION.md`: how Theo's Raspberry Pi reads the status lamps (`GET /arm/led`).

## Notes

* Sam's exe says "done" when servos are *commanded*, not when they arrive, and the arm cannot report its position, so the start point must match where the arm really is (home).
* Saved box positions are demo values until taught on the real arm.
