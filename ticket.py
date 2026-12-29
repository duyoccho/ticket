import json
import os
import random
import threading
import time
import requests
import websocket
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

GATEWAY_URL = "wss://gateway.discord.gg/?v=9&encoding=json"
API_BASE = "https://discord.com/api/v9"

state = {
    "running": False,
    "logs": [],
    "token": "",
    "guild_id": "",
    "seller_role_id": "",
    "ticket_bot_id": "",
    "channel_prefix": "ticket-",
    "category_id": "",
    "button_label": "Nhận",
    "poll_interval": 4.0,
    "known_channels": set(),
    "watched_channels": set(),
    "clicked_keys": set(),
    "lock": threading.Lock(),
    "ws": None,
}


def add_log(msg: str):
    ts = time.strftime("%H:%M:%S")
    with state["lock"]:
        state["logs"].append(f"[{ts}] {msg}")
        if len(state["logs"]) > 120:
            state["logs"] = state["logs"][-120:]


def auth_headers(token: str) -> dict:
    return {
        "Authorization": token,
        "Content-Type": "application/json",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
    }


def is_ticket_channel(channel: dict) -> bool:
    ch_type = channel.get("type")
    # 0 = GUILD_TEXT, 11/12 = threads nếu bot tạo ticket dạng thread
    if ch_type not in (0, 11, 12):
        return False

    cat_id = (state["category_id"] or "").strip()
    if cat_id and str(channel.get("parent_id") or "") != cat_id:
        return False

    prefix = (state["channel_prefix"] or "").strip().lower()
    if prefix:
        name = (channel.get("name") or "").lower()
        return name.startswith(prefix)
    return True


def has_seller_mention(msg: dict) -> bool:
    role_id = (state["seller_role_id"] or "").strip()
    if not role_id:
        return True

    mention_roles = [str(r) for r in (msg.get("mention_roles") or [])]
    if role_id in mention_roles:
        return True

    tag = f"<@&{role_id}>"
    if tag in (msg.get("content") or ""):
        return True

    for emb in msg.get("embeds") or []:
        blob = json.dumps(emb, ensure_ascii=False)
        if tag in blob:
            return True
    return False


def find_claim_button(msg: dict):
    target = (state["button_label"] or "Nhận").strip().lower()
    for row in msg.get("components") or []:
        for comp in row.get("components") or []:
            if comp.get("type") == 2:
                label = (comp.get("label") or "").strip().lower()
                if target and target in label:
                    return comp.get("custom_id"), bool(comp.get("disabled", False))
    return None, False


def click_claim_button(channel_id: str, msg: dict, custom_id: str):
    msg_id = str(msg.get("id"))
    key = f"{channel_id}:{msg_id}:{custom_id}"
    with state["lock"]:
        if key in state["clicked_keys"]:
            return
        state["clicked_keys"].add(key)

    app_id = msg.get("application_id") or (msg.get("author") or {}).get("id")
    payload = {
        "type": 3,
        "guild_id": str(state["guild_id"]),
        "channel_id": str(channel_id),
        "message_id": msg_id,
        "application_id": str(app_id),
        "session_id": f"{random.getrandbits(128):032x}",
        "data": {
            "component_type": 2,
            "custom_id": custom_id,
        },
    }

    time.sleep(random.uniform(0.15, 0.45))
    try:
        res = requests.post(
            f"{API_BASE}/interactions",
            headers=auth_headers(state["token"]),
            json=payload,
            timeout=10,
        )
        if res.status_code in (200, 204):
            add_log(f"Đã bấm '{state['button_label']}' ở kênh {channel_id} (msg {msg_id}).")
        elif res.status_code in (400, 403, 404):
            add_log(f"Bỏ qua msg {msg_id} (HTTP {res.status_code} - có thể đã có người nhận).")
        elif res.status_code == 429:
            retry = float(res.json().get("retry_after", 3))
            add_log(f"Rate limit khi bấm, đợi {retry}s.")
            with state["lock"]:
                state["clicked_keys"].discard(key)
            time.sleep(retry)
        else:
            add_log(f"Bấm lỗi msg {msg_id}: HTTP {res.status_code} | {res.text[:120]}")
            with state["lock"]:
                state["clicked_keys"].discard(key)
    except Exception as exc:
        add_log(f"Lỗi gửi interaction: {exc}")
        with state["lock"]:
            state["clicked_keys"].discard(key)


def evaluate_message(channel_id: str, msg: dict):
    if not state["running"]:
        return
    if str(msg.get("guild_id") or state["guild_id"]) != str(state["guild_id"]):
        return

    bot_id = (state["ticket_bot_id"] or "").strip()
    author_id = str((msg.get("author") or {}).get("id") or "")
    if bot_id and author_id != bot_id:
        return

    custom_id, disabled = find_claim_button(msg)
    if not custom_id or disabled:
        return

    if not has_seller_mention(msg):
        return

    click_claim_button(str(channel_id), msg, custom_id)


def scan_channel_messages(channel_id: str, limit: int = 5):
    try:
        res = requests.get(
            f"{API_BASE}/channels/{channel_id}/messages?limit={limit}",
            headers=auth_headers(state["token"]),
            timeout=10,
        )
        if res.status_code == 200:
            for msg in res.json():
                evaluate_message(channel_id, msg)
    except Exception as exc:
        add_log(f"Lỗi đọc kênh {channel_id}: {exc}")


def poll_guild_channels_once(initial: bool = False):
    guild_id = state["guild_id"]
    try:
        res = requests.get(
            f"{API_BASE}/guilds/{guild_id}/channels",
            headers=auth_headers(state["token"]),
            timeout=12,
        )
        if res.status_code != 200:
            add_log(f"Không lấy được danh sách kênh guild (HTTP {res.status_code}).")
            return

        channels = res.json()
        new_tickets = []
        with state["lock"]:
            for ch in channels:
                cid = str(ch.get("id"))
                is_new = cid not in state["known_channels"]
                state["known_channels"].add(cid)
                if is_ticket_channel(ch):
                    state["watched_channels"].add(cid)
                    if is_new and not initial:
                        new_tickets.append((cid, ch.get("name", cid)))

        for cid, name in new_tickets:
            add_log(f"Phát hiện kênh ticket mới: #{name} ({cid})")
            scan_channel_messages(cid, limit=5)
    except Exception as exc:
        add_log(f"Lỗi poll guild channels: {exc}")


def gateway_worker():
    heartbeat_stop = threading.Event()

    def send_heartbeat(ws, interval_sec):
        while not heartbeat_stop.wait(interval_sec):
            if not state["running"]:
                break
            try:
                ws.send(json.dumps({"op": 1, "d": None}))
            except Exception:
                break

    while state["running"]:
        heartbeat_stop.clear()
        hb_thread = None
        try:
            ws = websocket.WebSocket()
            ws.settimeout(15)
            ws.connect(GATEWAY_URL)
            with state["lock"]:
                state["ws"] = ws

            hello = json.loads(ws.recv())
            interval = (hello.get("d", {}).get("heartbeat_interval", 40000)) / 1000.0
            hb_thread = threading.Thread(target=send_heartbeat, args=(ws, interval), daemon=True)
            hb_thread.start()

            identify = {
                "op": 2,
                "d": {
                    "token": state["token"],
                    "capabilities": 16381,
                    "properties": {
                        "os": "Windows",
                        "browser": "Chrome",
                        "device": "",
                    },
                },
            }
            ws.send(json.dumps(identify))
            add_log("Đã kết nối Discord Gateway.")

            while state["running"]:
                raw = ws.recv()
                if not raw:
                    continue
                payload = json.loads(raw)
                op = payload.get("op")
                event = payload.get("t")
                data = payload.get("d") or {}

                if op == 1:
                    ws.send(json.dumps({"op": 1, "d": None}))
                elif op == 7 or op == 9:
                    break
                elif event == "CHANNEL_CREATE":
                    if str(data.get("guild_id")) == state["guild_id"] and is_ticket_channel(data):
                        cid = str(data.get("id"))
                        with state["lock"]:
                            state["known_channels"].add(cid)
                            state["watched_channels"].add(cid)
                        add_log(f"Gateway bắt kênh mới: #{data.get('name', cid)} ({cid})")
                        threading.Thread(target=scan_channel_messages, args=(cid, 5), daemon=True).start()
                elif event in ("MESSAGE_CREATE", "MESSAGE_UPDATE"):
                    if str(data.get("guild_id")) == state["guild_id"]:
                        cid = str(data.get("channel_id") or "")
                        with state["lock"]:
                            watched = cid in state["watched_channels"]
                        if watched:
                            threading.Thread(target=evaluate_message, args=(cid, data), daemon=True).start()
        except Exception as exc:
            if state["running"]:
                add_log(f"Gateway ngắt kết nối ({exc}), thử lại sau 4s...")
                time.sleep(4)
        finally:
            heartbeat_stop.set()
            with state["lock"]:
                ws = state.get("ws")
                state["ws"] = None
            if ws:
                try:
                    ws.close()
                except Exception:
                    pass


def poll_worker():
    poll_guild_channels_once(initial=True)
    while state["running"]:
        time.sleep(state["poll_interval"])
        if not state["running"]:
            break
        poll_guild_channels_once(initial=False)


HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <title>Auto Claim Ticket By Guild & Role</title>
  <style>
    body { font-family: Segoe UI, sans-serif; background: #1e1f22; color: #dbdee1; padding: 20px; max-width: 680px; margin: auto; }
    .card { background: #2b2d31; padding: 20px; border-radius: 10px; }
    label { display: block; margin-top: 10px; font-size: 13px; font-weight: 600; }
    input { width: 100%; padding: 9px; margin-top: 4px; border-radius: 6px; border: none; background: #1e1f22; color: #fff; box-sizing: border-box; }
    .row { display: flex; gap: 10px; }
    .row > div { flex: 1; }
    button { width: 100%; padding: 12px; margin-top: 16px; border: none; border-radius: 6px; font-size: 15px; font-weight: 700; cursor: pointer; color: #fff; }
    .start { background: #23a559; }
    .stop { background: #da373c; }
    #log { margin-top: 16px; background: #111214; padding: 12px; border-radius: 6px; height: 260px; overflow-y: auto; font-family: Consolas, monospace; font-size: 12px; line-height: 1.5; }
  </style>
</head>
<body>
  <div class="card">
    <h2>Auto Claim Ticket (Guild + Role Seller)</h2>
    <label>Discord Token</label>
    <input type="password" id="token" placeholder="Dán token (hoặc để trống nếu set ENV DISCORD_TOKEN)">

    <div class="row">
      <div>
        <label>Guild ID (Server)</label>
        <input type="text" id="guild_id" placeholder="VD: 123456789012345678">
      </div>
      <div>
        <label>Seller Role ID (Role bị ping)</label>
        <input type="text" id="seller_role_id" placeholder="VD: 987654321098765432">
      </div>
    </div>

    <div class="row">
      <div>
        <label>Ticket Bot ID (tùy chọn)</label>
        <input type="text" id="ticket_bot_id" placeholder="ID bot Tickets v2">
      </div>
      <div>
        <label>Prefix kênh ticket</label>
        <input type="text" id="channel_prefix" value="ticket-">
      </div>
    </div>

    <div class="row">
      <div>
        <label>Category ID (tùy chọn)</label>
        <input type="text" id="category_id" placeholder="Lọc theo danh mục">
      </div>
      <div>
        <label>Label nút / Chu kỳ poll (s)</label>
        <div class="row" style="margin-top:0">
          <input type="text" id="button_label" value="Nhận">
          <input type="number" id="poll_interval" value="4" min="2" step="1">
        </div>
      </div>
    </div>

    <button id="btn" class="start" onclick="toggle()">BẬT SCRIPT</button>
    <div id="log">Sẵn sàng...</div>
  </div>
  <script>
    let running = false;
    async function toggle() {
      if (!running) {
        const payload = {
          token: document.getElementById('token').value.trim(),
          guild_id: document.getElementById('guild_id').value.trim(),
          seller_role_id: document.getElementById('seller_role_id').value.trim(),
          ticket_bot_id: document.getElementById('ticket_bot_id').value.trim(),
          channel_prefix: document.getElementById('channel_prefix').value.trim(),
          category_id: document.getElementById('category_id').value.trim(),
          button_label: document.getElementById('button_label').value.trim() || 'Nhận',
          poll_interval: parseFloat(document.getElementById('poll_interval').value) || 4
        };
        if (!payload.guild_id) return alert('Cần nhập Guild ID!');
        const r = await fetch('/start', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload) });
        if (!r.ok) { const e = await r.json(); return alert(e.error || 'Lỗi start'); }
      } else {
        await fetch('/stop', { method: 'POST' });
      }
      sync();
    }
    async function sync() {
      const r = await fetch('/status');
      const d = await r.json();
      running = d.running;
      const btn = document.getElementById('btn');
      btn.textContent = running ? 'TẮT SCRIPT' : 'BẬT SCRIPT';
      btn.className = running ? 'stop' : 'start';
      const box = document.getElementById('log');
      box.innerHTML = d.logs.join('<br>');
      box.scrollTop = box.scrollHeight;
    }
    setInterval(sync, 1200);
    sync();
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/health")
def health():
    return "ok", 200


@app.route("/start", methods=["POST"])
def start():
    data = request.json or {}
    token = (data.get("token") or os.environ.get("DISCORD_TOKEN") or "").strip()
    guild_id = (data.get("guild_id") or "").strip()
    if not token or not guild_id:
        return jsonify({"error": "Thiếu Token hoặc Guild ID"}), 400

    with state["lock"]:
        if state["running"]:
            return jsonify({"status": "already_running"})
        state["token"] = token
        state["guild_id"] = guild_id
        state["seller_role_id"] = (data.get("seller_role_id") or "").strip()
        state["ticket_bot_id"] = (data.get("ticket_bot_id") or "").strip()
        state["channel_prefix"] = (data.get("channel_prefix") or "").strip()
        state["category_id"] = (data.get("category_id") or "").strip()
        state["button_label"] = (data.get("button_label") or "Nhận").strip()
        state["poll_interval"] = max(2.0, float(data.get("poll_interval") or 4.0))
        state["known_channels"].clear()
        state["watched_channels"].clear()
        state["clicked_keys"].clear()
        state["logs"].clear()
        state["running"] = True

    threading.Thread(target=gateway_worker, daemon=True).start()
    threading.Thread(target=poll_worker, daemon=True).start()
    add_log(f"Bắt đầu theo dõi Guild {guild_id} (role: {state['seller_role_id'] or 'bất kỳ'}).")
    return jsonify({"status": "started"})


@app.route("/stop", methods=["POST"])
def stop():
    with state["lock"]:
        state["running"] = False
        ws = state.get("ws")
    if ws:
        try:
            ws.close()
        except Exception:
            pass
    add_log("Đã gửi lệnh dừng.")
    return jsonify({"status": "stopped"})


@app.route("/status")
def status():
    with state["lock"]:
        return jsonify({"running": state["running"], "logs": list(state["logs"])})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
