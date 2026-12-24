#!/usr/bin/env python3
"""Run the existing-CCF installation stages with one private input file."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("read_env", ROOT / "scripts/read-env.py")
env_reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(env_reader)

# These are consumed by awc-load-env.yml or other tasks, not Ansible vars.
ENV_SETTINGS = set("""
CCF_API_URL CCF_DOMAIN PREFIX CCF_ORGANIZATION CCF_EMAIL CCF_PASSWORD
CCF_ACCESS_KEY CCF_SECRET_KEY CCF_CA_FILE CCF_ACCESS_PROFILE_NAME
CCF_ACCESS_ALLOWED_HOSTS CCF_SSH_USER CCF_SSH_PUBLIC_KEY CCF_SSH_PUBLIC_KEY_FILE
CCF_SSH_KEY_DIR CCF_ROBOT_NAME CCF_ROBOT_SCOPES CCF_ROBOT_CREDENTIAL_DIR
CCF_PROJECT_NAME CCF_PROJECT_MONITORING CCF_CLOUD_CREDENTIAL_NAME
CCF_STANDALONE_PROFILE_NAME CCF_CATALOG_NAME CCF_CATALOG_DESCRIPTION
CCF_REPOSITORY_NAME CCF_REPOSITORY_URL CCF_REPOSITORY_USERNAME
CCF_REPOSITORY_PASSWORD CCF_CATALOG_APP_NAME CCF_CATALOG_APP_VERSION
CCF_PROJECT_ID CCF_CATALOG_APP_ID CCF_APP_NAME CCF_APP_NAMESPACE
CCF_APP_AUTO_SYNC CCF_APP_VALUES_FILE EXTERNAL_CIDRS BASTION_SSH_ALLOWED_CIDRS
INFRA_KUBERNETES_ACCESS_HOSTS AWC_API_URL AWC_TOKEN AWC_CLIENT_ID
AWC_CLIENT_SECRET AWC_ADMIN_USERNAME AWC_ADMIN_PASSWORD AWC_API_VERSION
AWC_CA_FILE AWC_DEPLOYMENT_FILE
AWC_CONSOLE_API_VERSION AWC_BASE_CONFIG_FILE AWC_APP_CONFIG_FILE
AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
AWC_CREDENTIAL_HOME AWC_ARTIFACTS_BASE
""".split())
BOOL_SETTINGS = set("""
CCF_PROJECT_DNS_ENABLED CCF_PROJECT_CERT_TRUST_ENABLED
CCF_CLUSTER_PENDING_CHANGES AWC_CATALOG_MARKETPLACE_ENABLED
AWC_MARKETPLACE_ENABLED CCF_DNS_USE_LETS_ENCRYPT
AWC_MAUI_GATEWAY_ENABLED
""".split())


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("input must be a user-owned regular file with owner-only permissions (mode 0600), not a symlink")
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("input exceeds 1 MiB")
    return data.decode("utf-8")


def yaml_input(text):
    try:
        import yaml
    except ImportError:
        raise ValueError("YAML input requires PyYAML in the Python environment running this command") from None

    class UniqueLoader(yaml.SafeLoader):
        pass

    def mapping(loader, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("YAML keys must be unique strings")
            result[key] = loader.construct_object(value_node, deep=deep)
        return result

    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    try:
        data = yaml.load(text, Loader=UniqueLoader)
    except yaml.YAMLError:
        raise ValueError("invalid YAML input; YAML tags, including Ansible Vault tags, are not supported") from None
    if not isinstance(data, dict):
        raise ValueError("YAML input must be a mapping")
    environment = data.pop("environment", None)
    if not isinstance(environment, dict):
        raise ValueError("YAML input must contain an environment mapping")
    if any(not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or not isinstance(value, str)
           or "\n" in value or "\r" in value
           for key, value in environment.items()):
        raise ValueError("environment entries must have uppercase keys and single-line string values")
    if any(not re.fullmatch(r"(?:awc|ccf)_[a-z0-9_]+", key)
           and key not in ("cloud_provider", "existing_cloud_credential_name") for key in data):
        raise ValueError("YAML variables must start with awc_ or ccf_, except supported v0 data-service settings")
    return environment, data


def dotenv_input(text):
    settings = env_reader.parse_env(text)
    environment = {}
    variables = {}
    for key, value in settings.items():
        value = os.environ.get(key, value)
        if key in ENV_SETTINGS:
            environment[key] = value
        elif key.startswith("JSON_"):
            target = key[5:]
            if not target.startswith(("CCF_", "AWC_")):
                raise ValueError("JSON_ settings must name an AWC_ or CCF_ variable")
            if target.lower() in variables:
                raise ValueError(f"{target} is defined more than once")
            try:
                variables[target.lower()] = json.loads(value)
            except json.JSONDecodeError:
                raise ValueError(f"{key} must contain valid JSON") from None
        elif key.startswith(("CCF_", "AWC_")):
            if value:
                if key.lower() in variables:
                    raise ValueError(f"{key} is defined more than once")
                if key in BOOL_SETTINGS:
                    if value.lower() not in ("true", "false"):
                        raise ValueError(f"{key} must be true or false")
                    variables[key.lower()] = value.lower() == "true"
                else:
                    variables[key.lower()] = value
        else:
            raise ValueError(f"unsupported input setting: {key}")
    return environment, variables


def private_directory(path):
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError(f"artifact directory must be user-owned, private and not a symlink: {path}")


def artifacts_base(environment):
    value = os.environ.get("AWC_ARTIFACTS_BASE", environment.get("AWC_ARTIFACTS_BASE"))
    if value is None:
        return Path.cwd()
    match = re.match(r"^\$(?:\{(HOME|PWD)\}|(HOME|PWD))(?=/|$)", value)
    if match:
        name = match.group(1) or match.group(2)
        root = str(Path.cwd()) if name == "PWD" else os.environ.get("HOME", "")
        if not root:
            raise ValueError("HOME must be set to use $HOME in AWC_ARTIFACTS_BASE")
        value = root + value[match.end():]
    if not value or "$" in value or "\n" in value or "\r" in value:
        raise ValueError("AWC_ARTIFACTS_BASE must be an absolute path, optionally beginning with $HOME or $PWD")
    base = Path(value)
    if not base.is_absolute() or not base.is_dir():
        raise ValueError("AWC_ARTIFACTS_BASE must be an existing absolute directory")
    return base


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("resources", "cluster", "install", "install-existing", "data-service", "maui"), required=True)
    parser.add_argument("--config", required=True, help="private .env, .yml, or .yaml input")
    args = parser.parse_args()
    path = Path(args.config).absolute()
    text = read_private(path)
    if path.suffix.lower() in (".yml", ".yaml"):
        environment, variables = yaml_input(text)
    else:
        environment, variables = dotenv_input(text)
    if "awc_provision_stage" in variables:
        raise ValueError("awc_provision_stage is selected by the command, not the input")
    prefix = os.environ.get("PREFIX", environment.get("PREFIX", ""))
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,8}[a-z0-9]", prefix):
        raise ValueError("PREFIX must be 4-10 lowercase letters, digits or hyphens, beginning with a letter")
    name_prefix = prefix + "-"
    if args.stage in ("resources", "cluster", "install"):
        for key in ("CCF_PROJECT_NAME", "CCF_ACCESS_PROFILE_NAME", "CCF_ROBOT_NAME",
                    "CCF_CATALOG_NAME", "CCF_REPOSITORY_NAME"):
            value = os.environ.get(key, environment.get(key, ""))
            if value and not value.startswith(name_prefix):
                raise ValueError(f"{key} must start with {name_prefix} for this create-or-reuse workflow")
        for key in ("ccf_project_name", "ccf_profile_name", "ccf_robot_name", "ccf_catalog_name"):
            value = variables.get(key)
            if value and (not isinstance(value, str) or not value.startswith(name_prefix)):
                raise ValueError(f"{key} must start with {name_prefix} for this create-or-reuse workflow")
        for name, action, default in (
            ("ccf_dns_credential_name", "ccf_dns_credential_action", "lookup"),
            ("ccf_certificate_name", "ccf_certificate_action", "ensure"),
        ):
            value = variables.get(name)
            if value and variables.get(action, default) == "ensure" and (
                    not isinstance(value, str) or not value.startswith(name_prefix)):
                raise ValueError(f"{name} must start with {name_prefix} when creating or reusing it")
        if variables.get("awc_cloud_credential_action", "reuse") != "reuse":
            name = os.environ.get("CCF_CLOUD_CREDENTIAL_NAME", environment.get("CCF_CLOUD_CREDENTIAL_NAME", ""))
            if not name.startswith(name_prefix):
                raise ValueError(f"CCF_CLOUD_CREDENTIAL_NAME must start with {name_prefix} when creating it")
    if args.stage not in ("data-service", "maui"):
        variables["awc_provision_stage"] = args.stage
    elif args.stage == "data-service":
        variables["awc_deployment_action"] = "ensure"
        variables["awc_collect_workload_kubeconfigs"] = True
    if args.stage == "install-existing":
        variables["ccf_dns_credential_action"] = "lookup"
        variables["ccf_certificate_action"] = "lookup"
        variables["awc_cloud_credential_action"] = "reuse"
    variables.setdefault("awc_deployment_method", "catalog")
    if variables["awc_deployment_method"] not in ("catalog", "helm"):
        raise ValueError("awc_deployment_method must be catalog or helm")
    variables.setdefault("ccf_dns_credential_name", prefix + "-dns")
    variables.setdefault("ccf_certificate_name", prefix + "-awc-cert")
    for key in ("awc_catalog_release", "awc_release_name"):
        variables.setdefault(key, prefix + "-awc")
        if not isinstance(variables[key], str) or not variables[key] or variables[key] != variables[key].strip():
            raise ValueError(f"{key} must be a nonempty string without surrounding whitespace")
        if args.stage not in ("install-existing", "data-service", "maui") and not variables[key].startswith(name_prefix):
            raise ValueError(f"{key} must start with {name_prefix}")
    variables.setdefault("awc_workload_identity_release_name",
                         variables["awc_catalog_release"] if variables["awc_deployment_method"] == "catalog"
                         else variables["awc_release_name"])

    artifacts = artifacts_base(environment) / ".artifacts"
    private_directory(artifacts)
    target = artifacts / prefix
    private_directory(target)
    secrets = target / "secrets"
    kubeconfigs = target / "kubeconfigs"
    private_directory(secrets)
    private_directory(kubeconfigs)
    if args.stage == "maui":
        variables.setdefault("awc_maui_gateway_journal", str(secrets / "maui-gateway.json"))
    robots = secrets / "ccf-robots"
    ssh_keys = secrets / "ssh"
    private_directory(robots)
    private_directory(ssh_keys)
    if not environment.get("CCF_ROBOT_CREDENTIAL_DIR"):
        environment["CCF_ROBOT_CREDENTIAL_DIR"] = str(robots)
    if not environment.get("CCF_SSH_KEY_DIR"):
        environment["CCF_SSH_KEY_DIR"] = str(ssh_keys)
    if not variables.get("ccf_cluster_kubeconfig_path"):
        variables["ccf_cluster_kubeconfig_path"] = str(kubeconfigs / "awc.yaml")
    variables.setdefault("awc_data_service_kubeconfig_dir", str(kubeconfigs / "data-services"))
    if args.stage in ("data-service", "maui") and "ccf_cluster_kubeconfig_path" in variables:
        variables.setdefault("awc_workload_identity_kubeconfig_path", variables["ccf_cluster_kubeconfig_path"])

    bundle_file = variables.pop("ccf_certificate_trust_bundle_file", None)
    if bundle_file:
        if "ccf_certificate_trust_bundle" in variables:
            raise ValueError("choose a certificate trust bundle or a bundle file, not both")
        with open(bundle_file, encoding="utf-8") as stream:
            bundle = stream.read(1024 * 1024 + 1)
        if len(bundle) > 1024 * 1024:
            raise ValueError("certificate trust bundle exceeds 1 MiB")
        variables["ccf_certificate_trust_bundle"] = [{"name": "approved-issuer-roots", "pem_bundle": bundle}]

    with tempfile.TemporaryDirectory(prefix="awc-install-") as directory:
        env_path = Path(directory) / "awc.env"
        vars_path = Path(directory) / "inputs.json"
        request = variables.pop("awc_deployment_request", None)
        request_file = os.environ.get("AWC_DEPLOYMENT_FILE", environment.get("AWC_DEPLOYMENT_FILE", ""))
        if args.stage == "data-service" and request is None and request_file:
            try:
                configured_request = json.loads(read_private(request_file))
            except json.JSONDecodeError:
                raise ValueError("AWC_DEPLOYMENT_FILE must contain a JSON request") from None
            if not isinstance(configured_request, dict) or not isinstance(configured_request.get("name"), str) or not configured_request["name"].startswith(name_prefix):
                raise ValueError(f"data-service request name must start with {name_prefix}")
        if args.stage == "data-service" and request is not None:
            if not isinstance(request, dict) or not isinstance(request.get("name"), str) or not request["name"].startswith(name_prefix):
                raise ValueError(f"data-service request name must start with {name_prefix}")
        request_path = None
        if args.stage == "data-service" and request is not None:
            if not isinstance(request, dict) or not request:
                raise ValueError("awc_deployment_request must be a nonempty mapping")
            if os.environ.get("AWC_DEPLOYMENT_FILE", environment.get("AWC_DEPLOYMENT_FILE", "")):
                raise ValueError("choose awc_deployment_request or AWC_DEPLOYMENT_FILE, not both")
            request_path = Path(directory) / "deployment.json"
            with open(request_path, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as stream:
                try:
                    json.dump(request, stream)
                except (TypeError, ValueError):
                    raise ValueError("deployment request must contain JSON-compatible values") from None
            environment["AWC_DEPLOYMENT_FILE"] = str(request_path)
        with open(env_path, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as stream:
            for key, value in environment.items():
                stream.write(f"{key}={shlex.quote(value)}\n")
        with open(vars_path, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as stream:
            try:
                json.dump(variables, stream)
            except (TypeError, ValueError):
                raise ValueError("input values must be JSON-compatible scalars, lists or mappings") from None
        env = os.environ.copy()
        env.update(AWC_ENV_FILE=str(env_path), CCF_AUTOMATION_ENV_FILE=str(env_path),
                   ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"))
        for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            if key in environment:
                env.setdefault(key, environment[key])
        env["AWC_CREDENTIAL_HOME"] = (os.environ.get("AWC_CREDENTIAL_HOME")
                                      or environment.get("AWC_CREDENTIAL_HOME") or str(secrets))
        if request_path:
            env["AWC_DEPLOYMENT_FILE"] = str(request_path)
        result = subprocess.run(
            ["ansible-playbook", "-i", str(ROOT / "inventory/hosts.yml"),
             str(ROOT / ("playbooks/manage-awc-data-service-deployment.yml" if args.stage == "data-service"
                         else "playbooks/install-awc-maui.yml" if args.stage == "maui"
                         else "playbooks/deploy-ccf-cluster-and-install-awc-app.yml")), "-e", "@" + str(vars_path)],
            cwd=ROOT, env=env, check=False,
        )
        return result.returncode if result.returncode >= 0 else 128 - result.returncode


def interrupted(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        sys.exit(run())
    except (OSError, UnicodeError, ValueError) as error:
        print(f"Cannot run AWC installation: {error}", file=sys.stderr)
        sys.exit(2)
