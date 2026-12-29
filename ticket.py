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
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    }


def is_ticket_channel(channel: dict) -> bool:
    ch_type = channel.get("type")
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
