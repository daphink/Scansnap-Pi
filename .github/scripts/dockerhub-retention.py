"""Keep two stable ScanSnap Pi releases on Docker Hub."""

import argparse
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


HUB = "https://hub.docker.com"
REPOSITORY = "daphink/scansnap-pi"
TAGS = f"{HUB}/v2/namespaces/daphink/repositories/scansnap-pi/tags"
STABLE_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def read_tags():
    tags = {}
    page = 1
    while True:
        with urlopen(f"{TAGS}?page_size=100&page={page}", timeout=15) as response:
            result = json.load(response)
        tags.update((tag["name"], tag.get("digest")) for tag in result["results"])
        if not result["next"]:
            return tags
        page += 1


def retention_plan(tags, published_version=None):
    versions = sorted(
        (name for name in tags if STABLE_VERSION.fullmatch(name)),
        key=lambda name: tuple(map(int, name.split("."))),
        reverse=True,
    )
    if published_version and published_version not in versions:
        raise RuntimeError(f"Published tag {published_version} is not visible on Docker Hub yet.")
    if not versions or not tags.get("latest") or tags["latest"] != tags[versions[0]]:
        raise RuntimeError("Docker Hub latest must point to the newest stable release before cleanup.")
    return versions[:2], versions[2:]


def dockerhub_access_token():
    secret = os.environ.get("DOCKERHUB_CLEANUP_TOKEN")
    if not secret:
        raise RuntimeError("Set DOCKERHUB_CLEANUP_TOKEN to a Docker Hub token with delete permission.")
    request = Request(
        f"{HUB}/v2/auth/token",
        data=json.dumps({"identifier": "daphink", "secret": secret}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=15) as response:
        return json.load(response)["access_token"]


def delete_tag(tag, token):
    request = Request(
        f"{HUB}/v2/repositories/{REPOSITORY}/tags/{tag}/",
        method="DELETE",
        headers={"Authorization": f"JWT {token}"},
    )
    try:
        with urlopen(request, timeout=30):
            pass
    except HTTPError as error:
        if error.code != 404:
            raise RuntimeError(
                f"Could not delete Docker Hub tag {tag} (HTTP {error.code}). "
                "Check the token's delete permission and the repository's tag settings."
            ) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Delete old tags. Default is a preview.")
    parser.add_argument("--published-version")
    args = parser.parse_args()

    for attempt in range(6):
        try:
            kept, obsolete = retention_plan(read_tags(), args.published_version)
            break
        except RuntimeError:
            if not args.published_version or attempt == 5:
                raise
            time.sleep(3)
    print(f"Retaining on Docker Hub: latest, {', '.join(kept)}", flush=True)
    print(f"Tags eligible for deletion: {', '.join(obsolete) or 'none'}", flush=True)
    if not args.apply or not obsolete:
        return

    token = dockerhub_access_token()
    for tag in reversed(obsolete):
        delete_tag(tag, token)

    for attempt in range(6):
        remaining, obsolete = retention_plan(read_tags())
        if remaining == kept and not obsolete:
            print("Verified the retained Docker Hub tags.", flush=True)
            return
        if attempt < 5:
            time.sleep(3)
    raise RuntimeError("Docker Hub does not yet show the expected retained tags.")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, RuntimeError, URLError, ValueError) as error:
        raise SystemExit(str(error)) from None
