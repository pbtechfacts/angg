"""
Twilio WhatsApp Sandbox + Gemini Bot for Render.com (Free Tier)
Uses ONLY Python built-in libraries — zero pip installs needed!
Default model updated to gemini-3.5-flash-lite (December 2026).
"""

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

SYSTEM_PROMPT = (
    "You are a helpful, smart, concise AI assistant replying on WhatsApp. "
    "Understand and reply naturally in English or Telugu (matching the user's language). "
    "Keep replies under 1400 characters, clear, and easy to read with TalkBack screen reader."
)

# Simple in-memory chat history per WhatsApp number (resets if server restarts)
CHAT_HISTORY = {}
MAX_HISTORY = 10


def ask_gemini(user_id: str, user_text: str) -> str:
    if not GEMINI_API_KEY:
        return "Setup error: GEMINI_API_KEY is missing in Render Environment settings."

    history = CHAT_HISTORY.get(user_id, [])[-MAX_HISTORY:]
    contents = history + [{"role": "user", "parts": [{"text": user_text}]}]

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={urllib.parse.quote(GEMINI_API_KEY)}"
    )
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 700},
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in parts).strip()
        if not reply:
            return "I did not generate a reply for that. Please try again."

        updated = history + [
            {"role": "user", "parts": [{"text": user_text}]},
            {"role": "model", "parts": [{"text": reply}]},
        ]
        CHAT_HISTORY[user_id] = updated[-MAX_HISTORY:]
        return reply
    except urllib.error.HTTPError as e:
        raw_err = e.read().decode("utf-8", errors="ignore")
        print("Gemini HTTP error:", e.code, raw_err)
        short_msg = raw_err
        try:
            err_json = json.loads(raw_err)
            short_msg = err_json.get("error", {}).get("message", raw_err)
        except Exception:
            pass
        short_msg = (short_msg or "").replace("\n", " ").strip()[:240]
        return f"Gemini error {e.code} ({GEMINI_MODEL}): {short_msg}"
    except Exception as e:
        print("Gemini error:", e)
        return f"Bot error: {str(e)[:200]}"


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
        self.wfile.write(f"Twilio WhatsApp Gemini Bot is running! Model: {GEMINI_MODEL}".encode("utf-8"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8", errors="ignore")
        params = urllib.parse.parse_qs(raw_body)

        user_text = (params.get("Body", [""])[0] or "").strip()
        user_id = (params.get("From", ["unknown"])[0] or "unknown").strip()

        if not user_text:
            reply = "Please send a text message so I can reply."
        elif user_text.lower() in ("/reset", "/clear"):
            CHAT_HISTORY.pop(user_id, None)
            reply = "Memory cleared. Start a fresh topic anytime."
        elif user_text.lower() == "/help":
            reply = (
                "WhatsApp AI Assistant Commands:\n"
                "- Send any message in English or Telugu to chat.\n"
                "- /reset - Clear saved conversation memory.\n"
                "- /help - Show this help message."
            )
        else:
            reply = ask_gemini(user_id, user_text)

        xml_bytes = make_twiml(reply)
        self.send_response(200)
        self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(xml_bytes)))
        self.end_headers()
        self.wfile.write(xml_bytes)

    def log_message(self, format, *args):
        print("%s - %s" % (self.address_string(), format % args))


if __name__ == "__main__":
    print(f"Starting Twilio WhatsApp Gemini bot on port {PORT} using {GEMINI_MODEL}...")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
