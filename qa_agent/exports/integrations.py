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
from urllib.request import Request, urlopen

from qa_agent.core.models import RunResult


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
        "text": f"QA run {result.run_id} completed with {len(result.findings)} finding(s).",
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
            messages.append(f"Sent QA notification to webhook: {webhook.split('?')[0]}")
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
            "text": {"type": "plain_text", "text": f"{status_emoji} QA Run: {result.request.application_name}"},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Run ID:*\n`{result.run_id}`"},
                {"type": "mrkdwn", "text": f"*Status:*\n{result.status}"},
                {"type": "mrkdwn", "text": f"*Findings:*\n{len(result.findings)} total ({len(crit_high)} critical/high)"},
                {"type": "mrkdwn", "text": f"*A11y Score:*\n{result.accessibility_score:.0f}/100"},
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
        {"title": "A11y Score", "value": f"{result.accessibility_score:.0f}/100"},
    ]

    body: list[dict] = [
        {
            "type": "TextBlock",
            "text": f"{status_icon} QA Run: {result.request.application_name}",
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
    """Send an HTML QA summary email via SMTP (TLS)."""
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    crit_high = [f for f in result.findings if f.severity.value in {"Critical", "High"}]
    subject = (
        f"[QA] {'⚠ Issues Found' if crit_high else '✓ Passed'} — "
        f"{result.request.application_name} ({result.run_id})"
    )

    rows = "".join(
        f"<tr><td>{f.id}</td><td style='color:{'red' if f.severity.value in {'Critical','High'} else 'orange'}'>"
        f"{f.severity.value}</td><td>{f.module}</td><td>{f.title}</td></tr>"
        for f in result.findings[:30]
    ) or "<tr><td colspan='4'>No findings.</td></tr>"

    html = f"""
    <html><body style='font-family:sans-serif'>
    <h2>QA Run Report: {result.request.application_name}</h2>
    <table border='0' cellpadding='4'>
      <tr><td><b>Run ID</b></td><td><code>{result.run_id}</code></td></tr>
      <tr><td><b>Status</b></td><td>{result.status}</td></tr>
      <tr><td><b>Environment</b></td><td>{result.request.environment}</td></tr>
      <tr><td><b>Pages</b></td><td>{len(result.pages)}</td></tr>
      <tr><td><b>Findings</b></td><td>{len(result.findings)} ({len(crit_high)} critical/high)</td></tr>
      <tr><td><b>A11y Score</b></td><td>{result.accessibility_score:.0f}/100</td></tr>
    </table>
    <h3>Findings</h3>
    <table border='1' cellpadding='6' cellspacing='0'>
      <thead><tr><th>ID</th><th>Severity</th><th>Module</th><th>Title</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
    </body></html>
    """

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
    with urlopen(request, timeout=15) as response:
        if response.status >= 300:
            raise RuntimeError(f"HTTP {response.status}")
