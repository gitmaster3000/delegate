#!/usr/bin/env python3
"""Install the native-messaging host for the Delegate Chrome extension.

Writes, at user level (no admin), the host manifest Chrome looks for and a small executable launcher beside it:
  ~/Library/Application Support/Google/Chrome/NativeMessagingHosts/com.delegate.bridge.json
  ~/Library/Application Support/Google/Chrome/NativeMessagingHosts/com.delegate.bridge      (the launcher)
The manifest's `path` must be an executable, so `install` writes a launcher that runs `python3 <plugin>/mcp/bridge.py`
and whitelists exactly the Delegate extension id (extension/README.md), so only Delegate can talk to the host.
`home` is a parameter so tests can point install at a temp folder."""
import json, os

HOST_NAME = "com.delegate.bridge"
EXTENSION_ID = "pjagaehlcpjghbcjhiaebakkpcojagfh"   # the stable id from manifest.json's "key" (extension/README.md)


def manifest_dir(home=None):
    """Chrome's per-user NativeMessagingHosts folder."""
    return os.path.join(home or os.path.expanduser("~"), "Library", "Application Support", "Google", "Chrome", "NativeMessagingHosts")


def manifest_path(home=None):
    return os.path.join(manifest_dir(home), HOST_NAME + ".json")


def install(home=None):
    """Write the manifest and its launcher; return the manifest path. Safe to run again."""
    d = manifest_dir(home)
    os.makedirs(d, exist_ok=True)
    launcher = os.path.join(d, HOST_NAME)
    bridge_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bridge.py")
    with open(launcher, "w") as f:
        f.write(f'#!/bin/sh\nexec python3 "{bridge_py}" "$@"\n')
    os.chmod(launcher, 0o755)
    man = {"name": HOST_NAME, "description": "Delegate plugin bridge to the Delegate Chrome extension.",
           "path": launcher, "type": "stdio", "allowed_origins": [f"chrome-extension://{EXTENSION_ID}/"]}
    path = manifest_path(home)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(man, f, indent=2)
    os.replace(tmp, path)
    return path


if __name__ == "__main__":
    print(install())
