"""Resolve operator-defined pip and npm aliases for a runtime profile."""
import json
import os
import re
from urllib.parse import urlsplit


POLICY_HEADER = "X-TracePilot-Package-Policy"


def supports_policy(profile, headers):
    """Reject pre-policy worker images before handing out a restricted job."""
    return (headers.get(POLICY_HEADER) == "1" or
            all((profile or {}).get(key) in (None, "standard") for key in ("pip_policy", "npm_policy")))


class RegistryError(ValueError):
    """The deployment catalog or a selected registry alias is unavailable."""


def validate_url(url):
    if (not isinstance(url, str) or len(url) > 2048 or not url.startswith(("https://", "http://"))
            or re.search(r"[^!-~]|[?#@\\$]", url)):
        raise RegistryError("Use an HTTP or HTTPS URL without credentials, query or fragment.")
    try:
        parsed = urlsplit(url)
        port = parsed.port
        host = parsed.hostname
    except ValueError:
        raise RegistryError("Invalid package registry URL.") from None
    if (not host or len(host) > 253 or port == 0 or parsed.netloc.endswith(":")
            or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", parsed.netloc)
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                   for part in host.split("."))
            or not re.fullmatch(r"[a-zA-Z0-9._~+/-]*", parsed.path)
            or any(part in (".", "..") for part in parsed.path.split("/"))):
        raise RegistryError("Invalid package registry URL.")
    return url


def validate_content(kind, content):
    """Accept a small file grammar shared by package tools and the profile editor."""
    if (kind not in ("pip", "npm") or not isinstance(content, str) or len(content) > 8192
            or re.search(r"[^ -~\r\n]|\r(?!\n)", content)):
        raise RegistryError("Invalid configuration file.")
    lines = [line.rstrip() for line in content.splitlines() if line.strip()]
    if kind == "pip" and (not lines or lines.pop(0) != "[global]"):
        raise RegistryError("pip.conf must start with [global].")
    primary = "index-url" if kind == "pip" else "registry"
    flags = {"disable-pip-version-check"} if kind == "pip" else {"audit", "fund"}
    numbers = {"timeout": (1, 600), "retries": (0, 10)} if kind == "pip" else {
        "fetch-timeout": (1, 600000), "fetch-retries": (0, 10)}
    seen = set()
    url = None
    trusted = None
    for line in lines:
        key, sep, value = line.partition("=")
        key, value = key.rstrip(), value.strip()
        if not sep or key in seen:
            raise RegistryError("Duplicate or invalid configuration entry.")
        seen.add(key)
        if key == primary:
            url = validate_url(value)
        elif kind == "pip" and key == "trusted-host":
            trusted = value.lower()
        elif key in flags and value in ("true", "false"):
            continue
        elif kind == "npm" and key == "strict-ssl" and value == "true":
            continue
        elif key in numbers and re.fullmatch(r"[0-9]{1,6}", value):
            lo, hi = numbers[key]
            if not lo <= int(value) <= hi:
                raise RegistryError("Package manager setting outside allowed range.")
        else:
            raise RegistryError("Unsupported package manager option or value.")
    if not url:
        raise RegistryError(f"Missing {primary}.")
    if trusted is not None:
        index = urlsplit(url)
        if index.scheme != "http" or trusted not in (index.hostname, f"{index.hostname}:{index.port or 80}"):
            raise RegistryError("trusted-host must match the HTTP index host and port.")
    return url


def validate_registry(data):
    if (not isinstance(data, dict) or set(data) != {"kind", "alias", "content"}
            or data["kind"] not in ("pip", "npm")
            or not isinstance(data["alias"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", data["alias"])):
        raise RegistryError("Invalid package registry.")
    validate_content(data["kind"], data["content"])
    return dict(data)


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise RegistryError("Duplicate key in RUNTIME_REGISTRIES_JSON.")
    return values


def catalog(env=None):
    """Read the shared web/controller catalog. This module is also used by launch.py."""
    if env is None:
        env = os.environ
    try:
        config = json.loads(env.get("RUNTIME_REGISTRIES_JSON") or "{}", object_pairs_hook=_unique)
    except (json.JSONDecodeError, TypeError, RecursionError):
        raise RegistryError("Invalid RUNTIME_REGISTRIES_JSON.") from None
    if not isinstance(config, dict) or config.keys() - {"pip", "npm"}:
        raise RegistryError("RUNTIME_REGISTRIES_JSON must contain only pip and npm catalogs.")
    for manager in ("pip", "npm"):
        entries = config.setdefault(manager, {})
        if not isinstance(entries, dict):
            raise RegistryError(f"RUNTIME_REGISTRIES_JSON.{manager} must map aliases to ConfigMaps.")
        for alias, name in entries.items():
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", alias):
                raise RegistryError(f"Invalid {manager} alias in RUNTIME_REGISTRIES_JSON.")
            if (not isinstance(name, str) or len(name) > 253
                    or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                           for label in name.split("."))):
                raise RegistryError(f"Invalid {manager} ConfigMap in RUNTIME_REGISTRIES_JSON.")
    return config


def registry_maps(profile):
    """Resolve a snapshot before Pod creation. Never silently substitute a removed alias."""
    maps = {}
    aliases = catalog()
    for manager in ("pip", "npm"):
        policy = (profile or {}).get(manager + "_policy", "standard")
        if policy not in ("standard", "safe", "blocked"):
            raise RegistryError("Unknown package installation policy.")
        if policy == "blocked":
            maps["RUNTIME_" + manager.upper() + "_CONFIG_MAP"] = None
            continue
        alias = (profile or {}).get(manager + "_registry", "")
        content = (profile or {}).get(manager + "_registry_content")
        if content is not None or alias == "!disabled":
            if alias != "!disabled":
                validate_registry({"kind": manager, "alias": alias, "content": content})
                if alias in aliases[manager]:
                    raise RegistryError(f"Ambiguous {manager} registry alias.")
            maps["RUNTIME_" + manager.upper() + "_CONFIG_MAP"] = None
            continue
        if not isinstance(alias, str) or (alias and alias not in aliases[manager]):
            raise RegistryError(f"Selected {manager} registry is unavailable.")
        setting = "RUNTIME_" + manager.upper() + "_CONFIG_MAP"
        maps[setting] = aliases[manager][alias] if alias else os.getenv(setting)
    return maps
