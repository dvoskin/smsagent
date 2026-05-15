"""
Conversation analysis engine.

Groups raw SMS records into per-patient conversation threads, then applies:
  1. Session detection    — a "session" is a run of messages where no gap exceeds
                           SESSION_TIMEOUT_HOURS (default 24h); a new patient text
                           after silence > 24h starts a fresh session.
  2. No-reply detection  — the current session's last message is inbound and the
                           team has not replied yet.
  3. Escalation detection — keyword matching on inbound messages in recent sessions
                           + optional Claude AI analysis.
"""

import re
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Optional
from collections import defaultdict

import config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Escalation keyword patterns
# ---------------------------------------------------------------------------
# Each category maps to a list of regex patterns.  A single match is enough
# to flag the conversation for that category.
ESCALATION_PATTERNS: dict[str, list[str]] = {
    "billing": [
        r"\bbill(ing)?\b", r"\bpayment\b", r"\binsurance\b", r"\brefund\b",
        r"\bcharg(e|ed)\b", r"\bcost\b", r"\bpric(e|ing)\b", r"\bmoney\b",
        r"\bfinance\b", r"\binvoice\b", r"\bcopay\b", r"\bdeductible\b",
        r"\bbalance\b", r"\bowe\b", r"\bfinancing\b", r"\bcare credit\b",
    ],
    "pre_op": [
        r"\bpre.?op\b", r"\bpreoperative\b", r"\bpre.?operative\b",
        r"\bpreparation\b", r"\bfasting\b", r"\bmedication\b",
        r"\bbefore (my )?surgery\b", r"\binstructions\b",
        r"\blab(s| work| results)?\b", r"\bclearance\b", r"\bblood (work|test)\b",
        r"\bwhat (do|should) i (do|bring|take|eat|drink)\b",
        r"\bpre.?surgical?\b",
    ],
    "scheduling": [
        r"\bappointment\b", r"\bschedule\b", r"\bscheduling\b",
        r"\breschedule\b", r"\bcancel\b", r"\brebook\b",
        r"\bavailability\b", r"\bconfirm\b", r"\bdate\b",
        r"\bwhen (can|is|are|will)\b", r"\bsurgery date\b",
        r"\bbook\b", r"\bopen slot\b",
    ],
    "manager": [
        r"\bcomplaint\b", r"\bupset\b", r"\bangry\b", r"\bfrustrated?\b",
        r"\bdissatisfied\b", r"\bterrible\b", r"\bhorrible\b",
        r"\bunacceptable\b", r"\bmanager\b", r"\bsupervisor\b",
        r"\bescalate\b", r"\blawsuit\b", r"\blawyer\b", r"\bsue\b",
        r"\bunhappy\b", r"\bdisappointed\b", r"\bnever again\b",
        r"\bscam\b", r"\bfraud\b", r"\bworst\b",
    ],
}

ESCALATION_LABELS = {
    "billing":    ("💰 Billing",    "warning"),
    "pre_op":     ("🩺 Pre-Op",     "info"),
    "scheduling": ("📅 Scheduling", "primary"),
    "manager":    ("🚨 Manager",    "danger"),
}

# SMS_Sent_Via values that represent real team-member replies (not automation)
MANUAL_SENT_VIA = {"External Device", "Manual", "CRM"}

# Gap (hours) between two consecutive messages that starts a NEW session
SESSION_TIMEOUT_HOURS = 24


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class Message:
    record_id: str
    sms_type: str           # "Inbound" or "Outbound"
    sent_via: str           # "Received", "External Device", "Campaign", "Automation", …
    created_time: datetime  # UTC
    content: Optional[str]
    from_number: str
    to_number: str
    contact_id: Optional[str]
    contact_name: Optional[str]
    lead_id: Optional[str]
    lead_name: Optional[str]

    @property
    def is_inbound(self) -> bool:
        return self.sms_type == "Inbound"

    @property
    def is_team_reply(self) -> bool:
        """True if this is a manual outbound from a team member (not bulk/automation)."""
        return self.sms_type == "Outbound" and self.sent_via in MANUAL_SENT_VIA

    @property
    def preview(self) -> str:
        if not self.content:
            return "(no text / MMS)"
        text = self.content.strip().replace("\n", " ")
        return text[:120] + "…" if len(text) > 120 else text


@dataclass
class Conversation:
    key: str
    display_name: str
    customer_phone: str
    contact_id: Optional[str] = None
    lead_id: Optional[str] = None
    messages: list[Message] = field(default_factory=list)

    # --- session helpers ----------------------------------------------------

    def _split_sessions(self) -> list[list[Message]]:
        """
        Split all messages into sessions.  A new session begins whenever the
        gap between two consecutive messages exceeds SESSION_TIMEOUT_HOURS.
        All messages for this contact/number are always included.
        """
        if not self.messages:
            return []
        sessions: list[list[Message]] = [[self.messages[0]]]
        for msg in self.messages[1:]:
            gap_h = (msg.created_time - sessions[-1][-1].created_time).total_seconds() / 3600
            if gap_h > SESSION_TIMEOUT_HOURS:
                sessions.append([])
            sessions[-1].append(msg)
        return sessions

    @property
    def current_session(self) -> list[Message]:
        """Messages belonging to the most recent conversation session."""
        sessions = self._split_sessions()
        return sessions[-1] if sessions else []

    # --- derived properties -------------------------------------------------

    @property
    def last_message(self) -> Optional[Message]:
        return self.messages[-1] if self.messages else None

    @property
    def last_inbound(self) -> Optional[Message]:
        """Last inbound message in the current session."""
        for m in reversed(self.current_session):
            if m.is_inbound:
                return m
        return None

    @property
    def last_team_reply(self) -> Optional[Message]:
        """Last manual team reply in the current session."""
        for m in reversed(self.current_session):
            if m.is_team_reply:
                return m
        return None

    def _hours_since(self, msg: Optional[Message]) -> float:
        if not msg:
            return 0.0
        return (datetime.now(timezone.utc) - msg.created_time).total_seconds() / 3600

    @property
    def needs_reply(self) -> bool:
        """
        True when the current session's last inbound has not been followed by
        a manual team reply and has been waiting >= NO_REPLY_THRESHOLD_HOURS.
        """
        last_in = self.last_inbound
        if not last_in:
            return False
        last_reply = self.last_team_reply
        if last_reply and last_reply.created_time >= last_in.created_time:
            return False
        return self._hours_since(last_in) >= config.NO_REPLY_THRESHOLD_HOURS

    @property
    def hours_waiting(self) -> float:
        return self._hours_since(self.last_inbound)

    @property
    def session_count(self) -> int:
        return len(self._split_sessions())

    @property
    def escalation_flags(self) -> dict[str, list[Message]]:
        """
        Keyword-scan all inbound messages across ALL sessions for this contact
        so that billing/pre-op patterns are never missed even in older exchanges.
        """
        flags: dict[str, list[Message]] = defaultdict(list)
        for msg in self.messages:
            if not msg.is_inbound or not msg.content:
                continue
            text = msg.content
            for category, patterns in ESCALATION_PATTERNS.items():
                for pat in patterns:
                    if re.search(pat, text, re.IGNORECASE):
                        flags[category].append(msg)
                        break
        return dict(flags)

    @property
    def needs_escalation(self) -> bool:
        return bool(self.escalation_flags)

    @property
    def total_messages(self) -> int:
        """Total messages across all sessions for this contact/number."""
        return len(self.messages)

    @property
    def inbound_count(self) -> int:
        return sum(1 for m in self.messages if m.is_inbound)

    @property
    def current_session_messages(self) -> list[Message]:
        return self.current_session

    @property
    def zoho_url(self) -> str:
        if self.contact_id:
            return f"https://crm.zoho.com/crm/goalsplasticsurgery/tab/Contacts/{self.contact_id}"
        if self.lead_id:
            return f"https://crm.zoho.com/crm/goalsplasticsurgery/tab/Leads/{self.lead_id}"
        return ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_dt(dt_str: str) -> datetime:
    return datetime.fromisoformat(dt_str).astimezone(timezone.utc)


def _customer_phone(rec: dict) -> str:
    sms_type = rec.get("ringcentralbulksmsextensionforzohocrm__SMS_Type", "")
    if sms_type == "Inbound":
        return rec.get("ringcentralbulksmsextensionforzohocrm__From_Number", "")
    else:
        return rec.get("ringcentralbulksmsextensionforzohocrm__To", "")


# ---------------------------------------------------------------------------
# Build conversations
# ---------------------------------------------------------------------------

def build_conversations(records: list[dict]) -> list[Conversation]:
    """
    Group raw Zoho records into Conversation objects threaded by patient identity.
    Priority: Contact ID > Lead ID > customer phone number.
    """
    convos: dict[str, Conversation] = {}

    for rec in records:
        contact = rec.get("ringcentralbulksmsextensionforzohocrm__Contact_Lookup")
        lead = rec.get("ringcentralbulksmsextensionforzohocrm__LeadLookup")
        sms_type = rec.get("ringcentralbulksmsextensionforzohocrm__SMS_Type", "")
        from_num = rec.get("ringcentralbulksmsextensionforzohocrm__From_Number", "")
        to_num = rec.get("ringcentralbulksmsextensionforzohocrm__To", "")
        sent_via = rec.get("ringcentralbulksmsextensionforzohocrm__SMS_Sent_Via", "")
        cust_phone = _customer_phone(rec)

        if contact:
            key = f"contact_{contact['id']}"
            display_name = contact.get("name") or cust_phone
            cid, lid = contact["id"], None
            cname, lname = contact.get("name"), None
        elif lead:
            key = f"lead_{lead['id']}"
            display_name = lead.get("name") or cust_phone
            cid, lid = None, lead["id"]
            cname, lname = None, lead.get("name")
        else:
            key = f"phone_{cust_phone}"
            display_name = cust_phone
            cid, lid, cname, lname = None, None, None, None

        if key not in convos:
            convos[key] = Conversation(
                key=key,
                display_name=display_name,
                customer_phone=cust_phone,
                contact_id=cid,
                lead_id=lid,
            )

        msg = Message(
            record_id=rec.get("id", ""),
            sms_type=sms_type,
            sent_via=sent_via,
            created_time=_parse_dt(rec["Created_Time"]),
            content=rec.get("ringcentralbulksmsextensionforzohocrm__SMS"),
            from_number=from_num,
            to_number=to_num,
            contact_id=cid,
            contact_name=cname,
            lead_id=lid,
            lead_name=lname,
        )
        convos[key].messages.append(msg)

    # Sort messages within each conversation chronologically
    for convo in convos.values():
        convo.messages.sort(key=lambda m: m.created_time)

    return list(convos.values())


# ---------------------------------------------------------------------------
# AI escalation analysis (optional, requires ANTHROPIC_API_KEY)
# ---------------------------------------------------------------------------

def ai_escalation_summary(convo: Conversation) -> Optional[str]:
    """
    Ask Claude to summarize why this conversation needs escalation.
    Returns a short string, or None if AI is unavailable.
    """
    if not config.ANTHROPIC_API_KEY:
        return None
    try:
        import anthropic
        transcript_lines = []
        for m in convo.messages[-20:]:  # last 20 messages for context
            direction = "PATIENT" if m.is_inbound else "TEAM"
            text = m.content or "(no text)"
            ts = m.created_time.strftime("%Y-%m-%d %H:%M UTC")
            transcript_lines.append(f"[{ts}] {direction}: {text}")

        transcript = "\n".join(transcript_lines)
        prompt = (
            "You are an assistant for a plastic surgery practice (Goals Plastic Surgery). "
            "Review the following SMS conversation and identify if it needs escalation.\n\n"
            f"CONVERSATION:\n{transcript}\n\n"
            "In 1-2 sentences, explain what the patient needs and which department should handle it "
            "(Billing, Pre-Op, Scheduling, or a Manager). Be concise and clinical."
        )

        client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
        response = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=150,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.content[0].text.strip()
    except Exception as exc:
        logger.warning("AI escalation analysis failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Summary stats
# ---------------------------------------------------------------------------

@dataclass
class AnalysisSummary:
    total_conversations: int
    total_messages: int
    needs_reply: list[Conversation]
    needs_escalation: list[Conversation]
    all_conversations: list[Conversation]

    @property
    def billing_escalations(self) -> list[Conversation]:
        return [c for c in self.needs_escalation if "billing" in c.escalation_flags]

    @property
    def pre_op_escalations(self) -> list[Conversation]:
        return [c for c in self.needs_escalation if "pre_op" in c.escalation_flags]

    @property
    def scheduling_escalations(self) -> list[Conversation]:
        return [c for c in self.needs_escalation if "scheduling" in c.escalation_flags]

    @property
    def manager_escalations(self) -> list[Conversation]:
        return [c for c in self.needs_escalation if "manager" in c.escalation_flags]


def analyze(records: list[dict]) -> AnalysisSummary:
    conversations = build_conversations(records)

    needs_reply = sorted(
        [c for c in conversations if c.needs_reply],
        key=lambda c: c.hours_waiting,
        reverse=True,
    )
    needs_escalation = sorted(
        [c for c in conversations if c.needs_escalation],
        key=lambda c: c.hours_waiting,
        reverse=True,
    )
    all_sorted = sorted(
        [c for c in conversations if c.last_inbound],
        key=lambda c: c.last_inbound.created_time,
        reverse=True,
    )

    return AnalysisSummary(
        total_conversations=len(conversations),
        total_messages=sum(c.total_messages for c in conversations),
        needs_reply=needs_reply,
        needs_escalation=needs_escalation,
        all_conversations=all_sorted,
    )
