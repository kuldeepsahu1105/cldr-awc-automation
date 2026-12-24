"""Shared, TLS-verified AWC Console API client for collection modules."""

import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit

from ansible.module_utils.urls import open_url

from ansible_collections.cldr.automation.plugins.module_utils.awc_credentials import (
    AwcCredentialError,
    AwcCredentialStore,
)


class AwcApiError(Exception):
    """Safe API error that never includes response bodies or credentials."""


class AwcApiStatusError(AwcApiError):
    """HTTP failure with a safe status code for explicit fallback handling."""

    def __init__(self, status):
        self.status = status
        super().__init__("AWC returned HTTP %d for the requested API operation." % status)


class AwcApi:
    def __init__(self, module):
        self.module = module
        self.params = module.params
        self.base_url = self.params["api_url"].rstrip("/")
        self.parsed_url = urlsplit(self.params["api_url"])
        self.ca_path = self.params.get("ca_path")
        self.token = self.params.get("token") or ""
        self.access_key_created = False

        if (
            self.parsed_url.scheme != "https"
            or not self.parsed_url.hostname
            or self.parsed_url.username
            or self.parsed_url.password
            or self.parsed_url.path not in ("", "/")
            or self.parsed_url.query
            or self.parsed_url.fragment
        ):
            raise AwcApiError("Provide an HTTPS AWC Console origin.")

        client_id = self.params.get("client_id") or ""
        client_secret = self.params.get("client_secret") or ""
        if bool(client_id) != bool(client_secret):
            raise AwcApiError("Provide both AWC client ID and client secret, or neither.")
        admin_username = self.params.get("admin_username") or ""
        admin_password = self.params.get("admin_password") or ""
        if bool(admin_username) != bool(admin_password):
            raise AwcApiError("Provide both AWC admin username and password, or neither.")
        if not self.token and not (client_id and client_secret) and not (admin_username and admin_password):
            raise AwcApiError("Provide an AWC bearer token, client credentials, or admin credentials.")

    def _raw_request(self, method, path, body=None, *, form_data=None, basic_auth=None, headers=None):
        request_headers = {"Accept": "application/json"}
        if self.token:
            request_headers["Authorization"] = "Bearer " + self.token
        if headers:
            request_headers.update(headers)
        data = None
        if body is not None:
            request_headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        elif form_data is not None:
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = form_data.encode("ascii")
        try:
            response = open_url(
                self.base_url + path,
                data=data,
                headers=request_headers,
                method=method,
                timeout=60,
                validate_certs=True,
                ca_path=self.ca_path,
                url_username=basic_auth[0] if basic_auth else None,
                url_password=basic_auth[1] if basic_auth else None,
                force_basic_auth=bool(basic_auth),
                follow_redirects="none",
                unredirected_headers=["Authorization", "Cookie"],
                use_netrc=False,
            )
            with response:
                status = response.getcode()
                response_headers = response.headers
                content = response.read(8 * 1024 * 1024 + 1)
        except HTTPError as error:
            status = error.code
            response_headers = error.headers
            content = error.read(8 * 1024 * 1024 + 1)
        except (URLError, OSError, ValueError):
            raise AwcApiError("AWC request failed; check connectivity and TLS.") from None
        if len(content) > 8 * 1024 * 1024:
            raise AwcApiError("AWC returned an oversized response.")
        return status, response_headers, content

    def request(self, method, path, body=None, *, statuses=None, allow_list=False, headers=None):
        status, _, content = self._raw_request(method, path, body, headers=headers)
        if status not in (statuses or ((200,) if method == "GET" else (200, 202))):
            raise AwcApiStatusError(status)
        try:
            value = json.loads(content) if content else {}
        except (ValueError, UnicodeError):
            raise AwcApiError("AWC returned invalid JSON.") from None
        if not isinstance(value, dict) and not (allow_list and isinstance(value, list)):
            raise AwcApiError("AWC returned an invalid API response.")
        return status, value

    def authenticate(self):
        if self.token:
            return
        client_id = self.params.get("client_id") or ""
        client_secret = self.params.get("client_secret") or ""
        if client_id:
            self._get_access_token(client_id, client_secret, "/api/v1/auth/access-keys/token")
            return

        if self.module.check_mode:
            raise AwcApiError("Check mode cannot provision the AWC access key required for admin SSO.")
        try:
            with AwcCredentialStore(self.base_url, self.params["admin_username"]) as store:
                cached = store.load()
                if cached:
                    self._get_access_token(cached[0], cached[1], "/api/v0/auth/access-keys/token")
                    return
                credentials = self._create_sso_access_key(store)
                self._get_access_token(credentials["client_id"], credentials["client_secret"],
                                       "/api/v0/auth/access-keys/token")
        except AwcCredentialError as error:
            raise AwcApiError(str(error)) from None

    def _create_sso_access_key(self, store):
        status, headers, _ = self._raw_request("GET", "/")
        location = headers.get("Location")
        if status not in (301, 302, 303, 307, 308) or not location:
            raise AwcApiError("AWC did not provide the expected SSO redirect.")
        login_url = urlsplit(urljoin(self.base_url + "/", location))
        if (
            login_url.scheme != "https"
            or login_url.hostname != self.parsed_url.hostname
            or (login_url.port or 443) != (self.parsed_url.port or 443)
            or login_url.username
            or login_url.password
            or login_url.fragment
        ):
            raise AwcApiError("AWC SSO redirect must use the same HTTPS origin as the Console.")
        login_path = login_url.path or "/"
        if login_url.query:
            login_path += "?" + login_url.query
        status, headers, _ = self._raw_request(
            "POST",
            login_path,
            basic_auth=(self.params["admin_username"], self.params["admin_password"]),
        )
        cookies = headers.get_all("Set-Cookie") or []
        cookie = None
        for value in cookies:
            match = re.search(r"(?:^|;\s*)hadoop-jwt=([^;]+)", value)
            if match:
                cookie = match.group(1)
                break
        if status not in (200, 301, 302, 303) or not cookie:
            raise AwcApiError("AWC SSO authentication did not return a session cookie.")
        store.reserve()
        self.access_key_created = True
        status, credentials = self.request(
            "POST",
            "/api/v0/auth/access-keys/credentials",
            {"description": self.params.get("access_key_description") or "Ansible automation key"},
            statuses=(200, 201),
            headers={"Cookie": "hadoop-jwt=" + cookie},
        )
        if not isinstance(credentials.get("client_id"), str) or not credentials["client_id"]:
            raise AwcApiError("AWC did not return valid access-key credentials.")
        if not isinstance(credentials.get("client_secret"), str) or not credentials["client_secret"]:
            raise AwcApiError("AWC did not return valid access-key credentials.")
        store.save(credentials["client_id"], credentials["client_secret"])
        return credentials

    def _get_access_token(self, client_id, client_secret, path):
        status, _, content = self._raw_request(
            "POST",
            path,
            form_data="grant_type=client_credentials",
            basic_auth=(client_id, client_secret),
        )
        if status != 200:
            raise AwcApiError("AWC access-key authentication failed (HTTP %d)." % status)
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError):
            raise AwcApiError("AWC returned invalid access-key authentication data.") from None
        if not isinstance(result, dict) or not isinstance(result.get("access_token"), str) or not result["access_token"]:
            raise AwcApiError("AWC did not return a valid bearer token.")
        self.token = result["access_token"]
