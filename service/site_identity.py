"""Providers for trusted public identities and requester-scoped user discovery."""

from dataclasses import dataclass
from importlib import import_module
import json
from collections.abc import Sequence

from werkzeug.security import check_password_hash

from .i18n import tr


SEARCH_LIMIT = 100


@dataclass(frozen=True)
class DirectoryUser:
    id: str
    name: str
    department: str | None = None


@dataclass(frozen=True)
class DirectoryDepartment:
    id: str
    name: str


@dataclass(frozen=True)
class DirectoryResult:
    users: Sequence[DirectoryUser]
    departments: Sequence[DirectoryDepartment] = ()


class ProviderUnavailable(Exception):
    """A provider failed to answer its request or returned an invalid result."""


def valid_id(value):
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and all(ord(char) >= 32 and char != "\x7f" and not 0xd800 <= ord(char) <= 0xdfff for char in value))


def valid_name(value):
    return isinstance(value, str) and bool(value.strip()) and "\x00" not in value


class BasicIdentityProvider:
    def __init__(self, password_hashes):
        self.password_hashes = password_hashes

    def authenticate(self, request):
        auth = request.authorization
        if not auth or auth.type.lower() != "basic" or auth.username not in self.password_hashes:
            return None
        if check_password_hash(self.password_hashes[auth.username], auth.password or ""):
            return auth.username
        return None

    def challenge(self, request):
        return tr("Login required"), 401, {"WWW-Authenticate": 'Basic realm="Workspace", charset="UTF-8"'}


class LocalDirectoryProvider:
    def __init__(self, user_ids):
        self.users = {uid: DirectoryUser(uid, uid) for uid in sorted(user_ids, key=lambda uid: (uid.casefold(), uid))}

    def search(self, requester_id, query, department):
        if department is not None:
            return DirectoryResult(())
        query = query.casefold()
        return DirectoryResult(tuple(user for user in self.users.values() if query in user.id.casefold())[:SEARCH_LIMIT])

    def lookup(self, requester_id, user_id):
        return self.users.get(user_id)


def load_provider(spec, variable, required_methods):
    module, separator, factory = spec.partition(":")
    if not separator or not module or not factory.isidentifier():
        raise ValueError(f"{variable} must be module:factory")
    provider = getattr(import_module(module), factory)()
    for method in required_methods:
        if not callable(getattr(provider, method, None)):
            raise ValueError(f"{variable} provider must define {method}()")
    return provider


def load_site_providers(environ):
    identity_spec = environ.get("TRACEPILOT_IDENTITY_PROVIDER")
    directory_spec = environ.get("TRACEPILOT_DIRECTORY_PROVIDER")
    password_hashes = {}
    if identity_spec is None or directory_spec is None:
        basic_users = environ["USERS_JSON"] if identity_spec is None else environ.get("USERS_JSON", "{}")
        password_hashes = json.loads(basic_users)
        if not isinstance(password_hashes, dict) or not all(
            valid_id(uid) and isinstance(password_hash, str) for uid, password_hash in password_hashes.items()
        ):
            raise ValueError("USERS_JSON must map user IDs to password hashes")

    admins = json.loads(environ.get("ADMIN_USERS_JSON", "[]"))
    if not isinstance(admins, list) or not all(valid_id(uid) for uid in admins):
        raise ValueError("ADMIN_USERS_JSON must be an array of user IDs")
    if identity_spec is None and not set(admins).issubset(password_hashes):
        raise ValueError("ADMIN_USERS_JSON must be an array of configured user IDs")

    identity = (BasicIdentityProvider(password_hashes) if identity_spec is None else
                load_provider(identity_spec, "TRACEPILOT_IDENTITY_PROVIDER", ("authenticate",)))
    directory = (LocalDirectoryProvider(password_hashes) if directory_spec is None else
                 load_provider(directory_spec, "TRACEPILOT_DIRECTORY_PROVIDER", ("search", "lookup")))
    return identity, directory, frozenset(admins)


def load_viewers(environ, administrators=frozenset()):
    """Site-wide viewers: read-only access to every workspace, configured like administrators."""
    viewers = json.loads(environ.get("VIEWER_USERS_JSON", "[]"))
    if not isinstance(viewers, list) or not all(valid_id(uid) for uid in viewers):
        raise ValueError("VIEWER_USERS_JSON must be an array of user IDs")
    return frozenset(viewers) - frozenset(administrators)


def call_provider(function, *args):
    try:
        return function(*args)
    except Exception as error:
        raise ProviderUnavailable from error


def valid_user(user):
    return (isinstance(user, DirectoryUser) and valid_id(user.id) and valid_name(user.name)
            and (user.department is None or valid_id(user.department)))


def lookup_user(provider, requester_id, user_id):
    user = call_provider(provider.lookup, requester_id, user_id)
    if user is not None and (not valid_user(user) or user.id != user_id):
        raise ProviderUnavailable
    return user


def search_users(provider, requester_id, query, department):
    result = call_provider(provider.search, requester_id, query, department)
    if not isinstance(result, DirectoryResult) or not isinstance(result.users, Sequence) or not isinstance(result.departments, Sequence):
        raise ProviderUnavailable
    users = result.users[:SEARCH_LIMIT]
    if not all(valid_user(user) for user in users) or not all(
        isinstance(item, DirectoryDepartment) and valid_id(item.id) and valid_name(item.name)
        for item in result.departments
    ):
        raise ProviderUnavailable
    if department is not None:
        users = [user for user in users if user.department == department]
    return DirectoryResult(users, result.departments)
