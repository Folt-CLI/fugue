"""Identify committed files that should stay out of an experiment."""

import re
from collections.abc import Callable
from pathlib import PurePosixPath

_ENVIRONMENT = re.compile(r"\.env(rc)?([._-].*)?")
_EXAMPLE_PARTS = {"example", "sample", "template", "dist"}
_EMPTY_ASSIGNMENT = re.compile(
    r"""[ \t]*(?:export[ \t]+)?[A-Za-z_][A-Za-z0-9_.]*[ \t]*=[ \t]*(?:""|'')?(?:[ \t]+#.*)?[ \t]*"""
)
_KEY_NAMES = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_ecdsa_sk", "id_ed25519_sk"}
_KEY_SUFFIXES = (".key", ".pem", ".p8", ".p12", ".pfx", ".ppk", ".jks", ".keystore")
_CREDENTIAL_NAMES = {
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".htpasswd",
    ".pgpass",
    ".my.cnf",
}
_CREDENTIAL_PATTERN = re.compile(
    r"\.?(credentials|secrets?)(\.(json|ya?ml|toml|ini|xml|cfg|conf|properties|txt))?"
    r"|client_secret.*\.json|service[-_]account.*\.json"
)
_CREDENTIAL_PATHS = {(".docker", "config.json"), (".kube", "config")}


def holds_secrets(path: PurePosixPath, read: Callable[[], bytes]) -> bool:
    """Match conventional secret file names, allowing empty example environment files.

    `read` returns the file's contents and is called only for an example environment file.
    """
    name = path.name.casefold()
    if (
        name in _KEY_NAMES
        or name.endswith(_KEY_SUFFIXES)
        or name in _CREDENTIAL_NAMES
        or _CREDENTIAL_PATTERN.fullmatch(name)
        or (path.parent.name.casefold(), name) in _CREDENTIAL_PATHS
    ):
        return True
    if not (_ENVIRONMENT.fullmatch(name) or name.endswith(".env")):
        return False
    if _EXAMPLE_PARTS.isdisjoint(re.split(r"[._-]", name)):
        return True
    try:
        # Only a line feed ends a line for a shell: splitlines() would also split on others.
        lines = [line.removesuffix("\r") for line in read().decode("utf-8-sig").split("\n")]
    except UnicodeDecodeError:
        return True
    return any(
        line.strip(" \t")
        and not line.lstrip(" \t").startswith("#")
        and not _EMPTY_ASSIGNMENT.fullmatch(line)
        for line in lines
    )
