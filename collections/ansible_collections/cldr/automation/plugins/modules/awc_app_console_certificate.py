#!/usr/bin/python
"""Read a verified AWC Console certificate for marketplace configuration."""

DOCUMENTATION = r"""
---
module: awc_app_console_certificate
short_description: Retrieve the verified Console TLS certificate
description:
  - Verifies the Console hostname and certificate chain before returning the leaf certificate.
options:
  api_url:
    type: str
    required: true
    description: HTTPS Console origin.
  ca_path:
    type: path
    description: Optional trusted CA bundle.
author:
  - CCF and AWC automation contributors
"""

import base64
import socket
import ssl
from urllib.parse import urlsplit

from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(
        argument_spec={"api_url": {"type": "str", "required": True}, "ca_path": {"type": "path"}},
        supports_check_mode=True,
    )
    try:
        url = urlsplit(module.params["api_url"])
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError("Invalid origin")
        context = ssl.create_default_context(cafile=module.params["ca_path"] or None)
        with socket.create_connection((url.hostname, url.port or 443), timeout=30) as connection:
            with context.wrap_socket(connection, server_hostname=url.hostname) as tls:
                pem = ssl.DER_cert_to_PEM_cert(tls.getpeercert(binary_form=True))
    except (OSError, ValueError):
        module.fail_json(msg="Unable to retrieve a verified AWC Console certificate; check the URL, CA and connectivity.")
    module.exit_json(changed=False, certificate_base64=base64.b64encode(pem.encode("ascii")).decode("ascii"))


if __name__ == "__main__":
    main()
