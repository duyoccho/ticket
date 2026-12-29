from flask import Flask, render_template_string, request, jsonify
import threading
import time
import requests

app = Flask(__name__)

# Trạng thái toàn cục
state = {
    "running": False,
    "logs": [],
    "token": "",
    "channel_id": "",
    "button_label": "Nhận",
    "interval": 2.0,
    "clicked_ids": set()
}

def add_log(msg):
    timestamp = time.strftime("%H:%M:%S")
    state["logs"].append(f"[{timestamp}] {msg}")
    if len(state["logs"]) > 50:
        state["logs"].pop(0)

def find_button_custom_id(message, target_label):
    """Tìm nút 'Nhận' trong components của tin nhắn Discord"""
    components = message.get("components", [])
    for row in components:
        for comp in row.get("components", []):
            # type 2 là Button
            if comp.get("type") == 2:
                label = comp.get("label", "").strip()
                if target_label.lower() in label.lower():
                    return comp.get("custom_id"), comp.get("disabled", False)
    return None, False

def click_button(token, guild_id, channel_id, message_id, application_id, custom_id):
    """Gửi payload interaction để bấm nút"""
    url = "https://discord.com/api/v9/interactions"
    headers = {
        "Authorization": token,
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    payload = {
        "type": 3, # MESSAGE_COMPONENT
        "guild_id": guild_id,
        "channel_id": channel_id,
        "message_id": message_id,
        "application_id": application_id,
        "session_id": "a" * 32, # Session giả lập
        "data": {
            "component_type": 2,
            "custom_id": custom_id
        }
    }
    return requests.post(url, headers=headers, json=payload, timeout=10)

def worker():
    add_log("Bắt đầu theo dõi kênh...")
    headers = {
        "Authorization": state["token"],
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    
    # Lấy Guild ID từ Channel ID
    guild_id = None
    try:
        ch_res = requests.get(f"https://discord.com/api/v9/channels/{state['channel_id']}", headers=headers, timeout=10)
        if ch_res.status_code == 200:
            guild_id = ch_res.json().get("guild_id")
            add_log(f"Đã kết nối kênh! Guild ID: {guild_id}")
        else:
            add_log(f"Lỗi lấy thông tin kênh (HTTP {ch_res.status_code}). Kiểm tra Token/Channel ID.")
            state["running"] = False
            return
    except Exception as e:
        add_log(f"Lỗi mạng: {e}")
        state["running"] = False
        return

    while state["running"]:
        try:
            url = f"https://discord.com/api/v9/channels/{state['channel_id']}/messages?limit=10"
            res = requests.get(url, headers=headers, timeout=10)
            
            if res.status_code == 200:
                messages = res.json()
                for msg in messages:
                    msg_id = msg.get("id")
                    if msg_id in state["clicked_ids"]:
                        continue
                    
                    custom_id, disabled = find_button_custom_id(msg, state["button_label"])
                    if custom_id and not disabled:
                        app_id = msg.get("application_id") or msg.get("author", {}).get("id")
                        add_log(f"Phát hiện nút '{state['button_label']}' ở tin nhắn {msg_id}! Đang bấm...")
                        
                        click_res = click_button(state["token"], guild_id, state["channel_id"], msg_id, app_id, custom_id)
                        if click_res.status_code in (200, 204):
                            add_log(f"-> Bấm thành công tin nhắn {msg_id}!")
                            state["clicked_ids"].add(msg_id)
                        else:
                            add_log(f"-> Bấm thất bại (HTTP {click_res.status_code}): {click_res.text[:100]}")
            elif res.status_code == 429:
                retry_after = res.json().get("retry_after", 5)
                add_log(f"Bị Rate Limit! Tạm dừng {retry_after}s...")
                time.sleep(retry_after)
            else:
                add_log(f"Lỗi đọc tin nhắn: HTTP {res.status_code}")
                
        except Exception as e:
            add_log(f"Lỗi trong vòng lặp: {e}")
            
        time.sleep(state["interval"])
    add_log("Đã dừng script.")

HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <title>Auto Claim Ticket Discord</title>
    <style>
        body { font-family: 'Segoe UI', sans-serif; background: #1e1f22; color: #dbdee1; padding: 20px; max-width: 600px; margin: auto; }
        .card { background: #2b2d31; padding: 20px; border-radius: 10px; box-shadow: 0 4px 12px rgba(0,0,0,0.3); }
        h2 { margin-top: 0; color: #fff; }
        label { display: block; margin-top: 12px; font-size: 14px; font-weight: bold; }
        input { width: 100%; padding: 10px; margin-top: 5px; border-radius: 5px; border: none; background: #1e1f22; color: #fff; box-sizing: border-box; }
        .row { display: flex; gap: 10px; }
        .row > div { flex: 1; }
        button { width: 100%; padding: 12px; margin-top: 20px; border: none; border-radius: 5px; font-size: 16px; font-weight: bold; cursor: pointer; color: #fff; transition: 0.2s; }
        .btn-start { background: #23a559; }
        .btn-start:hover { background: #1a7a42; }
        .btn-stop { background: #da373c; }
        .btn-stop:hover { background: #a1282c; }
        #log { margin-top: 20px; background: #111214; padding: 12px; border-radius: 5px; height: 220px; overflow-y: auto; font-family: monospace; font-size: 13px; line-height: 1.5; color: #b5bac1; }
    </style>
</head>
<body>
    <div class="card">
        <h2>Auto Claim Discord Ticket</h2>
        <label>Discord Token:</label>
        <input type="password" id="token" placeholder="Dán token tài khoản Discord vào đây">
        
        <label>Channel ID (Kênh cần quan sát):</label>
        <input type="text" id="channel_id" placeholder="Ví dụ: 123456789012345678">
        
        <div class="row">
            <div>
                <label>Tên nút cần bấm:</label>
                <input type="text" id="button_label" value="Nhận">
            </div>
            <div>
                <label>Chu kỳ quét (giây):</label>
                <input type="number" id="interval" value="2" step="0.5" min="1">
            </div>
        </div>
        
        <button id="toggleBtn" class="btn-start" onclick="toggleScript()">BẬT SCRIPT</button>
        <div id="log">Chưa chạy...</div>
    </div>

    <script>
        let isRunning = false;

        async function toggleScript() {
            const btn = document.getElementById('toggleBtn');
            if (!isRunning) {
                const payload = {
                    token: document.getElementById('token').value.trim(),
                    channel_id: document.getElementById('channel_id').value.trim(),
                    button_label: document.getElementById('button_label').value.trim(),
                    interval: parseFloat(document.getElementById('interval').value) || 2
                };
                if (!payload.token || !payload.channel_id) {
                    alert("Vui lòng nhập đủ Token và Channel ID!");
                    return;
                }
                const res = await fetch('/start', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(payload)
                });
                if (res.ok) {
                    isRunning = true;
                    btn.textContent = "TẮT SCRIPT";
                    btn.className = "btn-stop";
                }
            } else {
                await fetch('/stop', { method: 'POST' });
                isRunning = false;
                btn.textContent = "BẬT SCRIPT";
                btn.className = "btn-start";
            }
        }

        setInterval(async () => {
            const res = await fetch('/status');
            const data = await res.json();
            const logDiv = document.getElementById('log');
            logDiv.innerHTML = data.logs.join('<br>');
            logDiv.scrollTop = logDiv.scrollHeight;
            
            if (isRunning !== data.running) {
                isRunning = data.running;
                const btn = document.getElementById('toggleBtn');
                btn.textContent = isRunning ? "TẮT SCRIPT" : "BẬT SCRIPT";
                btn.className = isRunning ? "btn-stop" : "btn-start";
            }
        }, 1000);
    </script>
</body>
</html>
"""

@app.route("/")
def index():
    return render_template_string(HTML)

@app.route("/start", methods=["POST"])
def start():
    if not state["running"]:
        data = request.json
        state["token"] = data["token"]
        state["channel_id"] = data["channel_id"]
        state["button_label"] = data["button_label"]
        state["interval"] = max(1.0, float(data["interval"]))
        state["running"] = True
        state["logs"].clear()
        state["clicked_ids"].clear()
        threading.Thread(target=worker, daemon=True).start()
    return jsonify({"status": "started"})

@app.route("/stop", methods=["POST"])
def stop():
    state["running"] = False
    return jsonify({"status": "stopped"})

@app.route("/status")
def status():
    return jsonify({"running": state["running"], "logs": state["logs"]})

if __name__ == "__main__":
    print("Mở trình duyệt và truy cập: http://127.0.0.1:5000")
    app.run(port=5000, debug=False)
