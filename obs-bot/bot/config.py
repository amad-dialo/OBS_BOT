"""Cấu hình chung, đọc từ biến môi trường (file .env). Đổi URL là chuyển từ hệ thống giả sang thật."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://obs:obs@localhost:5432/obs")

MOCK = os.environ.get("MOCK_BASE", "http://127.0.0.1:5001")
AMIS_URL = os.environ.get("AMIS_URL", f"{MOCK}/amis")
PORTAL_URL = os.environ.get("PORTAL_URL", f"{MOCK}/portal")
AMIS_USER, AMIS_PASS = os.environ.get("AMIS_USER", "demo"), os.environ.get("AMIS_PASS", "demo")
PORTAL_USER, PORTAL_PASS = os.environ.get("PORTAL_USER", "demo"), os.environ.get("PORTAL_PASS", "demo")

# "mock" = đọc đáp án mock/data/truth (không tốn API) ; "r1" = gọi LLM thật qua repo OBS_BOT
EXTRACTOR = os.environ.get("EXTRACTOR", "mock")
_LOCAL_R1_SRC = ROOT.parent / "src"
_DEFAULT_R1_SRC = _LOCAL_R1_SRC if (_LOCAL_R1_SRC / "obs_r1").exists() else ROOT.parent / "OBS_BOT" / "src"
R1_SRC = os.environ.get("R1_SRC", str(_DEFAULT_R1_SRC))

# Thư mục ảnh phiếu gửi về (thay cho Zalo): ảnh + 1 file .json mỗi tin. Đổi INBOX để trỏ sang thư mục thật.
INBOX = Path(os.environ.get("INBOX", ROOT / "mock" / "data" / "inbox"))

DATA_DIR = Path(os.environ.get("BOT_DATA", ROOT / "data"))       # hộp thư email giả, profile trình duyệt
OUTBOX = DATA_DIR / "outbox"
HEADLESS = os.environ.get("HEADLESS", "1") == "1"
