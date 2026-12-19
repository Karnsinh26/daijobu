"""Per-business settings, so any owner anywhere in the world can run Daijobu.
Set these in .env: BUSINESS_NAME, BUSINESS_COUNTRY (ISO code: US, GB, CN, AE, IN, JP…),
BUSINESS_SUBDIV (optional state/province), BUSINESS_TZ (IANA zone, e.g. Asia/Shanghai)."""
import os
from zoneinfo import ZoneInfo

NAME = os.getenv("BUSINESS_NAME", "Sunrise Dental Clinic")
COUNTRY = os.getenv("BUSINESS_COUNTRY", "IN")
SUBDIV = os.getenv("BUSINESS_SUBDIV") or None
TZ = ZoneInfo(os.getenv("BUSINESS_TZ", "Asia/Kolkata"))

FALLBACK_LINE = ("I'll ask the owner about this and get back to you. "
                 "Nice to meet you, have a good day. Bye!")
