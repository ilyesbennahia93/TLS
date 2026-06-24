"""
Attaches to a Playwright page and captures XHR/fetch calls that look like
slot-availability checks. After the user navigates to the appointment page,
saves the best candidate as data/api_template.json for lightweight replay.
"""

import json
from pathlib import Path
from loguru import logger

API_TEMPLATE_FILE = Path("data/api_template.json")

_SLOT_KEYWORDS = [
    "slot", "appointment", "rdv", "disponib", "available",
    "calendar", "booking", "agenda", "timeslot", "créneau",
]
_STATIC_EXTENSIONS = (".css", ".js", ".png", ".jpg", ".gif", ".ico", ".woff", ".svg", ".map", ".ttf")
_DROP_HEADERS = {"host", "content-length", "connection", "accept-encoding", "origin", "referer"}


class APIInterceptor:
    def __init__(self):
        self._candidates: list[dict] = []

    def attach(self, page):
        """Call once right after page creation."""
        page.on("response", self._handle_response)

    def _handle_response(self, response):
        url = response.url
        request = response.request

        if request.resource_type not in ("xhr", "fetch"):
            return
        if any(url.lower().endswith(ext) for ext in _STATIC_EXTENSIONS):
            return
        if not any(kw in url.lower() for kw in _SLOT_KEYWORDS):
            return

        try:
            content_type = response.headers.get("content-type", "")
            if "json" not in content_type:
                return

            body_bytes = response.body()
            preview = body_bytes.decode("utf-8", errors="replace")[:600]

            self._candidates.append({
                "url": url,
                "method": request.method,
                "headers": {k: v for k, v in request.headers.items() if k.lower() not in _DROP_HEADERS},
                "post_data": request.post_data,
                "status": response.status,
                "preview": preview,
            })
            logger.debug(f"Captured: {request.method} {url} → {response.status}")

        except Exception as e:
            logger.debug(f"Could not capture {url}: {e}")

    def save_best(self) -> bool:
        """Score candidates and save the best one. Returns True if saved."""
        if not self._candidates:
            logger.warning("No slot-API calls intercepted during this session")
            return False

        scored = sorted(self._candidates, key=_score, reverse=True)
        best = scored[0]

        logger.info(f"Best API candidate: {best['method']} {best['url']}")
        logger.debug(f"Preview: {best['preview'][:200]}")

        template = {
            "url": best["url"],
            "method": best["method"],
            "headers": best["headers"],
            "post_data": best["post_data"],
            # Store all candidates so user can inspect / pick a different one
            "all_candidates": [
                {"score": _score(c), "method": c["method"], "url": c["url"], "preview": c["preview"][:120]}
                for c in scored
            ],
        }

        API_TEMPLATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        API_TEMPLATE_FILE.write_text(json.dumps(template, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.success(f"API template saved → {API_TEMPLATE_FILE}")
        return True


def template_exists() -> bool:
    return API_TEMPLATE_FILE.exists() and API_TEMPLATE_FILE.stat().st_size > 10


def _score(c: dict) -> int:
    score = 0
    url_lower = c["url"].lower()
    preview_lower = c["preview"].lower()

    for kw in _SLOT_KEYWORDS:
        if kw in url_lower:
            score += 2

    for kw in ("slot", "available", "disponible", "date", "count", "total", "result"):
        if kw in preview_lower:
            score += 1

    if c["method"] == "GET":
        score += 1
    if c["status"] == 200:
        score += 3

    return score
