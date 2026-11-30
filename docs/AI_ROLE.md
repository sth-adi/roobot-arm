# What the AI decides, and what code decides

The brief (section 4) asks for an AI assistant that is part of the solution and acts as decision-making support. This is where the line is.

**The AI decides** (from a written briefing, `dashboard/briefing.py`: the desk, the key types, five rules R1-R5, the standards the team has listed):
1. What the person means: free text, a car or colour instead of a key number, several things in one request (a plan of up to 4 steps).
2. How carefully to handle each key: `care` = `normal` or `gentle`, and which rule (R1-R5) decided it. Gentle slows the whole route to 60%.
3. What to do after a minor fault, from a short menu (retry, lift, go home, release, ask a person, stop) - only for faults where the arm's position is still known.

**Code decides** (the AI never writes a coordinate, angle or path, and never sees a customer name or registration):
- All motion maths, reach, no-go checks and limits.
- A fragile key is always gentle (rule R2), whatever the AI says. An unknown rule is dropped. Careful/slow words from the person are honoured (R4).
- Stop, and every fault where the real position is unknown: no AI, nothing moves until a person checks (Recover / It's at home).
- Customer names and registrations are matched on the laptop and replaced by "(key N)" before the AI service is called (requirement AI-08).

**Evidence:** `GET /arm/ailog` lists every AI decision: the request as the AI saw it, model, latency, the choice (key, care, rule, plan), and anything code changed. Use it for the design and V&V sections.

The key types and rules in `briefing.py` are placeholders for the team to agree with the staff acting as the user.
