"""The Groq settings shared by the AI layer (assistant.py): the key (environment or .env), the model order, and a plain reason when a call fails."""
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
try:
    from preflight import SCOPE  # noqa: F401  (assistant.py reads AG.SCOPE)
except ImportError:                                    # imported as dashboard.agent
    from dashboard.preflight import SCOPE  # noqa: F401
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
FALLBACK_MODELS = ["openai/gpt-oss-120b", "llama-3.1-8b-instant"]   # cheapest first (Groq list prices); tried in turn when Groq says model_not_found (a project can have models switched off)
_good_model = [None]                                                                      # the model that last worked, tried first next time


def api_key():
    k = os.environ.get("GROQ_API_KEY", "").strip()
    if k:
        return k
    try:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*GROQ_API_KEY\s*=\s*(.*)", line)
            if m:
                return m.group(1).strip().strip('"\'')
    except OSError:
        pass
    return ""








def _why(e):
    import urllib.error
    if isinstance(e, urllib.error.HTTPError):
        try:
            body = e.read().decode("utf-8", "replace")[:160]
        except Exception:
            body = ""
        return "Groq answered HTTP %s %s" % (e.code, body)
    return "%s: %s" % (type(e).__name__, str(e)[:160])


