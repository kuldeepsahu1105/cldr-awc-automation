#!/usr/bin/env python3
"""Prepare protected AWC OAuth artifacts for Kafka, NiFi and SSB clients."""

from __future__ import annotations

import argparse
import base64
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener


ISSUER = "http://knox.knox.svc.cluster.local:8443/gateway/knox-tokenexchange"
TOKEN_PATH = "/api/v0/auth/access-keys/token"
JWKS_PATH = "/gateway/knox-tokenexchange/knoxtoken/api/v1/jwks.json"
ACCESS_KEY_PATH = "/api/v0/auth/access-keys/credentials"
MAX_RESPONSE_BYTES = 1024 * 1024


class SafeError(RuntimeError):
    """Expected, safe-to-display utility error."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _origin(parsed):
    try:
        return parsed.scheme, parsed.hostname, parsed.port or 443
    except ValueError:
        return None


def _parse_console_url(value):
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise SafeError("Console URL contains an invalid host or port.") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise SafeError("Console URL must be an HTTPS origin without credentials, path, query, or fragment.")
    if not parsed.hostname.lower().startswith("console."):
        raise SafeError("Console hostname must use the documented console.<domain> form.")
    domain = parsed.hostname.split(".", 1)[1]
    label_pattern = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if not domain or any(not re.fullmatch(label_pattern, label) for label in domain.split(".")):
        raise SafeError("Console hostname contains an invalid domain.")
    if port is not None and not 1 <= port <= 65535:
        raise SafeError("Console URL port is out of range.")
    return parsed, domain


def _parse_broker_url(value):
    raw = value if "://" in value else "https://" + value
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        raise SafeError("Kafka broker contains an invalid host or port.") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise SafeError("Kafka broker must be an HTTPS host or origin without credentials, path, query, or fragment.")
    if port is not None and not 1 <= port <= 65535:
        raise SafeError("Kafka broker port is out of range.")
    return parsed


def _tls_context(ca_file):
    try:
        return ssl.create_default_context(cafile=ca_file or None)
    except (OSError, ssl.SSLError):
        raise SafeError("The configured CA bundle could not be loaded.") from None


def _read_private_file(path, label):
    try:
        info = os.lstat(path)
    except OSError:
        raise SafeError("%s is unavailable." % label) from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        raise SafeError("%s must be a regular owner-only file (mode 0600); symlinks are not allowed." % label)
    try:
        return Path(path).read_bytes()
    except OSError:
        raise SafeError("%s could not be read." % label) from None


def _read_env(path):
    _read_private_file(path, "AWC environment file")
    reader = Path(__file__).with_name("read-env.py")
    result = subprocess.run(
        [sys.executable, str(reader), str(path)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise SafeError("AWC environment file contains invalid or duplicate settings.")
    try:
        values = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise SafeError("AWC environment file could not be parsed.") from None
    for key in ("AWC_API_URL", "AWC_ADMIN_USERNAME", "AWC_ADMIN_PASSWORD", "AWC_CA_FILE"):
        if key in os.environ:
            values[key] = os.environ[key]
    return values


def _request(context, url, method="GET", body=None, headers=None, basic_auth=None, timeout=30):
    request_headers = {"Accept": "application/json"}
    if headers:
        request_headers.update(headers)
    data = body
    if body is not None and "Content-Type" not in request_headers:
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=request_headers, method=method)
    opener = build_opener(NoRedirect(), HTTPSHandler(context=context))
    if basic_auth:
        import urllib.request

        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, url, basic_auth[0], basic_auth[1])
        opener = build_opener(NoRedirect(), HTTPSHandler(context=context), urllib.request.HTTPBasicAuthHandler(manager))
    try:
        with opener.open(request, timeout=timeout) as response:
            status, response_headers, content = response.status, response.headers, response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        status, response_headers, content = error.code, error.headers, error.read(MAX_RESPONSE_BYTES + 1)
    except (OSError, URLError, ValueError):
        raise SafeError("AWC request failed; check Console connectivity and verified TLS.") from None
    if len(content) > MAX_RESPONSE_BYTES:
        raise SafeError("AWC returned an oversized response.")
    return status, response_headers, content


def _fetch_certificate(host, port, context):
    try:
        with socket.create_connection((host, port), timeout=15) as raw:
            with context.wrap_socket(raw, server_hostname=host) as connection:
                der = connection.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError):
        raise SafeError("TLS certificate retrieval failed; certificate verification remains enabled.") from None
    if not der:
        raise SafeError("The TLS server did not present a certificate.")
    return ssl.DER_cert_to_PEM_cert(der).encode("ascii")


def _metadata(console_url, context):
    parsed, domain = _parse_console_url(console_url)
    certificate = _fetch_certificate(parsed.hostname, parsed.port or 443, context)
    return {
        "jwks_url": "https://knox.%s%s" % (domain, JWKS_PATH),
        "issuer": ISSUER,
        "token_url": parsed.scheme + "://" + parsed.netloc + TOKEN_PATH,
        "console_ca_certificate_base64": base64.b64encode(certificate).decode("ascii"),
        "required_console_settings": [
            "Authentication On External Access must be enabled.",
            "External Access Enabled must be enabled.",
        ],
    }, certificate


def _get_hadoop_cookie(context, console_url, username, password):
    root = console_url.rstrip("/") + "/"
    status, headers, _ = _request(context, root, method="GET")
    location = headers.get("Location")
    if status not in (301, 302, 303, 307, 308) or not location:
        raise SafeError("AWC Console did not provide the expected SSO redirect.")
    login_url = urlsplit(urljoin(root, location))
    console = urlsplit(console_url)
    if _origin(login_url) != _origin(console) or login_url.username or login_url.password or login_url.fragment:
        raise SafeError("AWC SSO redirect must use the same verified HTTPS origin as the Console.")
    status, headers, _ = _request(
        context,
        login_url.geturl(),
        method="POST",
        body=b"",
        basic_auth=(username, password),
    )
    cookies = headers.get_all("Set-Cookie") or []
    for cookie in cookies:
        match = re.search(r"(?:^|;\s*)hadoop-jwt=([^;]+)", cookie)
        if match:
            if status not in (200, 301, 302, 303):
                break
            return match.group(1)
    raise SafeError("AWC SSO authentication did not return a session cookie.")


def _create_access_key(context, console_url, username, password, description):
    cookie = _get_hadoop_cookie(context, console_url, username, password)
    status, _, content = _request(
        context,
        console_url.rstrip("/") + ACCESS_KEY_PATH,
        method="POST",
        body=json.dumps({"description": description}).encode("utf-8"),
        headers={"Cookie": "hadoop-jwt=" + cookie},
    )
    if status not in (200, 201):
        raise SafeError("AWC access-key creation failed (HTTP %d)." % status)
    try:
        credentials = json.loads(content)
    except (ValueError, UnicodeError):
        raise SafeError("AWC returned invalid access-key data.") from None
    client_id, client_secret = credentials.get("client_id"), credentials.get("client_secret")
    if (
        not isinstance(client_id, str)
        or not client_id
        or not isinstance(client_secret, str)
        or not client_secret
        or any(ord(char) < 32 or ord(char) == 127 for char in client_id + client_secret)
    ):
        raise SafeError("AWC did not return usable access-key credentials.")
    return client_id, client_secret


def _ensure_output_dir(path):
    target = Path(path)
    try:
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.lstat(target)
    except OSError:
        raise SafeError("Output directory could not be created.") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise SafeError("Output directory must be a real owner-only directory (mode 0700).")
    return target


def _default_output_dir(identity):
    root = Path.home() / ".cldr-awc-automation"
    _ensure_output_dir(root)
    _ensure_output_dir(root / "oauth")
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return root / "oauth" / digest


def _require_new_files(directory, names):
    for name in names:
        path = directory / name
        if path.exists() or path.is_symlink():
            raise SafeError("Refusing to overwrite an existing OAuth artifact: %s." % name)


def _write_private(directory, name, content):
    target = directory / name
    if target.exists() or target.is_symlink():
        raise SafeError("Refusing to overwrite an existing OAuth artifact: %s." % name)
    fd, temporary = tempfile.mkstemp(prefix="." + name + ".", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content if isinstance(content, bytes) else content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.link(temporary, target)
    except OSError:
        raise SafeError("OAuth artifact could not be written securely.") from None
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _load_service_settings(args):
    env_file = args.env_file or os.environ.get("AWC_ENV_FILE") or str(Path(__file__).resolve().parents[1] / "config/awc.env")
    values = _read_env(env_file)
    console_url = args.console_url or values.get("AWC_API_URL", "")
    if not console_url:
        raise SafeError("Set AWC_API_URL or provide --console-url.")
    _parse_console_url(console_url)
    username = values.get("AWC_ADMIN_USERNAME", "")
    password = values.get("AWC_ADMIN_PASSWORD", "")
    if not username or not password:
        raise SafeError("Set AWC_ADMIN_USERNAME and AWC_ADMIN_PASSWORD in the owner-only AWC environment file.")
    ca_file = args.ca_file or values.get("AWC_CA_FILE") or None
    return console_url.rstrip("/"), username, password, ca_file


def _private_password(path):
    if path:
        raw = _read_private_file(path, "NiFi truststore password file")
        try:
            password = raw.decode("utf-8").rstrip("\r\n")
        except UnicodeError:
            raise SafeError("NiFi truststore password file must contain UTF-8 text.") from None
    else:
        password = getpass.getpass("NiFi PKCS12 truststore password: ")
    if len(password) < 8 or any(ord(char) < 32 or ord(char) == 127 for char in password):
        raise SafeError("NiFi truststore password must contain at least 8 printable characters.")
    return password


def _property_escape(value):
    return (
        str(value).replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def _java_quote(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")


def _sql_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _oauth_config(console_url, broker_url, console_pem, broker_pem, client_id, client_secret, *, shaded=False):
    token_url = console_url.rstrip("/") + TOKEN_PATH
    handler = (
        "org.apache.flink.kafka.shaded.org.apache.kafka.common.security.oauthbearer.OAuthBearerLoginCallbackHandler"
        if shaded else
        "org.apache.kafka.common.security.oauthbearer.OAuthBearerLoginCallbackHandler"
    )
    login_module = (
        "org.apache.flink.kafka.shaded.org.apache.kafka.common.security.oauthbearer.OAuthBearerLoginModule"
        if shaded else "org.apache.kafka.common.security.oauthbearer.OAuthBearerLoginModule"
    )
    broker_inline = " ".join(broker_pem.decode("ascii").splitlines())
    console_inline = " ".join(console_pem.decode("ascii").splitlines())
    jaas = (
        login_module + " required "
        'ssl.truststore.certificates="' + _java_quote(console_inline) + '" '
        'ssl.truststore.type="PEM" '
        'clientId="' + _java_quote(client_id) + '" '
        'clientSecret="' + _java_quote(client_secret) + '" '
        'sasl.oauthbearer.token.endpoint.url="' + _java_quote(token_url) + '";'
    )
    return {
        "token_url": token_url,
        "broker_bootstrap": (
            "[" + broker_url.hostname + "]" if ":" in broker_url.hostname else broker_url.hostname
        ) + ":" + str(broker_url.port or 443),
        "broker_pem_inline": broker_inline,
        "console_pem_inline": console_inline,
        "callback_handler": handler,
        "jaas": jaas,
    }


def _write_kafka(directory, config, client_id, client_secret):
    props = [
        ("bootstrap.servers", config["broker_bootstrap"]),
        ("security.protocol", "SASL_SSL"),
        ("sasl.mechanism", "OAUTHBEARER"),
        ("sasl.login.callback.handler.class", config["callback_handler"]),
        ("sasl.oauthbearer.token.endpoint.url", config["token_url"]),
        ("sasl.oauthbearer.client.credentials.client.id", client_id),
        ("sasl.oauthbearer.client.credentials.client.secret", client_secret),
        ("sasl.jaas.config", config["jaas"]),
        ("ssl.truststore.certificates", config["broker_pem_inline"]),
        ("ssl.truststore.type", "PEM"),
    ]
    _write_private(directory, "kafka.properties", "\n".join(
        key + "=" + _property_escape(value) for key, value in props
    ) + "\n")


def _run_keytool(password, console_pem_path, broker_pem_path, console_store, broker_store):
    keytool = shutil.which("keytool")
    if not keytool:
        raise SafeError("keytool is required to create NiFi PKCS12 truststores.")
    environment = dict(os.environ)
    environment["AWC_NIFI_TRUSTSTORE_PASSWORD"] = password
    for alias, certificate, store in (
        ("kafka", broker_pem_path, broker_store),
        ("console", console_pem_path, console_store),
    ):
        command = [
            keytool, "-importcert", "-noprompt", "-trustcacerts", "-alias", alias,
            "-file", str(certificate), "-keystore", str(store), "-storetype", "PKCS12",
            "-storepass:env", "AWC_NIFI_TRUSTSTORE_PASSWORD",
        ]
        result = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL,
                                capture_output=True, check=False)
        if result.returncode:
            raise SafeError("keytool failed while preparing NiFi truststores.")
        os.chmod(store, 0o600)


def command_info(args):
    if not args.console_url:
        raise SafeError("Provide --console-url for the info command.")
    _parse_console_url(args.console_url)
    context = _tls_context(args.ca_file)
    metadata, _ = _metadata(args.console_url.rstrip("/"), context)
    print(json.dumps(metadata, indent=2))


def command_service(args):
    console_url, username, password, ca_file = _load_service_settings(args)
    broker = _parse_broker_url(args.broker)
    if not args.description.strip():
        raise SafeError("Access-key description must not be empty.")
    identity = {
        "console": _origin(urlsplit(console_url)),
        "broker": _origin(broker),
        "username": username,
        "kind": args.kind,
        "description": args.description,
    }
    # JSON converts tuples to lists; use the same representation on reuse.
    identity = json.loads(json.dumps(identity))
    output = _ensure_output_dir(args.output_dir or _default_output_dir(identity))
    try:
        lock_fd = os.open(output / ".awc-oauth.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise SafeError("OAuth lock could not be opened securely.") from None
    try:
        info = os.fstat(lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise SafeError("OAuth lock must be an owner-only regular file.")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SafeError("Another OAuth setup is using this output directory.") from None
        _command_service_locked(args, console_url, username, password, ca_file, broker, output, identity)
    finally:
        os.close(lock_fd)


def _command_service_locked(args, console_url, username, password, ca_file, broker, output, identity):
    if args.kind == "kafka":
        names = ("console.pem", "kafka.pem", "kafka.properties")
    elif args.kind == "ssb":
        names = ("ssb_flink.sql",)
    else:
        names = (
            "kafka.pem", "console.pem", "kafka.p12", "console.p12",
            "nifi_shared_parameter_group.txt",
        )
    names += ("awc-client-credentials.json",)
    marker = output / ".awc-oauth.json"
    if marker.exists() or marker.is_symlink():
        try:
            manifest = json.loads(_read_private_file(marker, "OAuth manifest"))
            if not isinstance(manifest, dict) or set(manifest) != {"identity", "artifacts"}:
                raise SafeError("OAuth manifest is invalid; inspect the existing artifacts.")
            if manifest["identity"] != identity:
                raise SafeError("OAuth output belongs to different settings; refusing to overwrite it.")
            digests = manifest["artifacts"]
            if not isinstance(digests, dict) or set(digests) != set(names):
                raise SafeError("OAuth manifest is invalid; inspect the existing artifacts.")
            for name in names:
                if hashlib.sha256(_read_private_file(output / name, "OAuth artifact")).hexdigest() != digests[name]:
                    raise SafeError("OAuth artifact has changed; refusing to reuse or overwrite it.")
            if args.kind == "nifi" and args.truststore_password_file:
                password = _private_password(args.truststore_password_file)
                parameters = _read_private_file(output / "nifi_shared_parameter_group.txt", "OAuth artifact").decode("utf-8")
                if "kafka_truststore_password=" + _property_escape(password) not in parameters.splitlines():
                    raise SafeError("The provided NiFi truststore password does not match the existing artifacts.")
        except (ValueError, UnicodeError):
            raise SafeError("OAuth manifest is invalid; inspect the existing artifacts.") from None
        print("Reusing existing OAuth artifacts in %s; no access key was created." % output)
        return
    _require_new_files(output, names + (".awc-oauth.json",))
    truststore_password = None
    if args.kind == "nifi":
        if not shutil.which("keytool"):
            raise SafeError("keytool is required to create NiFi PKCS12 truststores.")
        truststore_password = _private_password(args.truststore_password_file)
    console_context = _tls_context(ca_file)
    broker_context = _tls_context(args.broker_ca_file or ca_file)
    broker_pem = _fetch_certificate(broker.hostname, broker.port or 443, broker_context)
    _, console_pem = _metadata(console_url, console_context)
    client_id, client_secret = _create_access_key(
        console_context, console_url, username, password, args.description,
    )
    try:
        _write_private(output, "awc-client-credentials.json", json.dumps({
            "client_id": client_id, "client_secret": client_secret,
        }) + "\n")
        config = _oauth_config(
            console_url, broker, console_pem, broker_pem, client_id, client_secret,
            shaded=(args.kind == "ssb"),
        )
        if args.kind == "kafka":
            _write_private(output, "console.pem", console_pem)
            _write_private(output, "kafka.pem", broker_pem)
            _write_kafka(output, config, client_id, client_secret)
        elif args.kind == "ssb":
            _write_private(output, "ssb_flink.sql", _ssb_contents(config))
        else:
            _write_private(output, "console.pem", console_pem)
            _write_private(output, "kafka.pem", broker_pem)
            _run_keytool(
                truststore_password,
                output / "console.pem",
                output / "kafka.pem",
                output / "console.p12",
                output / "kafka.p12",
            )
            parameters = [
                ("bootstrap-server", config["broker_bootstrap"]),
                ("client_id", client_id),
                ("client_secret", client_secret),
                ("kafka_truststore_file", "kafka.p12"),
                ("kafka_truststore_password", truststore_password),
                ("oauth_truststore_filename", "console.p12"),
                ("oauth_truststore_password", truststore_password),
                ("oauth_Auth_Url", config["token_url"]),
                ("topic_name", "sensor_data"),
            ]
            _write_private(
                output,
                "nifi_shared_parameter_group.txt",
                "\n".join(key + "=" + _property_escape(value) for key, value in parameters) + "\n",
            )
        _write_private(output, ".awc-oauth.json", json.dumps({
            "identity": identity,
            "artifacts": {name: hashlib.sha256(_read_private_file(output / name, "OAuth artifact")).hexdigest()
                          for name in names},
        }) + "\n")
    except (SafeError, OSError) as error:
        raise SafeError(
            "%s An AWC access key was already created; rotate or revoke it before retrying."
            % error
        ) from None
    print("OAuth artifacts written to %s; an AWC access key was created. Protect and rotate the generated credentials." % output)


def _ssb_contents(config):
    values = (
        config["broker_bootstrap"],
        config["token_url"],
        config["broker_pem_inline"],
        config["callback_handler"],
        config["jaas"],
    )
    template = """CREATE TABLE sensor_data (
  `sensor_id` BIGINT,
  `car_count` BIGINT,
  `timestamp` VARCHAR(2147483647),
  `event_time` AS TO_TIMESTAMP(`timestamp`, 'yyyy-MM-dd''T''HH:mm:ss.SSSX'),
  WATERMARK FOR `event_time` AS `event_time` - INTERVAL '3' SECOND
) WITH (
  'connector' = 'kafka',
  'topic' = 'sensor_data',
  'properties.bootstrap.servers' = %s,
  'properties.security.protocol' = 'SASL_SSL',
  'properties.sasl.mechanism' = 'OAUTHBEARER',
  'properties.sasl.oauthbearer.token.endpoint.url' = %s,
  'properties.ssl.truststore.type' = 'PEM',
  'properties.ssl.truststore.certificates' = %s,
  'properties.sasl.login.callback.handler.class' = %s,
  'properties.sasl.jaas.config' = %s,
  'scan.startup.mode' = 'earliest-offset',
  'format' = 'json'
);
"""
    return template % tuple(_sql_quote(value) for value in values)


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    subparsers = root.add_subparsers(dest="command", required=True)
    info = subparsers.add_parser("info", help="print verified Console OAuth metadata and CA")
    info.add_argument("--console-url", required=True)
    info.add_argument("--ca-file")
    info.set_defaults(handler=command_info)

    for kind in ("kafka", "nifi", "ssb"):
        service = subparsers.add_parser(kind, help="create protected %s OAuth artifacts" % kind.upper())
        service.add_argument("--console-url")
        service.add_argument("--broker", required=True, help="HTTPS broker URL or host:port")
        service.add_argument("--env-file", help="owner-only AWC environment file")
        service.add_argument("--ca-file", help="trusted Console CA bundle")
        service.add_argument("--broker-ca-file", help="trusted Kafka broker CA bundle (defaults to --ca-file)")
        service.add_argument("--output-dir", help="private output directory (defaults to a Console- and broker-scoped directory)")
        service.add_argument("--description", default="AWC %s OAuth utility" % kind)
        if kind == "nifi":
            service.add_argument("--truststore-password-file")
        service.set_defaults(handler=command_service, kind=kind)
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        args.handler(args)
    except SafeError as error:
        print("error: %s" % error, file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
