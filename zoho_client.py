import time
import logging
import requests
from typing import Optional
import config

logger = logging.getLogger(__name__)


class ZohoAuthError(Exception):
    pass


class ZohoClient:
    def __init__(self):
        self._access_token: Optional[str] = None
        self._token_expiry: float = 0

    def _ensure_token(self):
        if time.time() >= self._token_expiry - 60:
            self._refresh_token()

    def _refresh_token(self):
        if not all([config.ZOHO_CLIENT_ID, config.ZOHO_CLIENT_SECRET, config.ZOHO_REFRESH_TOKEN]):
            raise ZohoAuthError(
                "Missing Zoho credentials. Set ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET, "
                "and ZOHO_REFRESH_TOKEN in your .env file."
            )
        resp = requests.post(
            f"{config.ZOHO_ACCOUNTS_URL}/oauth/v2/token",
            params={
                "refresh_token": config.ZOHO_REFRESH_TOKEN,
                "client_id": config.ZOHO_CLIENT_ID,
                "client_secret": config.ZOHO_CLIENT_SECRET,
                "grant_type": "refresh_token",
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if "access_token" not in data:
            raise ZohoAuthError(f"Token refresh failed: {data}")
        self._access_token = data["access_token"]
        self._token_expiry = time.time() + data.get("expires_in", 3600)
        logger.debug("Zoho access token refreshed.")

    def _get(self, path: str, params: dict = None) -> dict:
        self._ensure_token()
        url = f"{config.ZOHO_API_DOMAIN}/crm/v3/{path}"
        resp = requests.get(
            url,
            headers={"Authorization": f"Zoho-oauthtoken {self._access_token}"},
            params=params or {},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def get_all_sms_records(self, max_records: int = 10000) -> list[dict]:
        """Fetch all SMS records from the HelloSend History module, paginated."""
        all_records: list[dict] = []
        page_token: Optional[str] = None

        while len(all_records) < max_records:
            params = {
                "fields": config.SMS_FIELDS,
                "sort_by": "Created_Time",
                "sort_order": "asc",
                "per_page": 200,
            }
            if page_token:
                params["page_token"] = page_token

            data = self._get(config.SMS_MODULE, params)
            records = data.get("data", [])
            all_records.extend(records)

            info = data.get("info", {})
            if not info.get("more_records"):
                break
            page_token = info.get("next_page_token")
            if not page_token:
                break

        logger.info("Fetched %d SMS records total.", len(all_records))
        return all_records
