"""Desktop auth configuration.

Point USQLC_API_URL at the FastAPI backend (local dev or the VPS).
"""

import logging
import os
import sys

logger = logging.getLogger(__name__)

_DEFAULT_DEV_API_URL = "http://localhost:8000"
API_BASE_URL = os.environ.get("USQLC_API_URL", "").strip()

if not API_BASE_URL:
    if getattr(sys, "frozen", False):
        logger.warning(
            "USQLC_API_URL is not set in this packaged build; auth requests are unconfigured."
        )
    else:
        API_BASE_URL = _DEFAULT_DEV_API_URL
