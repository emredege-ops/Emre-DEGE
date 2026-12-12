import os
from dotenv import load_dotenv

load_dotenv()

ANTHROPIC_API_KEY    = os.environ.get("ANTHROPIC_API_KEY", "")
TWILIO_ACCOUNT_SID   = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN    = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_WHATSAPP_FROM = os.environ.get("TWILIO_WHATSAPP_FROM", "")
OWNER_WHATSAPP       = os.environ.get("OWNER_WHATSAPP", "")
MIZAN_KLASOR         = os.environ.get("MIZAN_KLASOR", "")


def twilio_eksikleri() -> list[str]:
    """WhatsApp sunucusu için eksik .env değişkenlerini döner."""
    return [k for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
                        "TWILIO_WHATSAPP_FROM", "OWNER_WHATSAPP")
            if not os.environ.get(k)]
