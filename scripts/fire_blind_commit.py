"""Seal predictions on the fixed HPWREN cohort, independent of human review.

The inference process only receives the public key. No labels, usernames,
predictions, image bytes or individual outcomes are published to the console.
"""
import argparse
import json
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
from multiprocessing import get_context
import os
from pathlib import Path

from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.bindings import crypto_box_SEALBYTES

from scripts import fire_blind_infer as infer
from scripts.fire_blind_archive import HOLDOUT, load_pack
from scripts.fire_blind_infer import check, digest, encode, freeze
from scripts.fire_blind_server import private_folder, publish

# All packets for this collection have identical length, even with no hits.
CAPACITY = 256 * 1024


def private(path):
    check(path.resolve() == path.absolute(), "Linked location")
    private_folder(path)
    return path


def read(path):
    private(path.parent)
    check(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
          and not path.stat().st_mode & 0o077, "Missing or non-private file")
    return path.read_bytes()


def prepare(folder, custody):
    check(not folder.resolve().is_relative_to(custody.resolve())
          and not custody.resolve().is_relative_to(folder.resolve()), "Separate the two folders")
    for path in (folder, custody):
        path.mkdir(mode=0o700, exist_ok=True)
        private(path)
    target = custody / "private.key"
    if not target.exists():
        check(not any(folder.iterdir()) and not any(custody.iterdir()), "Recover the original key")
        publish(target, bytes(PrivateKey.generate()))
    public = bytes(PrivateKey(read(target)).public_key)
    if not (folder / "public.key").exists():
        check(not any(folder.iterdir()), "Unexpected inference files")
        publish(folder / "public.key", public)
    check(read(folder / "public.key") == public, "Mismatched key pair")


def sequences(archive):
    check(getattr(archive, "allow_model_access", True), "Review-only archive")
    # The digest identifies a clip across different, independently assigned review IDs.
    seqs = [infer.Sequence(v.digest[:32], v.epochs, (v.digest,), video=v)
            for v in archive.clips.values()]
    check(seqs and len({s.key for s in seqs}) == len(seqs), "Duplicate recording")
    return sorted(seqs, key=lambda s: s.key)


def archive_for(root, key, boundary):
    if boundary:
        from scripts.fire_boundary_review import load_windows
        return load_windows(root, key)
    return load_pack(root, key, verify_bytes=True)


def binding(archive):
    from scripts.fire_boundary_review import BoundaryArchive, BINDING
    return BINDING if isinstance(archive, BoundaryArchive) else HOLDOUT


def plan_for(seqs, public, collection=HOLDOUT, version=2):
    check(type(version) is int and version in (1, 2))
    recipe = infer.recipe(True)
    if collection != HOLDOUT:
        from scripts.fire_boundary_review import BINDING
        check(collection == BINDING)
        for name in ("fire_boundary_review.py", "fire_boundary_archive.py"):
            recipe["sources"][name] = sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
    return dict(archive=collection, recipe=recipe, inputs=[s.identity() for s in seqs],
                public=public.hex(), version=version, capacity=CAPACITY, field_evidence=False,
                acceptance=False, training=False)


def pack(seq, run, rows, public):
    check([r["epoch"] for r in rows] == list(seq.epochs)
          and all(set(infer.ARMS) <= r.keys() for r in rows), "Incomplete comparison")
    data = encode(dict(run=run, source=seq.hashes[0], rows=rows))
    check(len(data) <= CAPACITY, "Increase capacity in a new plan")
    return SealedBox(PublicKey(public)).encrypt(data.ljust(CAPACITY))


def _predict(seq, run, public):
    # Encryption happens in the worker. Only the sealed packet crosses processes.
    return pack(seq, run, infer.predict(seq), public)


def _path(folder, seq):
    return folder / (seq.key + ".sealed")


def packet_checksum(payload, key, version):
    """V1 is retained for in-progress or previously committed private archives."""
    check(type(version) is int and version in (1, 2))
    check(len(key) == 32)
    return sha256((key.encode() if version == 2 else b"") + payload).hexdigest().encode()


def validate(blob, run, key, version):
    check(len(blob) == 64 + 64 + CAPACITY + crypto_box_SEALBYTES and blob[:64] == run.encode()
          and blob[64:128] == packet_checksum(blob[128:], key, version), "Damaged checkpoint")
    return sha256(blob).hexdigest()


def record(folder, seq, run, payload, version=2):
    data = run.encode() + packet_checksum(payload, seq.key, version) + payload
    validate(data, run, seq.key, version)
    publish(_path(folder, seq), data)


def checkpoint(folder, seqs, run, version=2):
    sealed, bodies = {}, set()
    for seq in seqs:
        path = _path(folder, seq)
        if path.exists() or path.is_symlink():
            raw = read(path)
            sealed[seq.key] = validate(raw, run, seq.key, version)
            bodies.add(sha256(raw[128:]).digest())
    check({p.stem for p in folder.glob("*.sealed")} == sealed.keys(), "Foreign packet")
    check(len(bodies) == len(sealed), "Duplicate checkpoint")
    if (folder / "index.json").exists():
        check(len(sealed) == len(seqs) and
              read(folder / "index.json") == encode(dict(run=run, packets=sealed)),
              "Changed sealed run")
    return sealed


def commit(root, folder, workers, *, boundary=False):
    private(folder)
    public = read(folder / "public.key")
    PublicKey(public)
    archive = archive_for(root, bytes(32), boundary)
    seqs = sequences(archive)
    path = folder / "plan.json"
    version = json.loads(read(path))["version"] if path.exists() else 2
    plan = plan_for(seqs, public, binding(archive), version)
    run = freeze(path, plan)
    sealed = checkpoint(folder, seqs, run, version)
    todo = [s for s in seqs if s.key not in sealed]
    print(f"Verified {len(sealed)}/{len(seqs)}. Plan {run}", flush=True)
    if todo:
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"),
                                 initializer=infer.init, initargs=(root,)) as pool:
            tasks = {pool.submit(_predict, s, run, public): s for s in todo}
            for count, job in enumerate(as_completed(tasks), 1):
                record(folder, tasks[job], run, job.result(), version)
                print(f"Sealed {len(sealed)+count}/{len(seqs)}", flush=True)
    check(plan_for(seqs, public, binding(archive), version) == plan, "Runtime or sources changed")
    sealed = checkpoint(folder, seqs, run, version)
    check(len(sealed) == len(seqs), "Missing packets")
    return freeze(folder / "index.json", dict(run=run, packets=sealed))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    keys = commands.add_parser("prepare")
    keys.add_argument("output", type=Path)
    keys.add_argument("custody", type=Path)
    run = commands.add_parser("run")
    run.add_argument("root", type=Path)
    run.add_argument("output", type=Path)
    run.add_argument("--boundary", action="store_true", help="Separate cross-file holdout only")
    run.add_argument("--workers", type=int, choices=range(1, 9), default=2)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.output, args.custody)
    else:
        print("Sealed index", commit(args.root, args.output, args.workers, boundary=args.boundary))


if __name__ == "__main__":
    main()
