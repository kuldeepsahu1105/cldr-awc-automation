#!/usr/bin/python
"""Create a model endpoint and route for a verified existing gateway backend."""

DOCUMENTATION = r"""
---
module: awc_gateway_route
short_description: Configure a route to an existing AWC AI Gateway backend
version_added: "0.1.0"
author:
  - CCF and AWC automation contributors
description:
  - Verifies the gateway belongs to the selected deployed blueprint.
  - Creates or reuses an endpoint and model route for an existing running backend.
  - Does not create backend credentials or test inference.
options:
  api_url:
    type: str
    required: true
    description: HTTPS AWC Console origin.
  token:
    type: str
    description: Existing Console access token.
  client_id:
    type: str
    description: Existing access-key client ID.
  client_secret:
    type: str
    description: Existing access-key client secret.
  ca_path:
    type: path
    description: CA bundle trusted by Console and the gateway.
  deployment_id:
    type: int
    required: true
    description: Selected deployed blueprint ID.
  backend_id:
    type: str
    required: true
    description: Opaque ID of an existing running gateway backend.
  provider_type:
    type: str
    required: true
    description: Exact providerType returned by the gateway.
  upstream_model:
    type: str
    required: true
    description: Exact upstreamModelName returned by the gateway.
  provider_url:
    type: str
    description: Expected providerEndpoint URL, when available.
  endpoint_name:
    type: str
    required: true
    description: Gateway endpoint name.
  route_name:
    type: str
    required: true
    description: Gateway model-route name.
  model_name:
    type: str
    required: true
    description: Client-facing model alias.
  journal_path:
    type: path
    required: true
    description: Private persistent journal used to avoid unsafe retries.
"""

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from urllib.parse import urlencode, urlsplit

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.cldr.automation.plugins.module_utils.awc_api import AwcApi, AwcApiError
from ansible_collections.cldr.automation.plugins.module_utils.awc_nlx import inventory


def origin(value):
    if not isinstance(value, str):
        raise AwcApiError("The Console, gateway and provider URLs must be HTTPS origins.")
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise AwcApiError("The Console, gateway and provider URLs must be HTTPS origins.")
    return parsed.scheme + "://" + parsed.netloc


def valid_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 4096
            and all(32 <= ord(char) != 127 for char in value))


def list_gateway(api, resource, key, namespace):
    result, seen, token = [], set(), ""
    for _ in range(100):
        query = {"namespace": namespace, "pageSize": 100}
        if token:
            query["pageToken"] = token
        _, response = api.request("GET", "/api/v1/ai-gateway/" + resource + "?" + urlencode(query))
        batch, token = response.get(key), response.get("nextPageToken", "")
        if (not isinstance(batch, list) or any(not isinstance(item, dict) for item in batch)
                or not isinstance(token, str)):
            raise AwcApiError("AI Gateway returned invalid inventory.")
        result.extend(batch)
        if not token:
            return result
        if token in seen:
            raise AwcApiError("AI Gateway pagination is inconsistent.")
        seen.add(token)
    raise AwcApiError("AI Gateway inventory exceeded the pagination limit.")


def save(path, state):
    directory = os.path.dirname(path)
    fd, temporary = tempfile.mkstemp(prefix=".awc-gateway-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise AwcApiError("The gateway journal must be a private, owned regular file.")
        text = stream.read(65537)
    if len(text) > 65536:
        raise AwcApiError("The gateway journal is too large; inspect gateway resources.")
    try:
        state = json.loads(text)
    except (ValueError, UnicodeError):
        raise AwcApiError("The gateway journal is invalid; inspect gateway resources.") from None
    if not isinstance(state, dict):
        raise AwcApiError("The gateway journal is invalid; inspect gateway resources.")
    return state


def main():
    module = AnsibleModule(
        argument_spec={
            "api_url": {"type": "str", "required": True},
            "token": {"type": "str", "no_log": True},
            "client_id": {"type": "str", "no_log": True},
            "client_secret": {"type": "str", "no_log": True},
            "ca_path": {"type": "path"},
            "deployment_id": {"type": "int", "required": True},
            "backend_id": {"type": "str", "required": True},
            "provider_type": {"type": "str", "required": True},
            "upstream_model": {"type": "str", "required": True},
            "provider_url": {"type": "str"},
            "endpoint_name": {"type": "str", "required": True},
            "route_name": {"type": "str", "required": True},
            "model_name": {"type": "str", "required": True},
            "journal_path": {"type": "path", "required": True},
        },
        supports_check_mode=True,
    )
    args, changed, lock_fd = module.params, False, None
    try:
        if args["deployment_id"] <= 0 or not valid_id(args["backend_id"]):
            raise AwcApiError("Provide the deployed blueprint and existing gateway backend IDs.")
        if not re.fullmatch(r"EXTERNAL_BACKEND_PROVIDER_[A-Z0-9_]+", args["provider_type"]):
            raise AwcApiError("Provide the exact external backend provider type.")
        if any(not valid_id(args[key]) for key in ("upstream_model", "model_name")):
            raise AwcApiError("Provide a valid upstream model and client-facing model alias.")
        for key in ("endpoint_name", "route_name"):
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", args[key]):
                raise AwcApiError("Endpoint and route names must be DNS labels.")
        provider_url = origin(args["provider_url"]) if args["provider_url"] else None
        if not os.path.isabs(args["journal_path"]):
            raise AwcApiError("The gateway journal path must be absolute.")
        info = os.lstat(os.path.dirname(args["journal_path"]))
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise AwcApiError("The gateway journal directory must be private and user-owned.")

        console = AwcApi(module)
        console.authenticate()
        _, readiness = console.request("GET", "/api/v1/console/platform-experiences/ai-chat/readiness")
        gateway_origin = origin(readiness.get("inference_engine_url", ""))
        matches = []
        for engine in inventory(console, "/api/v1/console/engine-deployments"):
            refs, landing = engine.get("blueprints"), engine.get("landing_page_url")
            if (engine.get("engine_type") == "caii-engine" and engine.get("status") == "deployed"
                    and isinstance(refs, list) and any(
                        isinstance(item, dict) and item.get("blueprint_deployment_id") == args["deployment_id"]
                        for item in refs) and isinstance(landing, str)):
                parsed = urlsplit(landing)
                if (parsed.scheme == "https" and not parsed.username and not parsed.password
                        and parsed.scheme + "://" + parsed.netloc == gateway_origin):
                    matches.append(engine)
        if len(matches) != 1:
            raise AwcApiError("The Console gateway is not uniquely linked to the selected deployed blueprint.")

        class GatewayModule:
            check_mode = module.check_mode
            params = {"api_url": gateway_origin, "token": console.token, "ca_path": args["ca_path"]}

        gateway = AwcApi(GatewayModule())
        requested_namespace = "serving-default"
        backend_matches = [item for item in list_gateway(gateway, "backends", "backends", requested_namespace)
                           if item.get("id") == args["backend_id"]]
        if len(backend_matches) != 1:
            raise AwcApiError("The selected backend is missing or ambiguous in the gateway inventory.")
        backend = backend_matches[0]
        external, namespace = backend.get("external"), backend.get("namespace")
        if (not isinstance(namespace, str) or not namespace.endswith("-serving-default")
                or backend.get("state") != "BACKEND_STATE_RUNNING" or not isinstance(external, dict)
                or external.get("providerType") != args["provider_type"]
                or external.get("upstreamModelName") != args["upstream_model"]):
            raise AwcApiError("The selected backend is not running or does not match the requested provider and model.")
        if provider_url:
            endpoint = external.get("providerEndpoint")
            url = endpoint.get("url") if isinstance(endpoint, dict) else None
            if not isinstance(url, str) or url.rstrip("/") != provider_url:
                raise AwcApiError("The selected backend does not match the requested provider URL.")
        endpoints = list_gateway(gateway, "endpoints", "endpoints", requested_namespace)
        routes = list_gateway(gateway, "model-routes", "modelRoutes", requested_namespace)
        found = [item for item in endpoints if item.get("namespace") == namespace
                 and item.get("name") == args["endpoint_name"]]
        if len(found) > 1:
            raise AwcApiError("The gateway endpoint name is ambiguous.")
        endpoint = found[0] if found else None
        if endpoint and (not valid_id(endpoint.get("id")) or endpoint.get("state") != "ENDPOINT_STATE_RUNNING"):
            raise AwcApiError("The existing gateway endpoint is not running or has no valid identity.")
        found_routes = [item for item in routes if item.get("namespace") == namespace
                        and (item.get("name") == args["route_name"] or (
                            endpoint and item.get("endpointId") == endpoint["id"]
                            and item.get("modelName") == args["model_name"]))]
        if len(found_routes) > 1:
            raise AwcApiError("The gateway route or model alias is ambiguous.")
        route = found_routes[0] if found_routes else None
        if route and (not endpoint or route.get("name") != args["route_name"]
                      or route.get("endpointId") != endpoint["id"]
                      or route.get("modelName") != args["model_name"]
                      or route.get("backendIds") != [args["backend_id"]]
                      or route.get("state") != "MODEL_ROUTE_STATE_RUNNING"
                      or not valid_id(route.get("id"))):
            raise AwcApiError("The existing gateway route does not match the requested running resources.")
        config = {key: args[key] for key in ("deployment_id", "backend_id", "provider_type", "upstream_model",
                                            "provider_url", "endpoint_name", "route_name", "model_name")}
        config["gateway_origin"] = gateway_origin
        digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()

        if not module.check_mode:
            lock_fd = os.open(args["journal_path"] + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            lock_info = os.fstat(lock_fd)
            if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid() or lock_info.st_mode & 0o077:
                raise AwcApiError("The gateway lock must be a private, owned regular file.")
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AwcApiError("Another gateway setup is running.") from None
        state = load(args["journal_path"])
        if state is None:
            state = {"digest": digest}
        if state.get("digest") != digest or state.get("in_flight"):
            raise AwcApiError("The gateway journal reports changed configuration or an uncertain write; inspect resources.")
        if (state.get("endpoint_id") and (not endpoint or endpoint["id"] != state["endpoint_id"])) or (
                state.get("route_id") and (not route or route["id"] != state["route_id"])):
            raise AwcApiError("Recorded gateway resources are missing or inconsistent; inspect before retrying.")
        if route:
            module.exit_json(changed=False, msg="The existing backend, endpoint and route are running; test inference.")
        if module.check_mode:
            module.exit_json(changed=True, msg="The gateway endpoint or route would be created; no writes were made.")

        def create(step, body, result_key):
            nonlocal changed
            state["in_flight"] = step
            save(args["journal_path"], state)
            changed = True
            _, response = gateway.request("POST", "/api/v1/ai-gateway/" + step, body, statuses=(200, 201, 202))
            result = response.get(result_key)
            if not isinstance(result, dict) or not valid_id(result.get("id")):
                raise AwcApiError("Gateway creation response is invalid; inspect resources before retrying.")
            return result

        if not endpoint:
            endpoint = create("endpoints", {"namespace": requested_namespace, "name": args["endpoint_name"],
                                           "description": "Maui chat endpoint"}, "endpoint")
            url = urlsplit(endpoint.get("baseUrl", ""))
            if (endpoint.get("name") != args["endpoint_name"] or endpoint.get("namespace") != namespace
                    or url.scheme != "https" or url.netloc != urlsplit(gateway_origin).netloc
                    or url.username or url.password or url.query or url.fragment):
                raise AwcApiError("Gateway endpoint response is inconsistent; inspect resources before retrying.")
            state["endpoint_id"] = endpoint["id"]
            state.pop("in_flight")
            save(args["journal_path"], state)
        route = create("model-routes", {"namespace": requested_namespace, "name": args["route_name"],
                                       "endpointId": endpoint["id"], "modelName": args["model_name"],
                                       "backendIds": [args["backend_id"]]}, "modelRoute")
        if (route.get("namespace") != namespace or route.get("name") != args["route_name"]
                or route.get("endpointId") != endpoint["id"] or route.get("modelName") != args["model_name"]
                or route.get("backendIds") != [args["backend_id"]]):
            raise AwcApiError("Gateway route response is inconsistent; inspect resources before retrying.")
        state["endpoint_id"], state["route_id"] = endpoint["id"], route["id"]
        state.pop("in_flight")
        save(args["journal_path"], state)
        module.exit_json(changed=True, msg="Gateway route submitted; verify readiness and test inference.")
    except (AwcApiError, OSError, UnicodeError, ValueError) as error:
        module.fail_json(msg=str(error), changed=changed)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == "__main__":
    main()
