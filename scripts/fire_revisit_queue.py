"""Causal FIRESENSE replay. No camera, notifications, deployment or field evidence."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path

from generic_agents.smoke_sequence import _aligned
from scripts import fire_revisit_cadence as prior
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

PIN = "be02f72c32094663d4b69b9498fe9f6ddcd943b917c28cfc82f3566e590f9ec3"
MODES = ("rolling", "waiting", "after_attempt", "merged")
MINIMUM, LIMIT, QUIET = 2, 60, 5


def read(path, pin):
    check(not path.is_symlink())
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == pin, "Record mismatch")
    return json.loads(raw)


def stamp(view):
    return view.observation.captured_at.astimezone(timezone.utc)


def reference(view):
    if view is None:
        return None
    obs = view.observation
    return dict(
        at=stamp(view).isoformat(),
        key=obs.frame_id,
        view=obs.view_id,
        pixels=view.pixels_sha256.hex(),
        scores=digest([obs.score, obs.box, obs.second_score, obs.second_box]),
    )


def overlaps(a, b):
    return any(
        _aligned(x, y, 0.40)
        for x in prior.candidate_boxes(a.observation)
        for y in prior.candidate_boxes(b.observation)
    )


class Queue:
    """One ordered feed. Select the first comparable exposure before examining its boxes."""

    def __init__(self, scope, source, mode="merged"):
        check(mode in MODES and scope.strip() and source.strip())
        self.feed = (scope, source)
        self.mode = mode
        self.last = self.anchor = self.muted = None
        self.quiet_until = None

    def interrupt(self):
        """Transport break or explicit clock reset. Start a fresh stream generation."""
        expired = self.anchor is not None
        self.last = self.anchor = self.muted = self.quiet_until = None
        return expired

    def expire(self, now):
        """A timer can close a silent request without requiring another exposure."""
        check(now.utcoffset() is not None)
        now = now.astimezone(timezone.utc)
        if self.muted is not None and now > self.quiet_until:
            self.muted = self.quiet_until = None
        if (
            self.anchor is not None
            and (now - stamp(self.anchor)).total_seconds() > LIMIT
        ):
            self.anchor = None
            return True
        return False

    def mute(self, view, now):
        if self.mode in ("after_attempt", "merged"):
            self.muted = view
            self.quiet_until = now + timedelta(seconds=QUIET)

    def push(self, view, weak):
        obs = view.observation
        check((obs.scope_id, obs.source_id) == self.feed and type(weak) is bool)
        now = stamp(view)
        alarm = obs.score >= 0.5
        action = dict(alarm=alarm, weak=weak, request=None, result=None, hold=None)
        if self.last is not None:
            if now == stamp(self.last) and reference(view) == reference(self.last):
                return dict(action, alarm=False, hold="replay")
            if now <= stamp(self.last):
                if self.anchor is not None:
                    action["result"] = "clock_reset"
                self.anchor = self.muted = self.quiet_until = None
                # Do not admit late weak frames. Keep the watermark until an explicit restart.
                return dict(action, hold="out_of_order")
            if obs.view_id != self.last.observation.view_id:
                if self.interrupt():
                    action["result"] = "view_changed"
        self.last = view
        if self.expire(now):
            action["result"] = "expired"
        if alarm:
            if self.anchor is not None:
                action["result"] = "primary"
                self.anchor = None
            self.mute(view, now)
            return action
        if not obs.view_id.strip():
            return dict(action, hold="missing_view")
        if self.anchor is not None:
            first = self.anchor
            delay = (now - stamp(first)).total_seconds()
            if delay < MINIMUM:
                status = "early"
            elif not prior.fixed.comparable_views(view, [first]):
                status = "incomparable"
            else:
                status = prior.match(first.observation, obs)
            if status in ("early", "incomparable") and self.mode != "rolling":
                return dict(action, hold=status, request="joined" if weak else None)
            action["result"] = status
            self.anchor = None
            if self.mode == "after_attempt":
                self.mute(first, now)
            elif status == "supported":
                self.mute(view, now)
            if status == "supported":
                return dict(action, request="answered" if weak else None)
        if weak and prior.candidate_boxes(obs):
            if self.muted is not None and overlaps(self.muted, view):
                self.mute(self.muted, now)
                action["request"] = "quiet"
            else:
                self.anchor = view
                self.muted = self.quiet_until = None
                action["request"] = "opened"
        return action

    def snapshot(self):
        return dict(
            version=1,
            mode=self.mode,
            feed=list(self.feed),
            last=reference(self.last),
            anchor=reference(self.anchor),
            muted=reference(self.muted),
            quiet=self.quiet_until.isoformat() if self.quiet_until else None,
        )

    @classmethod
    def recover(cls, path, pin, scope, source, mode, lookup):
        """Restore only pinned state with hash-verified original frames and model scores."""
        q = cls(scope, source, mode)
        state = read(path, pin)
        check(state["feed"] == list(q.feed) and state["mode"] == mode)
        for field in ("last", "anchor", "muted"):
            ref = state[field]
            if ref is not None:
                frame = lookup(ref["at"], ref["key"])
                check(
                    (frame.observation.scope_id, frame.observation.source_id) == q.feed
                )
                setattr(q, field, frame)
        if q.muted is not None:
            latest = stamp(q.last) + timedelta(seconds=QUIET)
            # Intervening frames without a weak signal must not extend the silence window.
            saved = datetime.fromisoformat(state["quiet"])
            check(stamp(q.last) <= saved <= latest)
            q.quiet_until = saved
        check(q.snapshot() == state, "Different frame or model during recovery")
        return q


def observations(root, meta, items, clip):
    """Verify the pinned open prefix. Never feed the excluded tail or prior pair outcomes."""
    check(meta["sha256"] == clip["source"])
    samples = clip["samples"]
    check([x["frame"] for x in items[len(samples) :]] == clip["excluded"])
    history = []
    stream = prior.source.frames(root, meta, items)
    for (row, raw), original in zip(islice(stream, len(samples)), samples, strict=True):
        frame = prior.SmokeFrame(
            "archive",
            meta["sha256"],
            "stream",
            row["jpeg"],
            prior.EPOCH + timedelta(seconds=row["media"]),
            row["primary"],
            row["box"],
            row["secondary"],
            row["secondary_box"],
        )
        image = prior.detector._decode(raw)
        view = prior.fixed.camera_view(frame, image)
        weak = prior.weak_signal(view, image, history)
        check(
            (row["frame"], row["media"], row["jpeg"], frame.score >= 0.5, weak)
            == tuple(original[k] for k in ("frame", "seconds", "jpeg", "alarm", "weak"))
        )
        history = (history + [view])[-32:]
        yield view, weak, raw, row


def replay(root, meta, items, clip, checkpoints):
    key = meta["sha256"]
    queues = {mode: Queue("archive", key, mode) for mode in MODES}
    steps = []
    resumed = None
    pins = []
    last_saved = set()
    saved = {}

    def restore(at, h):
        obs, raw = saved[at, h]
        check(sha256(raw).hexdigest() == h)
        return prior.fixed.camera_view(obs, prior.detector._decode(raw))

    for view, weak, raw, row in observations(root, meta, items, clip):
        results = {mode: q.push(view, weak) for mode, q in queues.items()}
        check(all(x["alarm"] == row["alarm"] for x in results.values()))
        steps.append(
            dict(
                frame=row["frame"],
                seconds=row["media"],
                jpeg=row["jpeg"],
                decisions=results,
            )
        )
        q = queues["merged"]
        if resumed is not None:
            check(
                resumed.push(view, weak) == results["merged"]
                and resumed.snapshot() == q.snapshot(),
                "Diverged after recovery",
            )
        phase = (
            "open" if q.anchor is not None else "muted" if q.muted is not None else None
        )
        saved[stamp(view).isoformat(), row["jpeg"]] = (view.observation, raw)
        retain = {
            (stamp(v).isoformat(), v.observation.frame_id)
            for v in (view, q.anchor, q.muted)
            if v is not None
        }
        saved = {k: v for k, v in saved.items() if k in retain}
        if phase and phase not in last_saved:
            last_saved.add(phase)
            path = checkpoints / (key + "-" + phase + ".json")
            pin = freeze(path, q.snapshot())
            resumed = Queue.recover(path, pin, "archive", key, "merged", restore)
            # Re-deliver the last consumed frame across the process boundary.
            echo = resumed.push(view, weak)
            check(
                echo["hold"] == "replay"
                and not echo["alarm"]
                and resumed.snapshot() == q.snapshot()
            )
            pins.append(dict(phase=phase, pin=pin, frame=row["frame"]))
    end = {m: q.interrupt() for m, q in queues.items()}
    if resumed is not None:
        check(resumed.interrupt() == end["merged"])
    return dict(name=clip["name"], source=key, steps=steps, end=end, checkpoints=pins)


def count(clips, mode):
    tally = Counter()
    closed = Counter()
    holds = Counter()
    requests = Counter()
    first_hits = []
    for clip in clips:
        rows = clip["steps"]
        actions = [r["decisions"][mode] for r in rows]
        alarms = [
            r["seconds"] for r, a in zip(rows, actions, strict=True) if a["alarm"]
        ]
        hits = [
            r["seconds"]
            for r, a in zip(rows, actions, strict=True)
            if a["result"] == "supported"
        ]
        if hits:
            first_hits.append(
                dict(
                    name=clip["name"],
                    seconds=hits[0],
                    primary=alarms[0] if alarms else None,
                )
            )
        requests.update(a["request"] for a in actions if a["request"])
        holds.update(a["hold"] for a in actions if a["hold"])
        closed.update(a["result"] for a in actions if a["result"])
        if clip["end"][mode]:
            closed["end_of_clip"] += 1
        tally.update(
            clips=1,
            frames=len(actions),
            weak=sum(a["weak"] for a in actions),
            primary_frames=len(alarms),
            primary_clips=int(bool(alarms)),
            request_clips=int(any(a["request"] == "opened" for a in actions)),
            supported_clips=int(bool(hits)),
            supported_periods=prior.periods(hits),
            earlier_clips=int(bool(alarms and hits and hits[0] < alarms[0])),
        )
    check(
        sum(closed.values()) == requests["opened"]
        and sum(requests.values()) == tally["weak"]
    )
    return dict(
        **tally,
        requests=dict(requests),
        closed=dict(closed),
        skipped=dict(holds),
        first=first_hits,
    )


def run(root, previous, cadence, out):
    import cv2

    cv2.setNumThreads(1)
    packet = read(cadence / "cadence.json", PIN)
    check(
        packet["pairs"] == prior.source.PAIRED
        and not packet["acceptance"]
        and not packet["field_evidence"]
    )
    for file in (
        prior.__file__,
        prior.source.__file__,
        prior.detector.__file__,
        prior.fixed.__file__,
        *(
            Path(prior.detector.__file__).with_name(name)
            for name in ("smoke_sequence.py", "smoke_triage.py")
        ),
    ):
        check(
            sha256(Path(file).read_bytes()).hexdigest()
            == packet["code"][Path(file).name]
        )
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    checkpoints = out / "checkpoints"
    checkpoints.mkdir(mode=0o700, exist_ok=True)
    private_folder(checkpoints)
    with ThreadPoolExecutor(4) as pool:
        tasks = []
        for (name, meta, items), clip in zip(
            prior.source.exposures(root, previous), packet["clips"], strict=True
        ):
            check(name == clip["name"])
            tasks.append(pool.submit(replay, root, meta, items, clip, checkpoints))
        clips = [task.result() for task in tasks]
    check(len(clips) == 22 and sum(len(c["steps"]) for c in clips) == 2626)
    pin = freeze(
        out / "stream.json",
        dict(
            source=PIN,
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            clips=clips,
            deadline=LIMIT,
            minimum=MINIMUM,
            quiet=QUIET,
            acceptance=False,
            field_evidence=False,
        ),
    )
    groups = {
        "all": clips,
        "positive": [c for c in clips if c["name"].startswith("pos")],
        "negative": [c for c in clips if c["name"].startswith("neg")],
    }
    metrics = {k: {m: count(v, m) for m in MODES} for k, v in groups.items()}
    return freeze(
        out / "summary.json",
        dict(
            stream=pin,
            metrics=metrics,
            restored=dict(Counter(x["phase"] for c in clips for x in c["checkpoints"])),
            acceptance=False,
            field_evidence=False,
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("root", "previous", "cadence", "out"):
        parser.add_argument(label, type=Path)
    print(run(**vars(parser.parse_args())))
