"""Read-only AWC Secrets Service inventory helpers."""

import json
import time
from urllib.parse import urlencode

from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApiError


def secret_is_owned(api, name):
    offset = 0
    expected_total = None
    found = False
    for _ in range(1000):
        query = urlencode({"limit": 50, "offset": offset, "include_shared": "true"})
        for attempt in range(4):
            status, _, content = api._raw_request("GET", "/api/v1/secret-service/secrets?" + query)
            if status != 503 or attempt == 3:
                break
            time.sleep(1)
        if status != 200:
            raise AwcApiError("AWC Secrets Service inventory returned HTTP %d." % status)
        try:
            response = json.loads(content)
        except (ValueError, UnicodeError):
            raise AwcApiError("AWC returned invalid Secrets Service inventory.") from None
        if not isinstance(response, dict):
            raise AwcApiError("AWC returned invalid Secrets Service inventory.")
        data, pagination = response.get("data"), response.get("pagination")
        if (
            not isinstance(data, list)
            or not isinstance(pagination, dict)
            or type(pagination.get("limit")) is not int
            or pagination["limit"] < 1
            or type(pagination.get("offset")) is not int
            or pagination["offset"] != offset
            or type(pagination.get("total")) is not int
            or pagination["total"] < offset
            or (expected_total is not None and pagination["total"] != expected_total)
            or len(data) > pagination["limit"]
            or offset + len(data) > pagination["total"]
            or (not data and offset < pagination["total"])
        ):
            raise AwcApiError("AWC returned incomplete or inconsistent Secrets Service inventory.")
        expected_total = pagination["total"]
        for item in data:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
                raise AwcApiError("AWC returned an invalid Secrets Service identity.")
            if item["name"] == name:
                if found or item.get("owned") is not True:
                    raise AwcApiError("The Vault verification secret is ambiguous or not owned by this identity.")
                found = True
        offset += len(data)
        if offset == expected_total:
            return found
    raise AwcApiError("AWC Secrets Service inventory exceeded the safe pagination limit.")
