#!/usr/bin/env python3
"""Keep the OTEManager deployment and rollback bootable while reclaiming disk."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import time

K3S = "/usr/local/bin/k3s"
DOCKER = "/usr/bin/docker"
CTR_IMAGES = (K3S, "ctr", "-n", "k8s.io", "images")
OTE_REPO = "docker.io/otemanager-local/app"
DEV_TAG = re.compile(rf"{re.escape(OTE_REPO)}:dev-([0-9]{{10}})-[\w.-]+")
WORKLOADS = "deploy,sts,ds,rs,job,cronjob,pod"
BUILDERS = ("default", "zoer-capped-6g")


def run(*args, timeout=60):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def normalize(ref):
    ref = ref.split("://", 1)[-1]
    return f"docker.io/{ref}" if ref.startswith("otemanager-local/") else ref


def cluster_images(namespace):
    items = json.loads(run(
        K3S, "kubectl", "--request-timeout=15s", "get", WORKLOADS, "-A", "-o", "json",
    ))["items"]
    protected = set()
    current = rollback = None
    for item in items:
        kind, spec, meta = item["kind"], item["spec"], item["metadata"]
        status = item.get("status", {})
        if kind == "ReplicaSet" and not spec.get("replicas"):
            continue
        if kind == "Pod" and status.get("phase") in {"Succeeded", "Failed"}:
            continue
        if kind == "Deployment":
            previous = meta.get("annotations", {}).get("ote.previous-image")
            if previous:
                protected.add(normalize(previous))
            if (meta["namespace"], meta["name"]) == (namespace, "otemanager"):
                current = next(
                    normalize(container["image"])
                    for container in spec["template"]["spec"]["containers"]
                    if container["name"] == "app"
                )
                rollback = normalize(previous) if previous else None
        template = spec["jobTemplate"]["spec"] if kind == "CronJob" else spec
        pod_spec = spec if kind == "Pod" else template["template"]["spec"]
        for key in ("containers", "initContainers", "ephemeralContainers"):
            protected.update(normalize(c["image"]) for c in pod_spec.get(key, []))
        if kind == "Pod":
            for key in ("containerStatuses", "initContainerStatuses", "ephemeralContainerStatuses"):
                protected.update(
                    normalize(c["imageID"]) for c in status.get(key, [])
                    if c.get("imageID")
                )
    if not current or not current.startswith(f"{OTE_REPO}:"):
        raise RuntimeError(f"Cannot identify the {namespace}/otemanager deployment image")
    if rollback and not rollback.startswith(f"{OTE_REPO}:"):
        raise RuntimeError(f"Unexpected OTEManager rollback image {rollback}")
    return current, rollback, protected


def containerd_images():
    targets = {}
    for line in run(*CTR_IMAGES, "ls").splitlines()[1:]:
        name, _, digest, *_ = line.split()
        targets.setdefault(digest, set()).add(name)
    return targets


def cleanup_images(args, cutoff):
    current, rollback, protected = cluster_images(args.namespace)
    targets = containerd_images()
    all_refs = set().union(*targets.values())
    required = {ref for ref in (current, rollback) if ref}
    if missing := required - all_refs:
        raise RuntimeError(f"Required containerd images are missing: {', '.join(sorted(missing))}")
    for name, ref in (("current", current), ("rollback", rollback)):
        if ref is None:
            continue
        if args.apply:
            run(*CTR_IMAGES, "label", ref, "io.cri-containerd.pinned=pinned")
            status = json.loads(run(K3S, "crictl", "inspecti", ref))["status"]
            if not status.get("pinned"):
                raise RuntimeError(f"K3s did not report {ref} as pinned")
        print(f"Keep {name} {ref}")
    if not rollback:
        print("No rollback is recorded. Skipping OTEManager image removal.")
        return

    docker_refs = {
        normalize(ref) for ref in run(
            DOCKER, "image", "ls", "--format", "{{.Repository}}:{{.Tag}}",
            OTE_REPO.removeprefix("docker.io/"),
        ).splitlines()
    }
    timestamps = {
        ref: int(match[1]) for ref in all_refs | docker_refs
        if (match := DEV_TAG.fullmatch(ref))
    }
    newest = set(sorted(timestamps, key=lambda ref: (timestamps[ref], ref), reverse=True)[:args.keep])
    old = {ref for ref, created in timestamps.items() if created < cutoff} - newest

    # Re-read live references just before selecting what to remove. A normal
    # rollout uses a freshly built tag and a rollback uses the protected tag.
    latest, previous, live = cluster_images(args.namespace)
    if (current, rollback) != (latest, previous):
        print("OTEManager deployment changed. Skipping image removal this run.")
        return
    protected |= live
    # Keep the entire manifest group if one of its tags or aliases is protected.
    for refs in targets.values():
        if refs & protected:
            protected |= refs
    old -= protected

    for refs in targets.values():
        if not refs & old:
            continue
        # containerd can keep a config-ID alias for a locally imported image.
        # Remove it only when all the named references are eligible OTE tags.
        aliases = {ref for ref in refs if ref.startswith(("sha256:", f"{OTE_REPO}@sha256:"))}
        remove = refs & old
        if refs - aliases <= old:
            remove |= aliases
        print(f"{'Remove' if args.apply else 'Would remove'} from containerd: {', '.join(sorted(remove))}")
        if args.apply:
            run(*CTR_IMAGES, "rm", "--sync", *sorted(remove), timeout=300)

    for ref in sorted(docker_refs & old):
        print(f"{'Remove' if args.apply else 'Would remove'} from Docker: {ref}")
        if args.apply:
            run(DOCKER, "image", "rm", "--no-prune", ref)


def disk_usage():
    fs = os.statvfs("/")
    used = fs.f_blocks - fs.f_bfree
    return 100 * used / (used + fs.f_bavail)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Apply changes instead of printing a preview")
    parser.add_argument("--images-only", action="store_true", help="Skip Docker build cache cleanup")
    parser.add_argument("--namespace", default="otemanager")
    parser.add_argument("--keep", type=int, default=3, help="Minimum number of newest dev tags to keep")
    args = parser.parse_args()
    if args.keep < 0:
        parser.error("--keep must be at least zero")

    with open("/run/lock/k3s-node-cleanup.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        before = disk_usage()
        print(f"Root filesystem usage before cleanup: {before:.1f}%")
        failures = []
        try:
            cleanup_images(args, time.time() - 24 * 3600)
        except (RuntimeError, subprocess.SubprocessError) as error:
            failures.append(f"OTEManager image cleanup: {error}")
        if not args.images_only:
            age = "24h" if before >= 75 else "72h"
            for builder in BUILDERS:
                print(f"{'Prune' if args.apply else 'Would prune'} unused cache older than {age}: {builder}")
                if args.apply:
                    try:
                        print(run(DOCKER, "buildx", "prune", "--builder", builder, "--force",
                                  "--filter", f"until={age}", timeout=300))
                    except subprocess.SubprocessError as error:
                        failures.append(f"Build cache cleanup for {builder}: {error}")
        after = disk_usage()
        print(f"Root filesystem usage after cleanup: {after:.1f}%")
        if args.apply and not args.images_only and after >= 80:
            failures.append(f"Root filesystem is still at {after:.1f}%. Inspect remaining disk usage.")
        if failures:
            raise RuntimeError("\n".join(failures))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from error
