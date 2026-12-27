"""Operator release for the Lightsail intake and the pinned home Mac worker."""

import base64
import fcntl
import hashlib
import json
import os
import shlex
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from scripts import gallery_ingest as gallery
from uploader.worker import STATE, ssh_args

ROOT = gallery.ROOT
HERE = ROOT / "uploader"
FILES = [
    "service.py",
    "web/index.html",
    "web/upload.js",
    "web/upload.css",
    "photos-upload.service",
]


def revision():
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise ValueError("Dirty release checkout")
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()


def remote(script, data):
    cmd = shlex.join(["sudo", "-n", "/usr/bin/python3", "-IB", "-c", script])
    subprocess.run(
        [*ssh_args(), cmd], input=json.dumps(data), text=True, timeout=90, check=True
    )


INSTALL = """
import os,json,base64,sys,pwd,subprocess,shutil,time,urllib.request,hashlib
from pathlib import Path
data=json.load(sys.stdin)
base=Path('/opt/photos-upload')
path=base/'releases'/data['rev']
path.mkdir(parents=True,exist_ok=True)
for name,binary in data['files'].items():
    dest=path/name
    dest.parent.mkdir(parents=True,exist_ok=True)
    raw=base64.b64decode(binary)
    if dest.exists() and dest.read_bytes()!=raw: raise ValueError('Release drift')
    dest.write_bytes(raw)
try: pwd.getpwnam('photos-upload')
except KeyError: subprocess.run(['useradd','--system','--user-group','--home-dir','/var/lib/photos-upload','--shell','/usr/sbin/nologin','photos-upload'],check=True)
service='photos-upload.service'
link=base/'current'
old=link.resolve() if link.is_symlink() else None
def activate(release):
    next_link=base/'next'
    next_link.unlink(missing_ok=True)
    next_link.symlink_to(release)
    next_link.replace(link)
    shutil.copyfile(release/service,Path('/etc/systemd/system')/service)
    subprocess.run(['systemctl','daemon-reload'],check=True)
    subprocess.run(['systemctl','restart',service],check=True)
try:
    activate(path)
    for retry in range(30):
        try:
            for name in ['index.html','upload.css','upload.js']:
                with urllib.request.urlopen('http://127.0.0.1:8814/add-photos/'+('' if name=='index.html' else name),timeout=3) as res:
                    if res.read()!=(path/'web'/name).read_bytes(): raise ValueError('Unexpected asset')
            break
        except OSError:
            if retry==29: raise
            time.sleep(.2)
    subprocess.run(['systemctl','enable',service],check=True)
except Exception:
    if old: activate(old)
    raise
print('Verified intake',path.name)
"""


def lightsail():
    remote(
        INSTALL,
        {
            "rev": revision(),
            "files": {
                k: base64.b64encode((HERE / k).read_bytes()).decode() for k in FILES
            },
        },
    )


def mac():
    rev = revision()
    release = STATE / "releases" / rev[:12]
    if not release.exists():
        release.mkdir(mode=0o700)
        archive = subprocess.check_output(["git", "archive", rev], cwd=ROOT)
        subprocess.run(["tar", "-xf", "-"], cwd=release, input=archive, check=True)
    py = release / ".venv/bin/python"
    if not py.exists():
        subprocess.run(
            ["uv", "venv", "--python", sys.executable, ".venv"], cwd=release, check=True
        )
    subprocess.run(
        ["uv", "pip", "install", "--python", str(py), "-r", "gallery-requirements.txt"],
        cwd=release,
        check=True,
    )

    def run(*args):
        subprocess.run([str(py), "-m", *args], cwd=release, check=True)

    run("unittest", "scripts.test_gallery_ingest")
    with (
        (STATE / "worker.lock").open("a") as lock,
        closing(gallery.connect(STATE)) as db,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if gallery.value(db, "candidate"):
            raise RuntimeError("Wait for the current batch")
    run("scripts.gallery_ingest", "install", "--state", str(STATE))
    run("uploader.worker", "run")
    run("uploader.worker", "install")
    print("Installed both jobs at", release)


def links(previous, apply):
    # Use verified copies of the *live* pages, not an older local render of the archive.
    client = gallery.Storage("piathome").client

    def etag(data):
        return '"' + hashlib.md5(data, usedforsecurity=False).hexdigest() + '"'

    def current(k):
        row = client.list_objects_v2(Bucket=gallery.LIVE, Prefix=k, MaxKeys=1)[
            "Contents"
        ][0]
        if row["Key"] != k:
            raise ValueError("Unknown page")
        return row["ETag"]

    with (
        (STATE / "worker.lock").open("a") as lock,
        closing(gallery.connect(STATE)) as db,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if gallery.value(db, "candidate"):
            raise RuntimeError("Pending publication")
        stale = []
        selected = [
            p.name
            for p in (
                STATE / gallery.value(db, "accepted") / "content/galleries"
            ).iterdir()
            if p.is_dir()
        ]
        for album in [*sorted(selected), ""]:
            key = (album + "/" if album else "") + "index.html"
            old = (previous / key).read_bytes()
            marker = (
                b'<DIV style="clear: both;"></DIV>'
                if album
                else b"<SPAN class=header>Photos.</SPAN><BR/>"
            )
            template = (
                ROOT
                / "templates"
                / ("gallery_template.html.tmpl" if album else "index.html.tmpl")
            ).read_text()
            button = (
                next(line for line in template.splitlines() if "/add-photos/" in line)
                .strip()
                .replace("{{ galname }}", album)
            )
            if old.count(marker) != 1 or b"/add-photos/" in old:
                raise ValueError("Unexpected original")
            new = old.replace(marker, marker + b"\n" + button.encode())
            before = current(key)
            if before == etag(new):
                continue
            if before != etag(old):
                raise ValueError("Gallery page changed; review before publishing")
            stale.append((key, before, new))
        if apply:
            for key, before, new in stale:
                # The gallery writer can LIST and PUT, but If-Match on this
                # bucket needs GetObject, which the viewer policy denies.
                # All publishers hold worker.lock. Recheck the exact key on
                # both sides of the ordinary site PUT, like gallery_ingest.
                if current(key) != before:
                    raise ValueError("Page changed during publication")
                response = client.put_object(
                    Bucket=gallery.LIVE,
                    Key=key,
                    Body=new,
                    ContentMD5=base64.b64encode(
                        hashlib.md5(new, usedforsecurity=False).digest()
                    ).decode(),
                    ContentType="text/html; charset=utf-8",
                    CacheControl="private, no-store",
                )
                if response["ETag"] != etag(new) or current(key) != etag(new):
                    raise ValueError("Receipt mismatch")
        print(
            "Verified",
            len(selected) + 1,
            "gallery pages.",
            len(stale),
            "writes" if apply else "pending",
        )


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["lightsail"]:
        lightsail()
    elif sys.argv[1:] == ["mac"]:
        mac()
    elif sys.argv[1] in ("links", "preview"):
        links(Path(sys.argv[2]), sys.argv[1] == "links")
    else:
        raise SystemExit("Expected lightsail, mac, preview or links")
