"""Explicitly configured outbound notifications and issue publishing.

Supported channels:
  - Generic webhook (POST JSON)
  - Slack Incoming Webhook (Block Kit message)
  - Microsoft Teams Incoming Webhook (Adaptive Card)
  - Email via SMTP (stdlib smtplib, no extra dependencies)
  - Jira webhook (existing)
"""
from __future__ import annotations

import json
import os
from html import escape
from urllib.request import Request

from qa_agent.core.brand import FULL_NAME, PRODUCT_NAME
from qa_agent.core.models import RunResult
from qa_agent.logic.guarded_http import guarded_urlopen


# ---------------------------------------------------------------------------
# Main entry-point called from agent.py
# ---------------------------------------------------------------------------

def publish_notifications(result: RunResult) -> list[str]:
    messages: list[str] = []

    # ── Slack (if SLACK_WEBHOOK_URL env var or explicit webhook URL set) ──────
    slack_url = os.environ.get("SLACK_WEBHOOK_URL", "")
    if slack_url:
        try:
            send_slack(slack_url, result)
            messages.append(f"Slack notification sent to configured webhook.")
        except Exception as exc:
            messages.append(f"Slack webhook failed: {exc}")

    # ── Microsoft Teams ────────────────────────────────────────────────────────
    teams_url = os.environ.get("TEAMS_WEBHOOK_URL", "")
    if teams_url:
        try:
            send_teams(teams_url, result)
            messages.append("Microsoft Teams notification sent.")
        except Exception as exc:
            messages.append(f"Teams webhook failed: {exc}")

    # ── Email via SMTP ─────────────────────────────────────────────────────────
    smtp_host = os.environ.get("QA_SMTP_HOST", "")
    if smtp_host:
        try:
            send_email(
                smtp_host=smtp_host,
                smtp_port=int(os.environ.get("QA_SMTP_PORT", "587")),
                smtp_user=os.environ.get("QA_SMTP_USER", ""),
                smtp_password=os.environ.get("QA_SMTP_PASSWORD", ""),
                to_addresses=os.environ.get("QA_EMAIL_TO", "").split(","),
                result=result,
            )
            messages.append("Email notification sent via SMTP.")
        except Exception as exc:
            messages.append(f"Email notification failed: {exc}")

    # ── Generic webhooks (from RunRequest.notification_webhooks) ───────────────
    payload = {
        "text": f"{PRODUCT_NAME}: test run {result.run_id} completed with {len(result.findings)} finding(s).",
        "run_id": result.run_id,
        "status": result.status,
        "accessibility_score": result.accessibility_score,
        "findings": [
            finding.title
            for finding in result.findings
            if finding.severity.value in {"Critical", "High"}
        ],
    }
    for webhook in result.request.notification_webhooks:
        try:
            _post_json(webhook, payload)
            messages.append(f"Sent notification to webhook: {webhook.split('?')[0]}")
        except Exception as exc:
            messages.append(f"Notification webhook failed: {exc}")

    # ── Jira (from RunRequest.jira_webhook_url) ────────────────────────────────
    if result.request.jira_webhook_url:
        try:
            _post_json(
                result.request.jira_webhook_url,
                {
                    "run": result.to_dict(),
                    "high_priority_findings": [
                        finding.id
                        for finding in result.findings
                        if finding.priority == "P1"
                    ],
                },
            )
            messages.append("Sent configured Jira issue-creation webhook.")
        except Exception as exc:
            messages.append(f"Jira webhook failed: {exc}")

    return messages


# ---------------------------------------------------------------------------
# Slack Incoming Webhook (Block Kit)
# ---------------------------------------------------------------------------

def send_slack(webhook_url: str, result: RunResult) -> None:
    """Send a rich Slack Block Kit message to an Incoming Webhook URL."""
    crit_high = [f for f in result.findings if f.severity.value in {"Critical", "High"}]
    status_emoji = ":white_check_mark:" if result.status == "completed" and not crit_high else ":x:"
    color = "good" if not crit_high else "danger"

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"{status_emoji} {PRODUCT_NAME} test: {result.request.application_name}"},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Run ID:*\n`{result.run_id}`"},
                {"type": "mrkdwn", "text": f"*Status:*\n{result.status}"},
                {"type": "mrkdwn", "text": f"*Findings:*\n{len(result.findings)} total ({len(crit_high)} critical/high)"},
                {"type": "mrkdwn", "text": f"*A11y Score:*\n{_accessibility(result)}"},
                {"type": "mrkdwn", "text": f"*Pages:*\n{len(result.pages)}"},
                {"type": "mrkdwn", "text": f"*Environment:*\n{result.request.environment}"},
            ],
        },
    ]

    if crit_high:
        bullet_list = "\n".join(
            f"• [{f.severity.value}] {f.title}" for f in crit_high[:8]
        )
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Top Issues:*\n{bullet_list}"},
        })

    blocks.append({"type": "divider"})

    _post_json(webhook_url, {"attachments": [{"color": color, "blocks": blocks}]})


# ---------------------------------------------------------------------------
# Microsoft Teams Incoming Webhook (Adaptive Card)
# ---------------------------------------------------------------------------

def send_teams(webhook_url: str, result: RunResult) -> None:
    """Send a Microsoft Teams message via an Incoming Webhook using Adaptive Cards."""
    crit_high = [f for f in result.findings if f.severity.value in {"Critical", "High"}]
    status_icon = "✅" if result.status == "completed" and not crit_high else "❌"

    facts = [
        {"title": "Run ID", "value": result.run_id},
        {"title": "Status", "value": result.status},
        {"title": "Environment", "value": result.request.environment},
        {"title": "Pages Explored", "value": str(len(result.pages))},
        {"title": "Total Findings", "value": str(len(result.findings))},
        {"title": "Critical / High", "value": str(len(crit_high))},
        {"title": "A11y Score", "value": _accessibility(result)},
    ]

    body: list[dict] = [
        {
            "type": "TextBlock",
            "text": f"{status_icon} {PRODUCT_NAME} test: {result.request.application_name}",
            "weight": "Bolder",
            "size": "Large",
        },
        {
            "type": "FactSet",
            "facts": facts,
        },
    ]

    if crit_high:
        body.append({"type": "TextBlock", "text": "**Top Issues:**", "weight": "Bolder"})
        for f in crit_high[:5]:
            body.append({
                "type": "TextBlock",
                "text": f"• [{f.severity.value}] {f.title}",
                "wrap": True,
                "color": "Attention",
            })

    card = {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard",
                    "version": "1.4",
                    "body": body,
                },
            }
        ],
    }
    _post_json(webhook_url, card)


# ---------------------------------------------------------------------------
# Email via stdlib smtplib
# ---------------------------------------------------------------------------

def send_email(
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    to_addresses: list[str],
    result: RunResult,
) -> None:
    """Send an HTML summary of a run via SMTP (TLS)."""
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    crit_high = [f for f in result.findings if f.severity.value in {"Critical", "High"}]
    subject = (
        f"[{PRODUCT_NAME}] {'⚠ Issues Found' if crit_high else '✓ Passed' if result.status == 'completed' else result.status.capitalize()} — "
        f"{result.request.application_name} ({result.run_id})"
    )

    html = _email_body(result, len(crit_high))

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = ", ".join(to_addresses)
    msg.attach(MIMEText(html, "html"))

    to_addresses_clean = [a.strip() for a in to_addresses if a.strip()]
    if not to_addresses_clean:
        raise ValueError("No valid email recipients configured.")

    with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
        server.starttls()
        if smtp_user and smtp_password:
            server.login(smtp_user, smtp_password)
        server.sendmail(smtp_user, to_addresses_clean, msg.as_string())


def _email_body(result: RunResult, serious: int) -> str:
    """Titles and names come from the tested website, so everything is escaped. Mail programs need inline styles."""
    cell, head = "padding:7px 14px 7px 0;border-bottom:1px solid #dfe3e4;text-align:left;vertical-align:top", "color:#5f6872;font-weight:normal"
    facts = (
        ("Run ID", result.run_id), ("Status", result.status), ("Environment", result.request.environment), ("Pages", len(result.pages)),
        ("Findings", f"{len(result.findings)} ({serious} critical/high)"), ("A11y Score", _accessibility(result)),
    )
    tone = {"Critical": "#b32626", "High": "#963e10", "Medium": "#7f560a"}
    rows = "".join(
        f"<tr><td style='{cell}'>{escape(f.id)}</td><td style='{cell};color:{tone.get(f.severity.value, '#5f6872')}'><b>{f.severity.value}</b></td>"
        f"<td style='{cell}'>{escape(f.module)}</td><td style='{cell}'>{escape(f.title)}</td></tr>"
        for f in result.findings[:30]
    ) or f"<tr><td colspan='4' style='{cell}'>No findings.</td></tr>"
    return f"""
    <html><body style='margin:0;padding:28px;background:#ffffff;color:#14171a;font:14px/1.5 Segoe UI,Arial,sans-serif'>
    <p style='margin:0 0 20px;padding-bottom:14px;border-bottom:1px solid #dfe3e4;font-size:17px;letter-spacing:2px'><b>{PRODUCT_NAME}</b></p>
    <h2 style='margin:0 0 10px;font-size:22px'>Test report: {escape(result.request.application_name)}</h2>
    <table cellpadding='0' cellspacing='0'>
      {"".join(f"<tr><td style='padding:3px 18px 3px 0;color:#5f6872'>{name}</td><td>{escape(str(value))}</td></tr>" for name, value in facts)}
    </table>
    <h3 style='margin:26px 0 6px;font-size:16px'>Findings</h3>
    <table cellpadding='0' cellspacing='0' width='100%'>
      <thead><tr>{"".join(f"<th style='{cell};{head}'>{name}</th>" for name in ("ID", "Severity", "Module", "Title"))}</tr></thead>
      <tbody>{rows}</tbody>
    </table>
    <p style='margin:26px 0 0;color:#5f6872;font-size:12px'>{FULL_NAME}</p>
    </body></html>
    """


def _accessibility(result: RunResult) -> str:
    return f"{result.accessibility_score:.0f}/100" if result.accessibility_score is not None else "N/A"


# ---------------------------------------------------------------------------
# Internal: low-level JSON POST
# ---------------------------------------------------------------------------

def _post_json(url: str, payload: dict) -> None:
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with guarded_urlopen(request, timeout=15) as response:
        if response.status >= 300:
            raise RuntimeError(f"HTTP {response.status}")
