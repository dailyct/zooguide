"""使用紀錄與同意機制。"""
import csv
import io
import os

from PIL import Image

from backend import config
from backend.database import database
from backend.services import records


def _jpeg():
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), (10, 120, 40)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _rows(session):
    with open(os.path.join(config.RECORDS_DIR, session, "紀錄表.csv"), encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def _in_session(fn):
    session = records.create_session()
    token = records.current_session.set(session)
    try:
        fn()
    finally:
        records.current_session.reset(token)
    return session


def test_nothing_is_written_without_consent():
    records.log_chat("問題", "回答", "offline")
    records.log_vision("onnx", _jpeg(), {"animal": "x", "recognized": True})
    assert not os.path.exists(config.RECORDS_DIR)


def test_events_are_recorded_in_time_order():
    def actions():
        records.log_vision("onnx", _jpeg(), {"animal": "a", "name": "老虎", "confidence": 0.9, "recognized": True})
        records.log_route("route", {"stops": [{"name": "甲館"}, {"name": "乙館"}]})
        records.log_chat("=1+1", "回答", "offline")

    session = _in_session(actions)
    rows = _rows(session)
    assert rows[0] == records.CSV_HEADER
    assert [r[1] for r in rows[1:]] == ["影像辨識（onnx）", "規劃完整路線", "對話（offline）"]
    assert [r[0] for r in rows[1:]] == sorted(r[0] for r in rows[1:])
    assert rows[1][4] == "0.9" and rows[2][6] == "甲館 → 乙館"
    assert rows[3][5] == "'=1+1"  # 不讓 Excel 當公式
    assert os.path.exists(os.path.join(config.RECORDS_DIR, session, rows[1][2]))


def test_live_frames_are_throttled():
    result = {"animal": "a", "name": "老虎", "confidence": 0.9, "recognized": True}

    def actions():
        for _ in range(5):
            records.log_vision("onnx", _jpeg(), result, live=True)
        records.log_vision("onnx", _jpeg(), dict(result, recognized=False), live=True)

    session = _in_session(actions)
    assert len(os.listdir(os.path.join(config.RECORDS_DIR, session, "images"))) == 1


def test_session_names_cannot_escape_the_records_folder():
    assert records.valid_session("../etc") is None
    assert records.valid_session("2026-01-01_000000_deadbeef") is None  # 資料夾不存在


def test_api_records_only_with_a_session(client):
    assert client.post("/api/records/session", json={"consent": False}).status_code == 400
    session = client.post("/api/records/session", json={"consent": True}).json()["session"]
    headers = {"X-Data-Consent": "1", "X-Record-Session": session}
    client.post("/api/chat", json={"user_id": "u1", "message": "老虎吃什麼？"}, headers=headers)
    client.post("/api/route", json={"user_id": "u1"}, headers=headers)
    client.post("/api/vision/onnx", files={"image": ("a.jpg", _jpeg(), "image/jpeg")},
                data={"user_id": "u1", "log_visit": "true"}, headers=headers)
    kinds = [r[1] for r in _rows(session)[1:]]
    assert kinds[:2] == ["對話（offline）", "規劃完整路線"]


def test_declining_keeps_chat_out_of_the_database(client):
    client.post("/api/chat", json={"user_id": "u9", "message": "你好"}, headers={"X-Data-Consent": "0"})
    assert database.get_chat_history("u9") == []
