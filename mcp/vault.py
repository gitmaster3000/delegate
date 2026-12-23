#!/usr/bin/env python3
"""Secret store: the values live in the OS keychain (macOS) or a 0600 JSON file elsewhere; only names and
descriptions live in capabilities.json under "secrets". A connector's values reach its process through
`vault.py exec NAME... -- cmd`, so a value is never a process argument or a line of a config file.

The one function that returns a value is child_env(); everything else deals in names and `set` booleans.
"""
import json, os, re, subprocess, sys

import capabilities
import engine


SERVICE = "delegate"
NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
# "keychain" on macOS, "file" anywhere else; tests and non-macOS hosts can force the file with this env var.
BACKEND = "file" if (os.environ.get("DELEGATE_SECRETS_BACKEND") == "file" or sys.platform != "darwin") else "keychain"


class SecretsError(Exception):
    pass


def valid(name):
    """True when name is a secret name: a capital letter then 1-63 of A-Z, 0-9 or _ (so 2-64 characters)."""
    return isinstance(name, str) and bool(NAME_RE.fullmatch(name))


def _check(name):
    if not valid(name):
        raise SecretsError(f"secret name '{name}' must start with a capital letter and use only A-Z, 0-9 and _ (2-64 characters)")
    return name


# ---------------------------------------------------------------- file backend (non-macOS, tests)

def _file_path():
    return os.path.join(engine.STATE, "secrets.json")


def _file_all():
    try:
        with open(_file_path()) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _file_save(data):
    os.makedirs(engine.STATE, exist_ok=True)
    path = _file_path()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data, indent=1))
    finally:
        os.chmod(path, 0o600)


# ---------------------------------------------------------------- keychain backend (macOS)

def _keychain_set(name, value):
    # security -i reads the command from stdin, so the value is never in a process argument.
    quoted = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    line = f"add-generic-password -U -s {SERVICE} -a {name} -w {quoted}\n"
    r = subprocess.run(["security", "-i"], input=line, text=True, capture_output=True)
    if r.returncode != 0:
        raise SecretsError(f"security could not store secret {name}: {r.stderr.strip()}")


def _keychain_get(name):
    r = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", name, "-w"],
                       capture_output=True, text=True)
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def _keychain_delete(name):
    subprocess.run(["security", "delete-generic-password", "-s", SERVICE, "-a", name],
                   capture_output=True, text=True)


# ---------------------------------------------------------------- backend dispatch

def _get(name):
    return _keychain_get(name) if BACKEND == "keychain" else _file_all().get(name)


def _store(name, value):
    if BACKEND == "keychain":
        _keychain_set(name, value)
    else:
        data = _file_all(); data[name] = value; _file_save(data)


def _remove(name):
    if BACKEND == "keychain":
        _keychain_delete(name)
    else:
        data = _file_all()
        if name in data:
            del data[name]; _file_save(data)


# ---------------------------------------------------------------- index (capabilities.json, no values)

def _index_put(name, description):
    caps = capabilities.load()
    items = [dict(i) for i in (caps.get("secrets") or []) if isinstance(i, dict)]
    found = next((i for i in items if i.get("name") == name), None)
    if found is None:
        items.append({"name": name, "description": description or ""})
    elif description:
        found["description"] = description
    caps["secrets"] = items
    capabilities.save(caps)


def _index_drop(name):
    caps = capabilities.load()
    caps["secrets"] = [dict(i) for i in (caps.get("secrets") or []) if isinstance(i, dict) and i.get("name") != name]
    capabilities.save(caps)


def _used_by(name, caps):
    return [c.get("name") for c in (caps.get("connectors") or []) if name in (c.get("secrets") or [])]


# ---------------------------------------------------------------- public API

def list_secrets():
    """The index entries with a live `set` flag and which connectors use each; never a value."""
    caps = capabilities.load()
    out = []
    for item in caps.get("secrets") or []:
        if not isinstance(item, dict) or not valid(item.get("name")):
            continue
        name = item["name"]
        out.append({"name": name, "description": item.get("description", ""),
                    "set": _get(name) is not None, "used_by": _used_by(name, caps)})
    return out


def set_secret(name, value, description=""):
    """Store value and record name (and description, if given) in the index."""
    _check(name)
    if not isinstance(value, str) or not value:
        raise SecretsError("secret value must be non-empty text")
    if "\n" in value or "\r" in value:
        raise SecretsError("secret value must be one line")
    _store(name, value)
    _index_put(name, description)


def delete_secret(name):
    """Remove the value and its index entry."""
    _check(name)
    _remove(name)
    _index_drop(name)


def exists(name):
    """True when a value is stored for name."""
    _check(name)
    return _get(name) is not None


def child_env(names):
    """The values for names, as environment variables. Internal: the one function that returns values."""
    out = {}
    for name in names:
        _check(name)
        value = _get(name)
        if value is not None:
            out[name] = value
    return out


# ---------------------------------------------------------------- CLI

USAGE = "usage: vault.py list | vault.py exec NAME [NAME...] -- cmd [args...]"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(USAGE, file=sys.stderr)
        return 2
    if argv[0] == "list":
        print(json.dumps(list_secrets()))
        return 0
    if argv[0] == "exec":
        rest = argv[1:]
        if "--" not in rest:
            print(USAGE, file=sys.stderr)
            return 2
        i = rest.index("--")
        names, target = rest[:i], rest[i + 1:]
        if not names or not target:
            print(USAGE, file=sys.stderr)
            return 2
        try:
            env = child_env(names)
        except SecretsError as e:
            print(f"delegate: {e}", file=sys.stderr)
            return 2
        missing = [n for n in names if n not in env]
        if missing:
            print(f"delegate: secret {missing[0]} is not set; add it on the dashboard", file=sys.stderr)
            return 2
        os.environ.update(env)
        try:
            os.execvpe(target[0], target, os.environ)
        except OSError as e:
            print(f"delegate: {target[0]}: {e}", file=sys.stderr)
            return 127
    print(f"delegate: unknown command '{argv[0]}'\n{USAGE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
