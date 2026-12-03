# Key-fetcher robot arm (UWE GDIP)

A customer asks for a key at the car-hire desk. The AI only **picks one action from a fixed menu**; our code validates it, does all the motion maths and safety checks from the stored box coordinates, and hands each step to Sam's low-level program (`sam_arm.exe`), which drives the arm board.

## Run it (Windows, double-click)

| File | What it does |
|---|---|
| `Update and Start.bat` | Pulls the latest `rarm-core` from GitHub, then starts the app (practice mode, virtual arm) |
| `Start UI and AI Monitor (real exe).bat` | Asks for the COM port and drives the real arm through `src\low_level\sam_exe\sam_arm.exe` |
| `Start UI and AI Monitor (fake exe).bat` | Same with a stand-in exe, nothing real moves |

Then open **http://127.0.0.1:8000**. By hand: `python launch.py [--exe PATH --exe-port COM5 | --fake-exe] [--controller]`. Needs Python and `pip install -r requirements.txt` (pygame, only for the optional controller window). Put `GROQ_API_KEY` in `.env` for the Groq model; without it a keyword fallback chooses the action.

## Using it

* **Normal use:** *Request key* / *Return key* / *Send arm to home* / *Stop*, or type a request ("get the blue golf", "move to x 100 y 250 z 80"). Typed requests are confirmed before the arm moves; Stop is never delayed.
* **Training** (switch at the top of the page): the page reads the game pad, its sticks move the arm (left stick across and forward/back, right stick up/down and tool angle, B home), and *Save here* stores Box 1, 2, 3, the tray or Home. With the exe the **real arm** follows the pad, so start from home and keep clear; without it a virtual arm follows. You can also fix where a key is, edit key labels and preview a route.
* If a move fails or is stopped part way, nothing moves until you press *Recover* or *It's at home*.

## What is where (one folder per block of the SysML model)

| Path | Block |
|---|---|
| `src/user_interface/` | `index.html` page, `server.py` (port 8000: `/arm/request`, `job`, `state`, `stop`, `boxes`, `teach`, `training`, `led`, `link`) |
| `src/ai/` | `assistant.py` + `agent.py` + `briefing.py` the AI and its keyword fallback, `preflight.py` scope and stop checks |
| `src/high_level_logic/` | `interface.py` front door, `contract.py` message shapes, `routes.py` route generator, `planner.py` safety checks, `jobs.py` job runner and recovery, `trainer.py` training, `virtual.py` pretend arm |
| `src/key_database/` | `boxes.py` saved coordinates (stored in `.boxes.json`) |
| `src/low_level/` | `lowlevel.py` `ExeSender`, `sam_exe/` Sam's exe, `firmware/sam/` his source (reference), `fake_sam_exe.py` stand-in with the same stdin interface |
| `src/controller/` | Optional pygame controller window (the page can read the pad itself) |
| `tests/` | `python -m pytest -q tests` |
| `docs/` | SysML diagram, `AI_ROLE.md` what the AI may decide, `LED_INTEGRATION.md` how Theo's Raspberry Pi reads the lamps (`GET /arm/led`) |

## Notes

* Sam's exe says "done" when servos are *commanded*, not when they arrive, and the arm cannot report its position, so the start point must match where the arm really is (home).
* Saved box positions are demo values until taught on the real arm.
