"""Causal camera scheduling and optional evidence. Never dispatch an alarm here."""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite

from generic_agents import smoke_detector as detector, smoke_fixed_view as fixed
from generic_agents.smoke_sequence import SmokeFrame, _aligned, _box, _unit
from scripts.fire_blind_infer import check


# An ordinal-only movie is never assigned this clock.
CLOCKS = {"full": (0, False), "1s": (1, False), "10s": (10, False), "60s": (60, False),
          "10s+": (10, True), "60s+": (60, True)}
ARMS = ("base", "prior", "contrast", "extra", "joint", "history")
HEADS = ("prior", "contrast", "contrast_extra")


class Sampling:
    """Take the first new frame at/after each tick. Never backfill a missed tick."""

    def __init__(self, setting, phase):
        self.interval, self.adaptive = CLOCKS[setting]
        check(type(phase) is int and 0 <= phase < max(1, self.interval))
        self.phase = phase
        self.until = self.last = self.tick = self.fast = None
        self.pending = False

    def observe(self, now):
        check(not self.pending and isfinite(now) and (self.last is None or now > self.last))
        self.last = now
        if self.tick is None:
            self.tick = now + self.phase
        self.regular = now >= self.tick
        if self.regular:
            self.tick = (self.tick + (1 + int((now-self.tick)//self.interval))*self.interval
                         if self.interval else now)
        elif self.until is None or now > self.until or now < self.fast:
            return False
        self.pending = True
        return True

    def complete(self, weak):
        check(self.pending and type(weak) is bool)
        self.pending = False
        if self.adaptive:
            if self.regular and weak:
                self.until = self.last + 10
            self.fast = self.last + 1


def prompts(raw):
    check(set(raw) == set(HEADS))
    boxes = []
    for name in HEADS:
        row = raw[name]
        if row is None:
            boxes.append(None)
        else:
            check(isfinite(row["score"]) and _box(row["before"]) and type(row["prompt"]) is bool)
            boxes.append(tuple(row["before"]) if row["prompt"] else None)
    return tuple(boxes)


def aligned(box, candidates):
    return bool(box and any(x and _aligned(box, x, .5) for x in candidates))


def weak_boxes(p, a, s, b):
    check(_unit(p) and _unit(s))
    return [box for score, box, limit in ((p, a, .20), (s, b, .50))
            if box and score >= limit and not detector._broad(box)]


def extra(raw, weak, good, past=()):
    """All optional. Same-frame corroboration or a changed location on a comparable prior."""
    prior, current, more = raw
    same = bool(current and good and aligned(current, weak))
    repeat = bool(current and good and any(
        x and _aligned(x, current, .5) and not _aligned(x, current, .9) for x in past))
    return (None, prior, current, more, current if same else None, current if same or repeat else None)


@dataclass(frozen=True)
class Picture:
    stamp: float
    view: fixed.CameraView
    good: bool
    heads: tuple


def picture(source, stamp, key, pair, raw, proposals):
    check(isfinite(stamp) and _unit(pair["primary"]) and _unit(pair["secondary"]))
    moment = datetime.fromtimestamp(stamp, timezone.utc)
    frame = SmokeFrame("replay", source, source, key, moment, pair["primary"], pair["box"],
                       pair["secondary"], pair["secondary_box"])
    image = detector._decode(raw)
    view = fixed.CameraView(observation=frame, details=(), **fixed.landmarks(image))
    result = detector._observation(detector._judge(frame, (), .5), image)
    good = result["observation_issue"] != "low_detail"
    return Picture(stamp, view, good, prompts(proposals))


class Timeline:
    """One immutable ordered stream. Only observed predecessors participate in decisions."""

    def __init__(self, frames):
        self.frames = frames
        self.memo = {}
        check(len(frames) > 0)
        check(all(x.stamp < y.stamp for x, y in zip(frames, frames[1:])))
        check(len({(v.view.observation.scope_id, v.view.observation.source_id, v.view.observation.view_id)
                   for v in frames}) == 1)

    def verdict(self, i, history):
        check(type(i) is int and 0 <= i < len(self.frames) and type(history) is tuple)
        check(len(history) <= 32 and all(type(h) is int and 0 <= h < i for h in history)
              and tuple(sorted(set(history))) == history)
        key = i, history
        if key in self.memo:
            return self.memo[key]
        point = self.frames[i]
        frame = point.view.observation
        prior = []
        need = .2 <= frame.score < .5 or (frame.score < .5 and point.good and point.heads[1])
        if need:
            prior = fixed.comparable_views(point.view, [self.frames[j].view for j in history])
        current = detector._judge(frame, tuple(v.observation for v in prior), .5)
        base = current["follow_up_box"]
        check(current["alarm"] == (frame.score >= .5) and current["follow_up"] == bool(base))
        if base:
            boxes = (tuple(base),)*len(ARMS)
            weak = False
        else:
            locations = weak_boxes(frame.score, frame.box, frame.second_score, frame.second_box)
            eligible = {id(v) for v in prior}
            past = [self.frames[j].heads[1] for j in history if id(self.frames[j].view) in eligible
                    and self.frames[j].good and 2 <= point.stamp-self.frames[j].stamp <= 30]
            boxes = extra(point.heads, locations, point.good, past)
            weak = bool(point.good and (locations or point.heads[1]))
        result = current["alarm"], boxes, weak
        self.memo[key] = result
        return result

    def run(self, setting, phase):
        clock = Sampling(setting, phase)
        history = deque(maxlen=32)
        seen, boosts = [], 0
        for i, point in enumerate(self.frames):
            if not clock.observe(point.stamp):
                continue
            alarm, boxes, weak = self.verdict(i, tuple(history))
            boosts += int(not clock.regular)
            clock.complete(weak)
            seen.append((i, alarm, boxes))
            history.append(i)
        return seen, boosts
