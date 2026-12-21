"""Where redactd keeps its files. REDACTD_HOME and REDACTD_PORT override the defaults."""
from __future__ import annotations

import os
from pathlib import Path

from redactd import system

HOME = Path(os.environ["REDACTD_HOME"]).expanduser() if os.environ.get("REDACTD_HOME") else system.default_home()
MODEL = HOME / "models" / "tagger-v4"
ONNX = MODEL / "onnx" / "tagger-int8.onnx"
CONF = HOME / "mitmproxy"                    # the proxy's own certificate authority, made on this machine
CA = CONF / "mitmproxy-ca-cert.pem"
BUNDLE = HOME / "ca-bundle.pem"              # the usual public authorities plus ours
HELPER = HOME / "bin" / "imgguard"           # compiled screenshot reader (macOS)
OCR = HOME / "models" / "ocr"                # the screenshot reader's models (Linux)
PID = HOME / "redactd.pid"
STATS = HOME / "stats.json"
LOG = HOME / "redactd.log"
SOCK = HOME / "ui.sock"                      # redaction events for the menu bar app; this user only
APP = HOME / "Redactd.app"                   # the menu bar app, built on this machine
PII = HOME / "pii.json"                      # which kinds of personal data to replace (redactd.pii)
PORT = int(os.environ.get("REDACTD_PORT") or 8377)
HOSTS = ("api.anthropic.com", "api.openai.com", "chatgpt.com")
IMAGE_MODES = ("redact", "redact_thorough", "withhold", "pass")
