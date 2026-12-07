#!/usr/bin/env python3
"""
Standardized 2-tier WhatsApp notification helper for portfolio-infra workflows:
  - *[ESTADO-WEBS]*
  - *[BASES-DE-DATOS]*
  - *[COSTOS-CLOUD]*
Supports Green-API (`<idInstance>:<apiTokenInstance>` or `GREENAPI_*` env vars),
CallMeBot (numeric key), and TextMeBot fallback.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
import urllib.request

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("notify_whatsapp")


def detect_trigger_label() -> str:
    ev = os.getenv("GITHUB_EVENT_NAME", "").strip().lower()
    if ev == "schedule":
        return "Automático"
    return "Manual"


def _format_greenapi_chat_id(recipient: str) -> str:
    if "@" in recipient:
        return recipient
    clean_phone = recipient.lstrip("+").replace(" ", "").replace("-", "")
    return f"{clean_phone}@c.us"


def _resolve_greenapi_credentials(api_key: str) -> tuple[str, str, str] | None:
    id_instance = os.getenv("GREENAPI_ID_INSTANCE", "").strip()
    token_instance = os.getenv("GREENAPI_API_TOKEN", "").strip()
    api_url = os.getenv("GREENAPI_API_URL", "").strip().rstrip("/")

    if ":" in api_key and not (id_instance and token_instance):
        parts = api_key.split(":", 1)
        if parts[0].strip().isdigit() and parts[1].strip():
            id_instance = parts[0].strip()
            token_instance = parts[1].strip()

    if not (id_instance and token_instance):
        return None

    if not api_url:
        prefix = id_instance[:4] if len(id_instance) >= 4 else "7103"
        api_url = f"https://{prefix}.api.greenapi.com"
    return api_url, id_instance, token_instance


def send_whatsapp_notification(message: str, max_retries: int = 3) -> bool:
    """
    Send `message` via Green-API (recommended permanent free Developer tier), CallMeBot, or TextMeBot:
      - WHATSAPP_PHONE: WhatsApp Group JID (`120363...@g.us`) OR phone number (`+4177...`)
      - WHATSAPP_APIKEY: `<idInstance>:<apiTokenInstance>` for Green-API (or numeric CallMeBot key)
    Returns True if delivered, False otherwise.
    """
    recipient = os.getenv("WHATSAPP_PHONE", "").strip()
    if not recipient:
        logger.info("WHATSAPP_PHONE not configured; skipping WhatsApp dispatch.")
        return False

    api_key = (
        os.getenv("WHATSAPP_APIKEY", "").strip()
        or os.getenv("WHATSAPP_CALLMEBOT_APIKEY", "").strip()
    )
    green_creds = _resolve_greenapi_credentials(api_key)

    if green_creds is not None:
        api_url, id_instance, token_instance = green_creds
        chat_id = _format_greenapi_chat_id(recipient)
        url = f"{api_url}/waInstance{id_instance}/sendMessage/{token_instance}"
        payload = json.dumps({"chatId": chat_id, "message": message}).encode("utf-8")

        for attempt in range(1, max_retries + 1):
            try:
                req = urllib.request.Request(
                    url,
                    data=payload,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "PortfolioInfraNotifier/2.0",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=25) as resp:
                    body = resp.read().decode("utf-8", errors="ignore").strip()
                    parsed = json.loads(body) if body.startswith("{") else {}
                    ok = (200 <= resp.status < 300) and bool(parsed.get("idMessage"))
                    logger.info(
                        "WhatsApp notification via Green-API: HTTP %s (ok=%s) idMessage=%s",
                        resp.status,
                        ok,
                        parsed.get("idMessage", body[:120]),
                    )
                    if ok:
                        return True
            except Exception as exc:
                logger.error("Attempt %d/%d failed via Green-API: %s", attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(5)
        return False

    if not api_key:
        logger.warning("WHATSAPP_PHONE is set, but WHATSAPP_APIKEY / GREENAPI credentials were not found.")
        return False

    encoded_msg = urllib.parse.quote(message)
    if not api_key.isdigit():
        if "@g.us" in recipient:
            formatted_recipient = recipient
        else:
            clean_phone = recipient.lstrip("+").replace(" ", "").replace("-", "")
            formatted_recipient = urllib.parse.quote(f"+{clean_phone}")
        url = (
            f"https://api.textmebot.com/send.php?"
            f"recipient={formatted_recipient}&apikey={urllib.parse.quote(api_key)}"
            f"&text={encoded_msg}&json=yes"
        )
        provider_name = "TextMeBot"
    else:
        clean_phone = recipient.lstrip("+").replace(" ", "").replace("-", "")
        url = (
            f"https://api.callmebot.com/whatsapp.php?"
            f"phone={clean_phone}&text={encoded_msg}&apikey={api_key}"
        )
        provider_name = "CallMeBot"

    for attempt in range(1, max_retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                body = resp.read().decode("utf-8", errors="ignore").strip()
                if provider_name == "TextMeBot":
                    try:
                        parsed = json.loads(body)
                        ok = parsed.get("status") == "success"
                        comment = str(parsed.get("comment", ""))
                    except Exception:
                        ok = "Success" in body or "success" in body
                        comment = body
                    if not ok and ("wait" in comment.lower() or "limit" in comment.lower()) and attempt < max_retries:
                        time.sleep(9)
                        continue
                else:
                    ok = 200 <= resp.status < 300
                logger.info("WhatsApp notification via %s: HTTP %s (ok=%s) body=%s", provider_name, resp.status, ok, body[:140])
                return ok
        except Exception as exc:
            logger.error("Attempt %d/%d failed to send WhatsApp via %s: %s", attempt, max_retries, provider_name, exc)
            if attempt < max_retries:
                time.sleep(5)
    return False
