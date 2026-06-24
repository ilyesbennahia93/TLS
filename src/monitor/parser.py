import json
import re
from loguru import logger

_NO_SLOT_TEXT = [
    "aucun cr", "aucun rendez-vous", "pas de cr", "pas de rendez-vous",
    "non disponible", "no appointment", "no slot", "complet", "indisponible",
    "fermé", "currently unavailable", "no available",
]
_SLOT_TEXT = [
    "lectionnez une date", "hoisissez un cr",
    "rendez-vous disponible", "disponible", "select a date", "choose a slot",
]


def parse_html(html: str, final_url: str = "") -> tuple[bool | None, str]:
    if final_url and any(kw in final_url.lower() for kw in ["login", "signin", "register"]):
        return None, "session_expired"

    lower = html.lower()

    if "just a moment" in lower or (final_url and "__cf_chl" in final_url):
        return None, "cloudflare_blocked"

    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.DOTALL
    )
    if match:
        try:
            data = json.loads(match.group(1))
            result = _scan_nextjs(data)
            if result is not None:
                return result
            logger.debug("__NEXT_DATA__ found but no clear availability signal")
        except json.JSONDecodeError:
            logger.debug("Could not parse __NEXT_DATA__ JSON")

    for phrase in _NO_SLOT_TEXT:
        if phrase in lower:
            return False, f"text: {phrase}"

    for phrase in _SLOT_TEXT:
        if phrase in lower:
            return True, f"text: {phrase}"

    snippet = (
        html[max(0, lower.find("appointment") - 100):lower.find("appointment") + 200]
        if "appointment" in lower else html[:300]
    )
    logger.warning(f"Ambiguous content. URL={final_url}  size={len(html)}  snippet={snippet[:150]}")
    return None, "ambiguous"


def _scan_nextjs(data, depth: int = 0) -> tuple[bool, str] | None:
    if depth > 10:
        return None
    if isinstance(data, dict):
        for key, val in data.items():
            key_lower = key.lower()
            if key_lower in ("available", "disponible", "isavailable", "hasslots", "hasavailability"):
                if isinstance(val, bool):
                    return val, f"nextjs.{key}={val}"
            if key_lower in ("slots", "availabledates", "availabilities", "dates", "créneaux", "timeslots"):
                if isinstance(val, list):
                    return (True, f"nextjs.{key}[{len(val)}]") if val else (False, f"nextjs.{key}=[]")
                if isinstance(val, int):
                    return (True, f"nextjs.{key}={val}") if val > 0 else (False, f"nextjs.{key}=0")
            if key_lower in ("count", "total", "availablecount", "nbdisponible", "nb_disponible"):
                if isinstance(val, int):
                    return (True, f"nextjs.{key}={val}") if val > 0 else (False, f"nextjs.{key}=0")
            if isinstance(val, (dict, list)):
                result = _scan_nextjs(val, depth + 1)
                if result is not None:
                    return result
    elif isinstance(data, list):
        for item in data:
            result = _scan_nextjs(item, depth + 1)
            if result is not None:
                return result
    return None
