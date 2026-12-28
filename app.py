import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, render_template, request, jsonify, Response
from markupsafe import escape

app = Flask(__name__)

# ---- Usage logging ----------------------------------------------------------
# Every chat that passes through the /chat proxy is appended to a JSON-lines file
# so you can see whether (and how) visitors are using the bot. View it at
# /admin/chats?key=YOUR_ADMIN_PASSWORD (set ADMIN_PASSWORD in the environment).
# Note: on hosts with an ephemeral filesystem (e.g. free Render), this log resets
# when the app restarts/redeploys — fine for a demo, not a permanent record.
DATA_DIR = Path(__file__).parent / "data"
CHAT_LOG = DATA_DIR / "chat_log.jsonl"
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
_log_lock = threading.Lock()


def _client_ip() -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    return fwd.split(",")[0].strip() if fwd else (request.remote_addr or "?")


def _log_chat(message: str, answer: str, ok: bool, channel: str = "web") -> None:
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ip": _client_ip(),
        "channel": channel,   # "web" for the site widget, "missed-call-sms" for the simulator
        "message": message,
        "answer": answer,
        "ok": ok,
    }
    try:
        DATA_DIR.mkdir(exist_ok=True)
        with _log_lock, CHAT_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass  # logging must never break the chat

# Optional password gate — set SITE_PASSWORD in the host's environment and the
# whole site asks for a password (any username works). Leave it unset for open
# access. This is how you keep the demo link to just your client.
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")


@app.before_request
def _require_password():
    if not SITE_PASSWORD:
        return  # open access
    auth = request.authorization
    if not auth or auth.password != SITE_PASSWORD:
        return Response(
            "Please sign in to view this demo.", 401,
            {"WWW-Authenticate": 'Basic realm="Willowbrook Demo"'},
        )

HOTEL_NAME = "The Willowbrook Inn"
HOTEL_TAGLINE = "A boutique stay in the heart of the Cotswolds"
# Contact details shown in the footer and in the chat's error messages. Keep
# them in step with the chatbot's knowledge base (hotel_agent/docs/willowbrook).
HOTEL_CONTACT = {
    "address": "18 Willow Lane, Bourton-on-the-Water, Gloucestershire, GL54 2AA",
    "phone": "+44 20 7946 0958",
    "email": "hello@willowbrookinn.example",
}

# Third-party integrations, read from the environment so no account IDs are
# hard-coded into the repo. Drop in the values and the widgets activate; leave
# them blank and the page shows a labelled placeholder instead.
#
# Chat widget -> our own AI chatbot service (free, runs locally via Ollama).
# The chatbot backend lives in ../chatbot and answers from this hotel's
# documents. Point CHATBOT_API_URL at wherever that service runs, and
# CHATBOT_HOTEL_ID at this hotel's knowledge base (ingested as "willowbrook").
#   CHATBOT_API_URL   full URL of the chatbot /chat endpoint
#   CHATBOT_HOTEL_ID  which hotel's documents to use
#
# Booking calendar + enquiry form -> GoHighLevel (GHL)
#   GHL_CALENDAR_ID       Calendars -> the calendar you want to embed
#   GHL_FORM_ID           Sites -> Forms -> the enquiry form you want to embed
# The widget now calls THIS app's own /chat route (same origin), which proxies
# to the hosted Hugging Face Gradio Space below. So nothing needs to run
# locally except this website — the chatbot lives on Hugging Face.
CHATBOT_HF_SPACE = os.environ.get("CHATBOT_HF_SPACE", "karthi78/hotel-agent")

CHATBOT = {
    "api_url": os.environ.get("CHATBOT_API_URL", "/chat"),
    "hotel_id": os.environ.get("CHATBOT_HOTEL_ID", "willowbrook"),
    # Profile picture shown in the chat header and next to the assistant's
    # replies. Defaults to the site's hero image.
    "avatar_url": os.environ.get("CHATBOT_AVATAR_URL", "/static/img/hero.jpg"),
}

GHL = {
    "calendar_id": os.environ.get("GHL_CALENDAR_ID", ""),
    "form_id": os.environ.get("GHL_FORM_ID", ""),
}


# Cache-busting for the stylesheet: the file's modification time goes on the
# <link> URL, so browsers fetch the new CSS after every deploy.
_STYLE_PATH = Path(__file__).parent / "static" / "css" / "style.css"
CSS_VERSION = int(_STYLE_PATH.stat().st_mtime) if _STYLE_PATH.exists() else 0


@app.context_processor
def inject_integrations():
    # Makes `chatbot`, `ghl`, `contact` and `css_version` available to every template, including base.html.
    return {"chatbot": CHATBOT, "ghl": GHL, "contact": HOTEL_CONTACT, "css_version": CSS_VERSION}


# ---- Chatbot proxy -> Hugging Face Gradio Space -----------------------------
# Connects once, lazily (so startup stays fast and works offline until first
# use). The Space may take ~20-30s to wake from sleep on the first request.
#
# The Space remembers each session's conversation (that is how the bot follows a
# multi-message booking enquiry). If every visitor used the same session they
# would all be in ONE conversation, and the bot could repeat one guest's name or
# contact details to another. So each visitor's chat gets its own session id,
# sent by the widget as `conversation_id`.
_hf_client = None
_hf_lock = threading.Lock()
_VALID_CONVERSATION_ID = re.compile(r"^[A-Za-z0-9-]{16,64}$")


def _ask_chatbot(message: str, conversation_id: str) -> str:
    global _hf_client
    # One call at a time: the session id is set on the shared client just
    # before the call, so two overlapping calls must not swap it mid-request.
    with _hf_lock:
        if _hf_client is None:
            from gradio_client import Client
            _hf_client = Client(CHATBOT_HF_SPACE)
        _hf_client.session_hash = conversation_id
        return _hf_client.predict(message, api_name="/chat")


@app.route("/chat", methods=["POST"])
def chat():
    """The widget posts {message, conversation_id, ...}; we forward to the HF
    Space and return {answer, sources} so the front-end stays simple."""
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    if not message:
        return jsonify({"answer": "Please type a question.", "sources": []}), 400
    conversation_id = str(data.get("conversation_id") or "")
    if not _VALID_CONVERSATION_ID.match(conversation_id):
        # No usable id (e.g. an old cached page): answer without memory rather
        # than drop this visitor into somebody else's conversation.
        conversation_id = uuid.uuid4().hex
    channel = str(data.get("channel") or "web")[:30]
    try:
        answer = _ask_chatbot(message, conversation_id)
    except Exception:
        _log_chat(message, "(connection error)", ok=False, channel=channel)
        return jsonify({
            "answer": "Sorry, I had trouble connecting. Please try again, "
                      f"or call us on {HOTEL_CONTACT['phone']}.",
            "sources": [],
        }), 502
    _log_chat(message, answer, ok=True, channel=channel)
    return jsonify({"answer": answer, "sources": []})


@app.route("/admin/chats")
def admin_chats():
    """Password-protected usage dashboard. Open /admin/chats?key=ADMIN_PASSWORD."""
    if not ADMIN_PASSWORD or request.args.get("key") != ADMIN_PASSWORD:
        return Response(
            "Not authorised. Set ADMIN_PASSWORD in the environment, then open "
            "/admin/chats?key=YOUR_ADMIN_PASSWORD",
            403,
        )

    entries = []
    if CHAT_LOG.exists():
        with CHAT_LOG.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except Exception:
                        pass

    total = len(entries)
    visitors = len({e.get("ip") for e in entries})
    first = entries[0]["ts"] if entries else "—"
    last = entries[-1]["ts"] if entries else "—"
    rows = "".join(
        f"<tr><td>{escape(e.get('ts',''))}</td><td>{escape(e.get('ip',''))}</td>"
        f"<td>{'missed-call text' if e.get('channel') == 'missed-call-sms' else 'website chat'}</td>"
        f"<td>{escape(e.get('message',''))}</td><td>{escape(e.get('answer',''))}</td></tr>"
        for e in reversed(entries[-300:])
    ) or "<tr><td colspan='5' style='text-align:center;padding:24px'>No chats yet.</td></tr>"

    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chatbot usage</title>
<style>
  body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f6f3ec;color:#2b241a}}
  header{{background:linear-gradient(135deg,#7d6a47,#5c4d33);color:#fff;padding:18px 20px}}
  h1{{margin:0;font-size:1.2rem}}
  .cards{{display:flex;gap:14px;flex-wrap:wrap;padding:18px 20px}}
  .card{{background:#fff;border:1px solid #ece6da;border-radius:12px;padding:14px 18px;min-width:120px}}
  .card .n{{font-size:1.6rem;font-weight:700}}
  .card .l{{font-size:.78rem;color:#8a7f6a;text-transform:uppercase;letter-spacing:.04em}}
  table{{width:calc(100% - 40px);margin:0 20px 40px;border-collapse:collapse;background:#fff;border:1px solid #ece6da;border-radius:12px;overflow:hidden}}
  th,td{{text-align:left;padding:9px 12px;border-bottom:1px solid #f0ebe0;font-size:.86rem;vertical-align:top}}
  th{{background:#efe9dd;position:sticky;top:0}}
  td:nth-child(3){{max-width:260px}} td:nth-child(4){{max-width:420px;color:#4a4032}}
</style></head><body>
<header><h1>The Willowbrook Inn — chatbot usage</h1></header>
<div class="cards">
  <div class="card"><div class="n">{total}</div><div class="l">Messages</div></div>
  <div class="card"><div class="n">{visitors}</div><div class="l">Visitors (by IP)</div></div>
  <div class="card"><div class="n" style="font-size:.95rem">{escape(first)}</div><div class="l">First (UTC)</div></div>
  <div class="card"><div class="n" style="font-size:.95rem">{escape(last)}</div><div class="l">Latest (UTC)</div></div>
</div>
<table><thead><tr><th>Time (UTC)</th><th>Visitor</th><th>Channel</th><th>Question</th><th>Answer</th></tr></thead>
<tbody>{rows}</tbody></table>
</body></html>"""


@app.route("/")
def home():
    return render_template("index.html", hotel_name=HOTEL_NAME, tagline=HOTEL_TAGLINE)


@app.route("/whatsapp")
def whatsapp():
    return render_template("whatsapp.html", hotel_name=HOTEL_NAME)


@app.route("/inbox")
def inbox():
    return render_template("inbox.html", hotel_name=HOTEL_NAME)


@app.route("/missed-call")
def missed_call():
    return render_template("missed_call.html", hotel_name=HOTEL_NAME)


if __name__ == "__main__":
    # debug stays OFF unless you explicitly set FLASK_DEBUG=1 locally. Never run
    # with debug on in public hosting — it exposes an interactive code console.
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
