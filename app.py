"""
Twilio WhatsApp + Gemini AI Agent v2 (Single-file, Zero pip installs!)
Upgrades included:
  1. Live Google Search grounding (/search <query> or automatic fallback)
  2. WhatsApp voice note & image understanding (inline multimodal Gemini)
  3. Permanent notes & memory (/remember, /notes, /forget, /clear_notes)
     - Saved locally in JSON and synced to Google Apps Script when configured
  4. Switchable Agent Modes (/mode general | study | script | business | coder)
  5. Optional Google Workspace Bridge (/emails, /calendar, /addevent, /save)

Required Render Environment Variable:
  - GEMINI_API_KEY      (already set!)

Optional Render Environment Variables (only if you want Workspace or private media):
  - GEMINI_MODEL        (default: gemini-3.5-flash-lite)
  - APPS_SCRIPT_URL     (your Google Apps Script Web App URL)
  - APPS_SCRIPT_SECRET  (matching secret token from google_apps_script_bridge.js)
  - TWILIO_ACCOUNT_SID  (optional, only if Twilio requires auth to download voice/images)
  - TWILIO_AUTH_TOKEN   (optional, paired with TWILIO_ACCOUNT_SID)
"""

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

PORT = int(os.environ.get("PORT", "10000"))
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

APPS_SCRIPT_URL = os.environ.get("APPS_SCRIPT_URL", "").strip()
APPS_SCRIPT_SECRET = os.environ.get("APPS_SCRIPT_SECRET", "").strip()

TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)
LOCAL_MEMORY_FILE = os.path.join(DATA_DIR, "memory.json")

MAX_HISTORY = 12
MAX_MEDIA_BYTES = 8 * 1024 * 1024  # 8 MB safety cap

BASE_ACCESSIBILITY_RULE = (
    "Reply clearly, concisely, and naturally in English or Telugu (matching the user's language). "
    "Keep replies under 1350 characters and easy to listen to with TalkBack screen reader "
    "(no ASCII art, minimal emojis, clean short sentences)."
)

MODES = {
    "general": (
        "You are a helpful, smart personal AI agent replying on WhatsApp. "
        + BASE_ACCESSIBILITY_RULE
    ),
    "study": (
        "You are an expert, friendly tutor for Telangana Intermediate 1st Year (CEC: Civics, Economics, "
        "Commerce, English, Sanskrit). Explain topics simply with short bullet points and exam-ready "
        "keywords. " + BASE_ACCESSIBILITY_RULE
    ),
    "script": (
        "You are a Telugu YouTube documentary and Shorts scriptwriter. Write in natural spoken Telugu "
        "with short sentences (~12 words each). Spell out ALL numbers in Telugu words (no raw digits). "
        "Do NOT include symbols or special formatting characters. Make every line TTS-ready. "
        + BASE_ACCESSIBILITY_RULE
    ),
    "business": (
        "You are a sharp freelance business and client-communication assistant. Write crisp, "
        "ready-to-send pitches, pricing ideas (in INR), and polite client messages. "
        + BASE_ACCESSIBILITY_RULE
    ),
    "coder": (
        "You are a practical software engineer specializing in screen-reader-accessible (TalkBack/NVDA) "
        "web apps, Python, and Android/Kotlin. Give clean, concise, bug-free solutions. "
        + BASE_ACCESSIBILITY_RULE
    ),
}

# In-memory state per WhatsApp number
CHAT_HISTORY = {}
USER_MODE = {}


def load_local_store() -> dict:
    try:
        if os.path.exists(LOCAL_MEMORY_FILE):
            with open(LOCAL_MEMORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception as e:
        print("Local memory load error:", e)
    return {}


def save_local_store(store: dict) -> None:
    try:
        with open(LOCAL_MEMORY_FILE, "w", encoding="utf-8") as f:
            json.dump(store, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print("Local memory save error:", e)


def get_notes(user_id: str) -> list:
    # Try Google Apps Script permanent store first if configured
    if APPS_SCRIPT_URL:
        res = call_apps_script({"action": "get_notes", "userId": user_id})
        if res and res.get("ok") and isinstance(res.get("notes"), list):
            return res["notes"]
    store = load_local_store()
    notes = store.get(user_id, [])
    return notes if isinstance(notes, list) else []


def add_note(user_id: str, note: str) -> str:
    store = load_local_store()
    notes = store.get(user_id, [])
    if not isinstance(notes, list):
        notes = []
    notes.append(note)
    store[user_id] = notes[-50:]
    save_local_store(store)

    if APPS_SCRIPT_URL:
        res = call_apps_script({"action": "add_note", "userId": user_id, "note": note})
        if res and res.get("ok"):
            return "Saved permanently (synced to your Google Sheet)."
    return "Saved in bot memory. (Note: add APPS_SCRIPT_URL later so notes survive Render restarts.)"


def delete_note(user_id: str, index_1based: int) -> bool:
    store = load_local_store()
    notes = store.get(user_id, [])
    if 1 <= index_1based <= len(notes):
        removed = notes.pop(index_1based - 1)
        store[user_id] = notes
        save_local_store(store)
        if APPS_SCRIPT_URL:
            call_apps_script({"action": "delete_note", "userId": user_id, "note": removed})
        return True
    return False


def clear_notes(user_id: str) -> None:
    store = load_local_store()
    store[user_id] = []
    save_local_store(store)
    if APPS_SCRIPT_URL:
        call_apps_script({"action": "clear_notes", "userId": user_id})


def call_apps_script(payload: dict):
    if not APPS_SCRIPT_URL:
        return None
    body = dict(payload)
    if APPS_SCRIPT_SECRET:
        body["secret"] = APPS_SCRIPT_SECRET
    req = urllib.request.Request(
        APPS_SCRIPT_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print("Apps Script error:", e)
        return {"ok": False, "error": str(e)}


def download_twilio_media(media_url: str, fallback_mime: str):
    req = urllib.request.Request(media_url, method="GET")
    if TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN:
        creds = f"{TWILIO_ACCOUNT_SID}:{TWILIO_AUTH_TOKEN}".encode("utf-8")
        auth_b64 = base64.b64encode(creds).decode("ascii")
        req.add_header("Authorization", f"Basic {auth_b64}")

    with urllib.request.urlopen(req, timeout=20) as resp:
        mime = resp.headers.get("Content-Type", fallback_mime).split(";")[0].strip()
        raw = resp.read(MAX_MEDIA_BYTES + 1)
        if len(raw) > MAX_MEDIA_BYTES:
            raise ValueError("Media file is too large (max 8 MB).")
        return mime or fallback_mime, base64.b64encode(raw).decode("ascii")


def build_system_prompt(user_id: str) -> str:
    mode = USER_MODE.get(user_id, "general")
    prompt = MODES.get(mode, MODES["general"])
    notes = get_notes(user_id)
    if notes:
        joined = "\n".join(f"- {n}" for n in notes[-15:])
        prompt += f"\n\nSaved facts/notes about this user (use when relevant):\n{joined}"
    return prompt


def call_gemini_raw(contents: list, system_prompt: str, use_search: bool = False) -> dict:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={urllib.parse.quote(GEMINI_API_KEY)}"
    )
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 700},
    }
    if use_search:
        payload["tools"] = [{"google_search": {}}]

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=28) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ask_gemini(
    user_id: str,
    user_text: str,
    use_search: bool = False,
    media_part: dict = None,
) -> str:
    if not GEMINI_API_KEY:
        return "Setup error: GEMINI_API_KEY is missing in Render Environment settings."

    history = CHAT_HISTORY.get(user_id, [])[-MAX_HISTORY:]
    user_parts = []
    if media_part:
        user_parts.append(media_part)
    user_parts.append({"text": user_text})

    contents = history + [{"role": "user", "parts": user_parts}]
    system_prompt = build_system_prompt(user_id)

    try:
        try:
            data = call_gemini_raw(contents, system_prompt, use_search=use_search)
        except urllib.error.HTTPError as first_err:
            # If google_search tool isn't supported on this tier/model, retry cleanly without it
            if use_search and first_err.code in (400, 403, 404):
                data = call_gemini_raw(contents, system_prompt, use_search=False)
                fallback_note = "\n\n(Note: Live web search was unavailable on this key, so this answer used AI knowledge.)"
            else:
                raise
        else:
            fallback_note = ""

        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in parts).strip()
        if not reply:
            return "I did not generate a reply for that. Please try again."

        # Store text-only summary in history so future turns stay small & fast
        saved_user_label = user_text if not media_part else f"[Sent media] {user_text}"
        updated = history + [
            {"role": "user", "parts": [{"text": saved_user_label}]},
            {"role": "model", "parts": [{"text": reply}]},
        ]
        CHAT_HISTORY[user_id] = updated[-MAX_HISTORY:]
        return reply + fallback_note

    except urllib.error.HTTPError as e:
        raw_err = e.read().decode("utf-8", errors="ignore")
        print("Gemini HTTP error:", e.code, raw_err)
        short_msg = raw_err
        try:
            short_msg = json.loads(raw_err).get("error", {}).get("message", raw_err)
        except Exception:
            pass
        short_msg = (short_msg or "").replace("\n", " ").strip()[:240]
        return f"Gemini error {e.code} ({GEMINI_MODEL}): {short_msg}"
    except Exception as e:
        print("Gemini error:", e)
        return f"Bot error: {str(e)[:200]}"


def handle_command(user_id: str, text: str) -> str | None:
    lower = text.lower().strip()

    if lower == "/help":
        mode = USER_MODE.get(user_id, "general")
        ws_status = "Connected" if APPS_SCRIPT_URL else "Not linked yet"
        return (
            f"AI Agent v2 Commands (Mode: {mode} | Workspace: {ws_status})\n"
            "- Send text, voice notes, or photos.\n"
            "- /search <question> : Live web search\n"
            "- /mode general|study|script|business|coder\n"
            "- /remember <fact> : Save a note/memory\n"
            "- /notes : List saved notes\n"
            "- /forget <number> : Delete a note\n"
            "- /reset : Clear chat history\n"
            "- /emails : Unread Gmail (Workspace)\n"
            "- /calendar : Today/tomorrow events\n"
            "- /addevent <title | YYYY-MM-DD HH:MM>"
        )

    if lower in ("/reset", "/clear"):
        CHAT_HISTORY.pop(user_id, None)
        return "Chat history cleared. Your saved /notes are still safe."

    if lower.startswith("/mode"):
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            curr = USER_MODE.get(user_id, "general")
            return f"Current mode: {curr}\nAvailable: general, study, script, business, coder"
        chosen = parts[1].strip().lower()
        if chosen not in MODES:
            return "Unknown mode. Choose: general, study, script, business, or coder."
        USER_MODE[user_id] = chosen
        CHAT_HISTORY.pop(user_id, None)
        return f"Switched to {chosen} mode! Chat history reset for a clean start."

    if lower.startswith("/search "):
        query = text[8:].strip()
        if not query:
            return "Usage: /search your question here"
        return ask_gemini(user_id, query, use_search=True)

    if lower.startswith("/remember "):
        note = text[10:].strip()
        if not note:
            return "Usage: /remember your fact or note here"
        status = add_note(user_id, note)
        return f"Got it! {status}"

    if lower.startswith("/save "):
        note = text[6:].strip()
        if not note:
            return "Usage: /save your note here"
        status = add_note(user_id, note)
        return f"Saved: {note}\n{status}"

    if lower == "/notes":
        notes = get_notes(user_id)
        if not notes:
            return "No saved notes yet. Use /remember <fact> to save one."
        lines = [f"{i+1}. {n}" for i, n in enumerate(notes[-20:])]
        return "Your saved notes:\n" + "\n".join(lines)

    if lower.startswith("/forget "):
        num_str = text[8:].strip()
        if not num_str.isdigit():
            return "Usage: /forget 1 (use /notes to see numbers)"
        ok = delete_note(user_id, int(num_str))
        return "Note deleted." if ok else "Note number not found."

    if lower == "/clear_notes":
        clear_notes(user_id)
        return "All saved notes cleared."

    if lower == "/emails":
        if not APPS_SCRIPT_URL:
            return "Gmail is not linked yet. Deploy google_apps_script_bridge.js and add APPS_SCRIPT_URL in Render."
        res = call_apps_script({"action": "get_emails"})
        if not res or not res.get("ok"):
            return f"Could not read Gmail: {(res or {}).get('error', 'unknown error')}"
        emails = res.get("emails", [])
        if not emails:
            return "No unread emails right now."
        lines = [f"- {e.get('from','')}: {e.get('subject','')}" for e in emails[:5]]
        return "Latest unread emails:\n" + "\n".join(lines)

    if lower == "/calendar":
        if not APPS_SCRIPT_URL:
            return "Calendar is not linked yet. Deploy google_apps_script_bridge.js and add APPS_SCRIPT_URL in Render."
        res = call_apps_script({"action": "get_calendar"})
        if not res or not res.get("ok"):
            return f"Could not read Calendar: {(res or {}).get('error', 'unknown error')}"
        events = res.get("events", [])
        if not events:
            return "No events found for today or tomorrow."
        lines = [f"- {ev.get('time','')}: {ev.get('title','')}" for ev in events[:8]]
        return "Upcoming events:\n" + "\n".join(lines)

    if lower.startswith("/addevent "):
        if not APPS_SCRIPT_URL:
            return "Calendar is not linked yet. Deploy google_apps_script_bridge.js and add APPS_SCRIPT_URL in Render."
        raw = text[10:].strip()
        if "|" not in raw:
            return "Usage: /addevent Revision session | 2026-12-23 18:00"
        title, dt = [p.strip() for p in raw.split("|", 1)]
        res = call_apps_script({"action": "add_event", "title": title, "datetime": dt})
        if not res or not res.get("ok"):
            return f"Could not add event: {(res or {}).get('error', 'check date format YYYY-MM-DD HH:MM')}"
        return f"Event added to Calendar: {title} ({dt})"

    return None


def make_twiml(text: str) -> bytes:
    safe_text = text[:1540].strip() + "..." if len(text) > 1550 else text
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Response><Message>{escape(safe_text)}</Message></Response>"
    )
    return xml.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        ws = "enabled" if APPS_SCRIPT_URL else "not configured"
        self.wfile.write(
            f"WhatsApp Gemini AI Agent v2 is running! Model: {GEMINI_MODEL} | Workspace bridge: {ws}".encode(
                "utf-8"
            )
        )

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8", errors="ignore")
        params = urllib.parse.parse_qs(raw_body)

        user_text = (params.get("Body", [""])[0] or "").strip()
        user_id = (params.get("From", ["unknown"])[0] or "unknown").strip()
        num_media = int((params.get("NumMedia", ["0"])[0] or "0").strip() or "0")

        if num_media > 0:
            media_url = (params.get("MediaUrl0", [""])[0] or "").strip()
            media_type = (params.get("MediaContentType0", ["application/octet-stream"])[0] or "").strip()
            try:
                mime, b64_data = download_twilio_media(media_url, media_type)
                media_part = {"inline_data": {"mime_type": mime, "data": b64_data}}
                if not user_text:
                    if mime.startswith("audio/"):
                        user_text = "Listen to this voice note, understand what I said, and answer helpfully."
                    elif mime.startswith("image/"):
                        user_text = "Describe this image clearly for a blind screen-reader user and answer any visible text or question."
                    else:
                        user_text = "Read and summarize this attached file clearly."
                reply = ask_gemini(user_id, user_text, use_search=False, media_part=media_part)
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    reply = (
                        "Twilio required login to download that voice note or photo. "
                        "Add TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN to Render Environment to enable media."
                    )
                else:
                    reply = f"Could not download media (HTTP {e.code})."
            except Exception as e:
                reply = f"Media error: {str(e)[:180]}"
        elif not user_text:
            reply = "Please send a text message, voice note, or photo."
        else:
            cmd_reply = handle_command(user_id, user_text)
            if cmd_reply is not None:
                reply = cmd_reply
            else:
                # Auto-enable search grounding for obvious real-time questions
                lower = user_text.lower()
                wants_live = any(
                    k in lower
                    for k in ("today", "latest", "news", "weather", "price", "score", "current", "now")
                )
                reply = ask_gemini(user_id, user_text, use_search=wants_live)

        xml_bytes = make_twiml(reply)
        self.send_response(200)
        self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(xml_bytes)))
        self.end_headers()
        self.wfile.write(xml_bytes)

    def log_message(self, format, *args):
        print("%s - %s" % (self.address_string(), format % args))


if __name__ == "__main__":
    print(f"Starting WhatsApp Gemini AI Agent v2 on port {PORT} using {GEMINI_MODEL}...")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
