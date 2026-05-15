"""
SMS Reply Tracker — Flask web dashboard
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, render_template, jsonify, request

import config
from zoho_client import ZohoClient, ZohoAuthError
from analyzer import analyze, AnalysisSummary, ESCALATION_LABELS, ai_escalation_summary

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.secret_key = config.SECRET_KEY

_client = ZohoClient()
_last_summary: AnalysisSummary | None = None
_last_fetched: datetime | None = None
_preview_mode: bool = False

SAMPLE_DATA_PATH = Path(__file__).parent / "sample_data.json"


def _load_records() -> list[dict]:
    """
    Load SMS records.  Falls back to sample_data.json if no Zoho credentials
    are configured (preview / demo mode).
    """
    global _preview_mode
    if not all([config.ZOHO_CLIENT_ID, config.ZOHO_CLIENT_SECRET, config.ZOHO_REFRESH_TOKEN]):
        if SAMPLE_DATA_PATH.exists():
            logger.info("No Zoho credentials — loading sample_data.json for preview.")
            _preview_mode = True
            return json.loads(SAMPLE_DATA_PATH.read_text())
        raise ZohoAuthError(
            "No Zoho credentials found and no sample_data.json available. "
            "Copy .env.example to .env and fill in your credentials."
        )
    _preview_mode = False
    return _client.get_all_sms_records()


def _refresh() -> tuple[AnalysisSummary, str]:
    global _last_summary, _last_fetched
    records = _load_records()
    summary = analyze(records)
    _last_summary = summary
    _last_fetched = datetime.now(timezone.utc)
    return summary, _last_fetched.strftime("%Y-%m-%d %H:%M UTC")


@app.route("/")
def dashboard():
    error = None
    summary = None
    fetched_at = None

    try:
        if _last_summary is None:
            summary, fetched_at = _refresh()
        else:
            summary = _last_summary
            fetched_at = _last_fetched.strftime("%Y-%m-%d %H:%M UTC") if _last_fetched else "—"
    except ZohoAuthError as e:
        error = f"Zoho auth error: {e}"
    except Exception as e:
        logger.exception("Failed to load dashboard")
        error = str(e)

    return render_template(
        "dashboard.html",
        summary=summary,
        fetched_at=fetched_at,
        error=error,
        threshold_hours=config.NO_REPLY_THRESHOLD_HOURS,
        escalation_labels=ESCALATION_LABELS,
        ai_enabled=bool(config.ANTHROPIC_API_KEY),
        preview_mode=_preview_mode,
    )


@app.route("/refresh", methods=["POST"])
def refresh():
    try:
        summary, fetched_at = _refresh()
        return jsonify({"ok": True, "fetched_at": fetched_at, "total": summary.total_conversations})
    except Exception as e:
        logger.exception("Refresh failed")
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/conversation/<key>")
def conversation_detail(key: str):
    if _last_summary is None:
        return jsonify({"error": "No data loaded yet"}), 404
    convo = next((c for c in _last_summary.all_conversations if c.key == key), None)
    if convo is None:
        # also check needs_reply and needs_escalation lists
        all_c = (
            _last_summary.all_conversations
            + _last_summary.needs_reply
            + _last_summary.needs_escalation
        )
        convo = next((c for c in all_c if c.key == key), None)
    if convo is None:
        return jsonify({"error": "Conversation not found"}), 404

    ai_note = None
    if convo.needs_escalation and config.ANTHROPIC_API_KEY:
        ai_note = ai_escalation_summary(convo)

    # Build message list with session-break markers (gap > 24h = new session)
    messages = []
    prev_time = None
    for m in convo.messages:
        if prev_time is not None:
            gap_h = (m.created_time - prev_time).total_seconds() / 3600
            if gap_h > 24:
                messages.append({"session_break": True, "gap_hours": round(gap_h, 1)})
        messages.append({
            "type": m.sms_type,
            "sent_via": m.sent_via,
            "time": m.created_time.strftime("%b %d, %Y %H:%M UTC"),
            "content": m.content or "(no text / MMS attachment)",
            "from": m.from_number,
            "session_break": False,
        })
        prev_time = m.created_time

    return jsonify(
        {
            "name": convo.display_name,
            "phone": convo.customer_phone,
            "zoho_url": convo.zoho_url,
            "needs_reply": convo.needs_reply,
            "hours_waiting": round(convo.hours_waiting, 1),
            "escalation_flags": list(convo.escalation_flags.keys()),
            "ai_note": ai_note,
            "total_messages": convo.total_messages,
            "session_count": convo.session_count,
            "current_session_count": len(convo.current_session),
            "messages": messages,
        }
    )


@app.template_filter("hours_ago")
def hours_ago_filter(dt: datetime) -> str:
    if dt is None:
        return "—"
    hours = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    if hours < 1:
        return f"{int(hours * 60)}m ago"
    if hours < 24:
        return f"{hours:.1f}h ago"
    days = hours / 24
    return f"{days:.1f}d ago"


@app.template_filter("fmt_dt")
def fmt_dt_filter(dt: datetime) -> str:
    if dt is None:
        return "—"
    return dt.strftime("%b %d %H:%M UTC")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=config.PORT, debug=True)
