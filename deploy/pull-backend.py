#!/usr/bin/env python3
import hashlib
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPOSITORY = "NekoNyangYee/Thkim-Lab-BE"
RELEASE = "neko-backend-production"
ASSET_NAME = re.compile(r"backend-([0-9a-f]{40})\.tar\.gz")
SCRIPT_DIR = Path(__file__).resolve().parent
STATE_FILE = SCRIPT_DIR / "last-deployed"
FAILED_FILE = SCRIPT_DIR / "failed-asset"


def github_api(path):
    request = Request(
        f"https://api.github.com/repos/{REPOSITORY}/{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "thkim-lab-pi-deploy"},
    )
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def download_image(name, expected_digest, archive):
    url = f"https://github.com/{REPOSITORY}/releases/download/{RELEASE}/{name}"
    digest = hashlib.sha256()
    with urlopen(url, timeout=45) as response, archive.open("wb") as target:
        while chunk := response.read(1024 * 1024):
            digest.update(chunk)
            target.write(chunk)
    if f"sha256:{digest.hexdigest()}" != expected_digest:
        raise RuntimeError("Release asset digest verification failed")


def deploy():
    try:
        release = github_api(f"releases/tags/{RELEASE}")
    except HTTPError as error:
        if error.code != 404:
            raise
        return

    assets = [
        asset for asset in release["assets"]
        if asset["state"] == "uploaded" and ASSET_NAME.fullmatch(asset["name"])
    ]
    if not assets:
        return

    asset = max(assets, key=lambda item: item["id"])
    revision = ASSET_NAME.fullmatch(asset["name"]).group(1)
    if STATE_FILE.is_file() and STATE_FILE.read_text().strip() == revision:
        return
    if FAILED_FILE.is_file() and FAILED_FILE.read_text().strip() == str(asset["id"]):
        return
    if github_api("git/ref/heads/main")["object"]["sha"] != revision:
        return

    expected_digest = asset.get("digest")
    if not expected_digest or not re.fullmatch(r"sha256:[0-9a-f]{64}", expected_digest):
        raise RuntimeError("Release asset lacks a valid SHA-256 digest")

    with TemporaryDirectory(prefix="backend-", dir=SCRIPT_DIR) as directory:
        archive = Path(directory) / asset["name"]
        download_image(asset["name"], expected_digest, archive)
        if github_api("git/ref/heads/main")["object"]["sha"] != revision:
            return
        try:
            subprocess.run(
                ["bash", str(SCRIPT_DIR / "replace-backend.sh"), revision, str(archive)],
                check=True,
            )
        except subprocess.CalledProcessError:
            FAILED_FILE.write_text(f'{asset["id"]}\n')
            raise
    next_state = STATE_FILE.with_suffix(".tmp")
    next_state.write_text(revision + "\n")
    next_state.replace(STATE_FILE)
    FAILED_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    deploy()
