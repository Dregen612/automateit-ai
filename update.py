"""Build a user-selected Relay source release, then swap bundles on the same volume."""
import ctypes
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
from zipfile import ZipFile


def install_icon(contents, info):
    icon = info.get("RelayIconData")
    if icon and info.get("CFBundleIconFile") == "Relay.icns":
        (contents / "Resources/Relay.icns").write_bytes(icon)


def user_identity():
    """Keep Relay's private signing key in the user's Keychain between releases."""
    import fcntl
    import hashlib
    import secrets
    import tempfile
    import uuid

    root = Path.home() / "Library/Application Support/Relay Workspace/Signing"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = root / "identity.sha1"
    with (root / "identity.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        security = "/usr/bin/security"
        keychain = str(root / "Relay Signing.keychain-db")
        service = "local.relay.embeddedworkspace.signing-keychain"
        query = [security, "find-generic-password", "-s", service, "-a", "Relay", "-w"]
        credential = subprocess.run(query, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=45)
        if credential.returncode == 0:
            secret = credential.stdout.strip()
        elif credential.returncode == 44 and not marker.exists() and not Path(keychain).exists():
            secret = secrets.token_urlsafe(48)
            subprocess.run([security, "add-generic-password", "-s", service, "-a", "Relay", "-w", secret,
                            "-T", security], check=True, timeout=45)
        else:
            raise ValueError("Relay could not access its existing signing credential. Unlock the login keychain and retry.")
        if not Path(keychain).exists():
            if marker.exists():
                raise ValueError("The existing Relay signing keychain is missing.")
            subprocess.run([security, "create-keychain", "-p", secret, keychain], check=True, timeout=45)
        subprocess.run([security, "unlock-keychain", "-p", secret, keychain], check=True, timeout=45)
        if marker.exists():
            digest = marker.read_text().strip()
            if not re.fullmatch(r"[A-F0-9]{40}", digest):
                raise ValueError("Relay’s saved signing identity is unreadable.")
            return digest, keychain
        with tempfile.TemporaryDirectory(dir=root) as temp:
            path = Path(temp)
            name = "Relay Local " + str(uuid.uuid4())
            (path / "cert.conf").write_text(
                "[req]\nprompt=no\ndistinguished_name=subject\nx509_extensions=usage\n"
                "[subject]\nCN=" + name + "\n[usage]\nbasicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature\nextendedKeyUsage=critical,codeSigning\n")
            subprocess.run(["/usr/bin/openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
                            "-nodes", "-sha256", "-days", "7300", "-config", "cert.conf",
                            "-keyout", "key.pem", "-out", "cert.pem"], cwd=path, check=True)
            password = secrets.token_urlsafe(32)
            subprocess.run(["/usr/bin/openssl", "pkcs12", "-export", "-inkey", "key.pem", "-in", "cert.pem",
                            "-keypbe", "PBE-SHA1-3DES", "-certpbe", "PBE-SHA1-3DES", "-macalg", "sha1",
                            "-out", "identity.p12", "-passout", "stdin"], cwd=path, input=password.encode(), check=True)
            subprocess.run(["/usr/bin/security", "import", "identity.p12", "-k", keychain, "-P", password,
                            "-x", "-T", "/usr/bin/codesign"], cwd=path, check=True, timeout=45)
            subprocess.run([security, "set-key-partition-list", "-S", "apple-tool:,apple:", "-s",
                            "-k", secret, keychain], check=True, stdout=subprocess.DEVNULL, timeout=45)
            der = subprocess.check_output(["/usr/bin/openssl", "x509", "-in", "cert.pem", "-outform", "der"], cwd=path)
            digest = hashlib.sha1(der).hexdigest().upper()
            temp_marker = path / "fingerprint"
            temp_marker.write_text(digest)
            temp_marker.replace(marker)
            return digest, keychain


def sign_local(bundle):
    digest, keychain = user_identity()
    requirement = 'identifier "local.relay.embeddedworkspace" and certificate leaf = H"' + digest + '"'
    subprocess.run(["/usr/bin/codesign", "--force", "--keychain", keychain, "--sign", digest, "--timestamp=none",
                    "-r", "=designated => " + requirement, str(bundle)], check=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "-R=" + requirement, str(bundle)], check=True)


def migrate_identity(current):
    from tempfile import TemporaryDirectory
    display = subprocess.check_output(["/usr/bin/codesign", "-dv", str(current)], stderr=subprocess.STDOUT)
    if b"Signature=adhoc" not in display:
        return False
    with TemporaryDirectory(prefix=".relay-identity-", dir=current.parent) as directory:
        copy = Path(directory) / "Relay.app"
        subprocess.run(["/usr/bin/ditto", str(current), str(copy)], check=True)
        info = plistlib.loads((copy / "Contents/Info.plist").read_bytes())
        install_icon(copy / "Contents", info)
        sign_local(copy)
        exchange_bundles(current, copy)
        try:
            subprocess.run(["/usr/bin/open", "-n", str(current)], check=True)
        except Exception:
            exchange_bundles(current, copy)
            raise
    return True


def build_number(info):
    value = str(info.get("CFBundleVersion", ""))
    if not re.fullmatch(r"[0-9]{1,9}", value):
        raise ValueError("This release has an invalid build number.")
    return int(value)


def prepare(archive, current, stage):
    installed = plistlib.loads((current / "Contents/Info.plist").read_bytes())
    if archive.is_dir():
        # Normalize Finder's expanded release into the same fixed member schema as a ZIP.
        normalized = stage / "source.zip"
        with ZipFile(normalized, "w") as output:
            for name in ["Info.plist", "Relay.swift", "Capture.js", "update.py"]:
                member_path = archive / name
                if member_path.is_symlink() or not member_path.is_file() or member_path.stat().st_size > 4_000_000:
                    raise ValueError("Choose the Relay project folder containing " + name + ".")
                output.write(member_path, name)
        archive = normalized
    with ZipFile(archive) as release:
        entries = release.namelist()
        manifests = [name for name in entries if name.split("/")[-1] == "Info.plist"
                     and not name.startswith("__MACOSX/")]
        if len(manifests) != 1:
            raise ValueError("Choose a Relay release ZIP with one Info.plist.")
        prefix = manifests[0][:-len("Info.plist")]

        def member(name):
            key = prefix + name
            if entries.count(key) != 1 or release.getinfo(key).file_size > 4_000_000:
                raise ValueError("Missing, duplicate, or oversized release file: " + name)
            return release.read(key)

        info = plistlib.loads(member("Info.plist"))
        if info.get("CFBundleIdentifier") != installed["CFBundleIdentifier"] or info.get("CFBundleExecutable") != "Relay":
            raise ValueError("This ZIP belongs to a different app.")
        version = build_number(info)
        if version <= build_number(installed):
            raise ValueError("Relay already has this build or a newer one.")
        contents = stage / "Ready.app/Contents"
        resources = contents / "Resources"
        resources.mkdir(parents=True)
        (contents / "MacOS").mkdir()
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        install_icon(contents, info)
        for name in ["Capture.js", "update.py"]:
            (resources / name).write_bytes(member(name))
        source = stage / "Relay.swift"
        source.write_bytes(member("Relay.swift"))

    env = dict(os.environ, MACOSX_DEPLOYMENT_TARGET="13.0")
    subprocess.run(["/usr/bin/xcrun", "swiftc", "-swift-version", "5", "-O", str(source),
                    "-o", str(contents / "MacOS/Relay")], env=env, check=True)
    sign_local(contents.parent)
    print("Build", version, flush=True)


def exchange_bundles(current, ready):
    swap = ctypes.CDLL(None, use_errno=True).renamex_np
    swap.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    swap.restype = ctypes.c_int

    if swap(os.fsencode(current), os.fsencode(ready), 2) != 0:  # RENAME_SWAP
        raise OSError(ctypes.get_errno(), "Could not exchange application bundles.")


def activate(current, stage):
    ready = stage / "Ready.app"
    old = plistlib.loads((current / "Contents/Info.plist").read_bytes())
    new = plistlib.loads((ready / "Contents/Info.plist").read_bytes())
    if old["CFBundleIdentifier"] != new["CFBundleIdentifier"] or build_number(old) >= build_number(new):
        raise ValueError("The installed version changed. Reopen Relay and try again.")
    exchange_bundles(current, ready)
    try:
        subprocess.run(["/usr/bin/open", "-n", str(current)], check=True)
    except Exception:
        exchange_bundles(current, ready)
        raise


PUBLIC_KEY = '-----BEGIN PUBLIC KEY-----\nMIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAyyP8VkPjm6JD5jwUD0UE\nAcu6hxpDeYWx1sTcoRONYLEPR2cwGxd/1YPGqco5ZacNlheazVQDUiCNH7lgEkC+\n/0NsQgH44tkFgvi0Q46nxD7KP4UOfJuSQVWwohCKX+azL9BoXp6WqHaRG0bISYzR\n8nzHSM0JB67thCc4/heZ0lAfGKZVy7LgFz8Dgzz9LuwqcoZhh3uHt1Nv+Y/f0uNx\nQDDftrwW7Tp8075igRqLdUEKT8Z9wuvUHatYqZ956q79yQULtyLbfa5UutNChZVc\njtyrU9aMse6LU3GvMzOl1KhNkqyDcQEx3Fn7iB0UwAZAIY+chMVN9lgPN7moAapj\nUeTDxJg8+o5KwiTwU2+HVFqWAVqBld3q3Sr0X485Lw1jeVJXcDbo4fsJvSz8APiW\nq+T7MXReufbKA1u0ojxrxK5sPqae8u9Wb/m67eYSEoQC09aQKPgGvhLZVa0th6FF\nNXaUTqM8FWQWhl/UAt8p6bdS710KgGA3/8Vzi2n5cSCDAgMBAAE=\n-----END PUBLIC KEY-----\n'

def online(current, stage):
    import base64
    import json
    import time
    from urllib.request import Request, urlopen

    origin = "https://api.github.com/repos/Dregen612/automateit-ai/contents/latest.json?ref=relay-workspace-updates"
    request = Request(origin + "&check=" + str(int(time.time())), headers={"Accept": "application/vnd.github.raw+json", "User-Agent": "Relay-Updater", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=30) as response:
        data = response.read(8_000_001)
    if len(data) > 8_000_000:
        raise ValueError("The update exceeds the release size limit.")
    envelope = json.loads(data)
    archive = stage / "release.zip"
    archive.write_bytes(base64.b64decode(envelope["archive"], validate=True))
    sig = stage / "release.sig"
    sig.write_bytes(base64.b64decode(envelope["signature"], validate=True))
    key = stage / "publisher.pem"
    key.write_text(PUBLIC_KEY)
    subprocess.run(["/usr/bin/openssl", "dgst", "-sha256", "-verify", str(key),
                    "-signature", str(sig), str(archive)], check=True)
    with ZipFile(archive) as release:
        paths = [n for n in release.namelist() if n.endswith("/Info.plist")]
        if len(paths) != 1:
            raise ValueError("Invalid Relay release.")
        info = plistlib.loads(release.read(paths[0]))
    local = plistlib.loads((current / "Contents/Info.plist").read_bytes())
    if info["CFBundleIdentifier"] != local["CFBundleIdentifier"]:
        raise ValueError("Unexpected release identifier.")
    if build_number(info) <= build_number(local):
        return
    prepare(archive, current, stage)

if __name__ == "__main__":
    try:
        if sys.argv[1] == "sign-local":
            sign_local(Path(sys.argv[2]))
        elif sys.argv[1] == "migrate-identity":
            sys.exit(42 if migrate_identity(Path(sys.argv[2])) else 0)
        elif sys.argv[1] == "online":
            online(*map(Path, sys.argv[2:]))
        elif sys.argv[1] == "prepare":
            prepare(*map(Path, sys.argv[2:]))
        else:
            activate(*map(Path, sys.argv[2:]))
    except Exception as error:
        sys.exit(str(error))
