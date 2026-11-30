# Status lamps (for Theo)

The laptop already knows what the arm is doing. The Raspberry Pi only has to ask it and switch three GPIO pins.

**Ask:** `GET http://<laptop-ip>:8000/arm/led` about twice a second. It never returns 404.

```json
{"led": "moving", "lamps": {"ready": false, "working": true, "error": false},
 "status": "running", "step": 3, "of": 8, "message": "Moving to box 2"}
```

| `led` word | lamp | meaning |
|---|---|---|
| `idle`, `done`, `stopped` | ready | nothing running / finished / stopped on purpose |
| `waiting`, `moving` | working | queued, or the arm is moving |
| `error`, `attention` | error | a move failed, or a person has to do something (`message` says what) |

**If the laptop cannot be reached** (timeout, connection refused, bad JSON), show **error** on the Pi side too: it means the control software is down.

Minimal Pi code (gpiozero + requests):

```python
import time, requests
from gpiozero import LED
lamps = {"ready": LED(2), "working": LED(4), "error": LED(5)}   # same pins as the Arduino version
URL = "http://LAPTOP-IP:8000/arm/led"
while True:
    try:
        want = requests.get(URL, timeout=1).json()["lamps"]
    except Exception:
        want = {"ready": False, "working": False, "error": True}
    for name, led in lamps.items():
        led.on() if want[name] else led.off()
    time.sleep(0.5)
```

Setup on the laptop: the Pi must be on the same network, and Windows Firewall must allow inbound TCP 8000.


## When the arm needs a person to check it

If a move fails or is stopped part way, the arm's real position is unknown (the board gives no position feedback). The computer then refuses to move
the arm until someone presses **Recover** (lift and go home) or **It's at home** on the page. While that is waiting, `/arm/led` reports
`"led": "attention"`, the **error** lamp is on, and `"needs_check": true`.
