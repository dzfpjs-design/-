"""Offline blind review. The caller authenticates roles and protects export and backup."""

from contextlib import closing, contextmanager
from fractions import Fraction
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from scripts.fire_blind_time import difference, valid_seconds


class Error(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


_ROLES = ("a", "b", "judge")
_FLAGS = {"field_evidence": False, "acceptance": False}
_SCHEMA = """
CREATE TABLE archive (manifest TEXT NOT NULL);
CREATE TABLE revisions (
    role TEXT NOT NULL, case_id TEXT NOT NULL, version INTEGER NOT NULL,
    request_id TEXT NOT NULL UNIQUE, submitted INTEGER NOT NULL, answer TEXT NOT NULL,
    saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY(role, case_id, version)
);
"""
_DELIVERED = """
CREATE TABLE delivered (
    role TEXT NOT NULL, case_id TEXT NOT NULL, frame INTEGER NOT NULL,
    PRIMARY KEY(role, case_id, frame)
)
"""


def _schema(db, upgrade):
    # Only upgrade the exact empty predecessor. No viewing history can be
    # inferred from an old saved answer, even for a completed review.
    definitions = {
        " ".join(sql.split()) for (sql,) in db.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT GLOB 'sqlite_*'"
        )
    }
    original = {" ".join(sql.split()) for sql in _SCHEMA.split(";") if sql.strip()}
    if definitions == original | {" ".join(_DELIVERED.split())}:
        return
    if upgrade and definitions == original and not db.execute("SELECT 1 FROM revisions LIMIT 1").fetchone():
        db.execute(_DELIVERED)
        return
    raise Error(409, "审阅档案格式不匹配，已保留原文件。")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hex(value, length=32):
    return isinstance(value, str) and len(value) == length and re.fullmatch("[a-fA-F0-9]+", value)


def _fields(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields.split()):
        raise Error(422, "资料字段不完整或包含多余内容。")


def _manifest(value):
    _fields(value, "seal cases")
    cases = value["cases"]
    if not _hex(value["seal"], 64) or not isinstance(cases, list) or not cases:
        raise Error(422, "请检查审阅清单和封存标识。")
    seen = set()
    for item in cases:
        _fields(item, "id group times")
        if not _hex(item["id"]) or not _hex(item["group"]) or item["id"].lower() in seen:
            raise Error(422, "样本编号重复或分组无效。")
        seen.add(item["id"].lower())
        times = item["times"]
        if (not isinstance(times, list) or not times or times[0] != 0
                or any(not valid_seconds(t) for t in times)
                or any(t >= u for t, u in zip(times, times[1:]))):
            raise Error(422, "画面时间需从零秒开始，按先后顺序排列。")
    return _json(value)


def _boxes(boxes):
    if not isinstance(boxes, list) or len(boxes) > 8:
        raise Error(422, "每张画面最多标记 8 个区域。")
    for box in boxes:
        if (not isinstance(box, list) or len(box) != 4
                or any(type(v) not in (float, int) or not 0 <= v <= 1 for v in box)
                or box[0] >= box[2] or box[1] >= box[3]):
            raise Error(422, "请在画面内重新框选烟雾区域。")

def _followup(answer, times, *, submit, legacy=False):
    first = answer["first"]
    marks = answer.get("followup", [])
    if not isinstance(marks, list) or len(marks) >= len(times):
        raise Error(422, "请检查首分钟的逐帧标记。")
    if answer["verdict"] != "smoke" or first is None:
        if marks:
            raise Error(422, "请先标记首次可见画面。")
        return
    frames = [i for i in range(first + 1, len(times)) if difference(times[i], times[first]) <= 60]
    eligible = set(frames)
    previous = first
    for mark in marks:
        _fields(mark, "frame verdict boxes")
        i, verdict, boxes = mark["frame"], mark["verdict"], mark["boxes"]
        if type(i) is not int or i <= previous or i not in eligible:
            raise Error(422, "请按拍摄时间逐张核对首分钟画面。")
        if verdict not in ("smoke", "clear", "uncertain", "pending"):
            raise Error(422, "请确认该画面是否有可辨烟雾。")
        _boxes(boxes)
        if boxes and verdict != "smoke":
            raise Error(422, "请核对当前画面的判断和烟雾区域。")
        if submit and (verdict == "pending" or (verdict == "smoke" and not boxes)):
            raise Error(422, "请完成首分钟内每张画面的判断和框选。")
        previous = i
    if submit and not legacy and [m["frame"] for m in marks] != frames:
        raise Error(422, "还有首分钟画面未复核，请逐张确认。")
    return (frames[-1] if frames and not legacy else first) + 1


def _validate(data, times, *, legacy=False):
    count = len(times)
    _fields(data, "version request_id submit answer")
    if (type(data["version"]) is not int or data["version"] < 0
            or not _hex(data["request_id"]) or type(data["submit"]) is not bool):
        raise Error(422, "保存请求无效，请重新打开当前样本。")
    answer = data["answer"]
    extra = " followup" if isinstance(answer, dict) and "followup" in answer else ""
    _fields(answer, "frame verdict first last_clear boxes note seen" + extra)
    seen = answer["seen"]
    if (not isinstance(seen, list) or len(seen) > count
            or any(type(i) is not int or not 0 <= i < count for i in seen)
            or any(i >= j for i, j in zip(seen, seen[1:]))):
        raise Error(422, "已查看的画面记录无效，请重新打开当前样本。")
    verdict, boxes, note = answer["verdict"], answer["boxes"], answer["note"]
    if verdict not in ("pending", "smoke", "clear", "uncertain"):
        raise Error(422, "请选择有效的判断结果。")
    if not isinstance(note, str) or len(note) > 500 or re.search(r"[\ud800-\udfff]", note):
        raise Error(422, "备注请使用有效文字，最多 500 字。")
    for name in ("frame", "first", "last_clear"):
        index = answer[name]
        if name != "frame" and index is None:
            continue
        if type(index) is not int or not 0 <= index < count:
            raise Error(422, "请选择当前样本中的画面。")
    _boxes(boxes)
    window_end = _followup(answer, times, submit=data["submit"], legacy=legacy)
    if data["submit"]:
        first, clear = answer["first"], answer["last_clear"]
        if verdict == "pending":
            raise Error(422, "请先选择判断结果。")
        if verdict == "smoke":
            if first is None or not boxes:
                raise Error(422, "请选择首次可见烟雾的画面，并框选烟雾区域。")
            if clear is not None and clear >= first:
                raise Error(422, "最后无烟画面应早于首次可见烟雾的画面。")
        elif boxes or first is not None or clear is not None:
            raise Error(422, "请清除烟雾区域和时间标记后再提交。")
        required = window_end if verdict == "smoke" else count
        if len(seen) < required or seen[required - 1] != required - 1:
            raise Error(422, "还有画面未查看，请看完后再提交。")
    return _json(answer)


def _overlap(a, b):
    # IoU >= 1/2, using exact decimal values at the threshold.
    left, t, r, d = (Fraction(str(v)) for v in a)
    x, y, u, v = (Fraction(str(n)) for n in b)
    area = max(0, min(r, u) - max(left, x)) * max(0, min(d, v) - max(t, y))
    return 3 * area >= (r - left) * (d - t) + (u - x) * (v - y)


def _agree(a, b):
    if any(a[k] != b[k] for k in ("verdict", "first", "last_clear")):
        return False
    left, right = a.get("followup", []), b.get("followup", [])
    return (len(left) == len(right) and _same_boxes(a, b)
            and all(x["frame"] == y["frame"] and x["verdict"] == y["verdict"] and _same_boxes(x, y)
                    for x, y in zip(left, right, strict=True)))


def _same_boxes(a, b):
    if len(a["boxes"]) != len(b["boxes"]):
        return False
    # Reassign earlier matches if a later box has only one possible partner.
    edges = [[j for j, other in enumerate(b["boxes"]) if _overlap(box, other)]
             for box in a["boxes"]]
    matches = {}

    def assign(i, seen):
        for j in edges[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in matches or assign(matches[j], seen):
                matches[j] = i
                return True
        return False

    return all(assign(i, set()) for i in range(len(edges)))


def _decision(reviews):
    if any(reviews.get(role, {}).get("state") != "done" for role in ("a", "b")):
        return "pending", None
    if _agree(reviews["a"]["answer"], reviews["b"]["answer"]):
        return "agreement", reviews["a"]["answer"]
    if reviews.get("judge", {}).get("state") == "done":
        return "adjudicated", reviews["judge"]["answer"]
    return "conflict", None


@contextmanager
def _new_file(path):
    """Publish only a complete, closed database, never replace an existing path."""
    try:
        fd, name = tempfile.mkstemp(dir=path.parent, suffix=".sqlite")
        os.close(fd)
        try:
            with closing(sqlite3.connect(name)) as db:
                yield db
                db.commit()
                if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise Error(500, "审阅档案校验失败，已停止写入。")
            if any(os.path.lexists(str(path) + ext) for ext in ("-wal", "-shm", "-journal")):
                raise Error(409, "该位置已有数据库相关文件，请更换保存位置。")
            os.link(name, path)
        finally:
            os.unlink(name)
    except FileExistsError as exc:
        raise Error(409, "目标文件已存在，请更换保存位置。") from exc
    except (OSError, sqlite3.Error) as exc:
        raise Error(503, "无法创建审阅档案，请检查保存位置和可用空间。") from exc


class Store:
    def __init__(self, path: Path, manifest: dict):
        self._path = Path(path).absolute()
        self._sealed = _manifest(manifest)
        self._cases = {c["id"]: c for c in json.loads(self._sealed)["cases"]}
        if not os.path.lexists(self._path):
            try:
                with _new_file(self._path) as db:
                    db.executescript(_SCHEMA + _DELIVERED)
                    db.execute("INSERT INTO archive VALUES (?)", (self._sealed,))
            except Error as error:
                # A second process may have published this archive first.
                if error.status != 409 or not self._path.is_file():
                    raise
        with self._connect(write=True, upgrade=True) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise Error(409, "审阅档案校验失败，请使用备份恢复。")

    @contextmanager
    def _connect(self, write=False, upgrade=False):
        if self._path.is_symlink() or not self._path.is_file():
            raise Error(409, "请检查审阅档案的位置，必要时从备份恢复。")
        uri = self._path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        try:
            with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                try:
                    if db.execute("SELECT manifest FROM archive LIMIT 2").fetchall() != [(self._sealed,)]:
                        raise Error(409, "审阅清单与档案不一致，请核对后再打开。")
                except sqlite3.DatabaseError as exc:
                    if "locked" in str(exc):
                        raise
                    raise Error(409, "无法识别该审阅档案，请检查保存位置或备份。") from exc
                _schema(db, upgrade)
                yield db
                db.commit()
        except (sqlite3.Error, ValueError) as exc:
            raise Error(503, "审阅档案暂时不可用，请重试或检查备份。") from exc

    @staticmethod
    def _reviews(db, role=None, case_id=None):
        if role is not None and role not in _ROLES:
            raise Error(403, "无权访问审阅记录。")
        where, params = [], []
        if role in ("a", "b"):
            where.append("role = ?")
            params.append(role)
        if case_id is not None:
            where.append("case_id = ?")
            params.append(case_id)
        # SQLite's single MAX selects columns from the unique latest revision.
        query = "SELECT case_id,role,max(version),submitted,answer,saved_at FROM revisions"
        if where:
            query += " WHERE " + " AND ".join(where)
        rows = db.execute(query + " GROUP BY case_id,role", params)
        result = {}
        for key, actor, version, submitted, answer, when in rows:
            result.setdefault(key, {})[actor] = {
                "state": "done" if submitted else "draft", "version": version,
                "answer": json.loads(answer), "saved_at": when,
            }
        return result

    def queue(self, role):
        if role not in _ROLES:
            raise Error(403, "无权访问审阅记录。")
        with self._connect() as db:
            reviews = self._reviews(db, role)
            items = []
            for key in self._cases:
                records = reviews.get(key, {})
                if role == "judge" and _decision(records)[0] not in ("conflict", "adjudicated"):
                    continue
                items.append({"id": key, "state": records.get(role, {}).get("state", "new")})
            queue = {"total": len(items), "done": sum(i["state"] == "done" for i in items), "items": items}
            drafts = {item["id"] for item in items if item["state"] == "draft"}
            if drafts:
                # Revisions are append-only. Insert order also resolves saves
                # within one millisecond. Keep the anonymous case order fixed.
                rows = db.execute("SELECT case_id FROM revisions WHERE role=? AND submitted=0 "
                                  "ORDER BY rowid DESC", (role,))
                queue["resume"] = next(key for key, in rows if key in drafts)
            return queue

    def _get(self, db, role, case_id):
        if role not in _ROLES:
            raise Error(403, "无权访问审阅记录。")
        if not _hex(case_id) or case_id not in self._cases:
            raise Error(404, "未找到当前样本。")
        records = self._reviews(db, role, case_id).get(case_id, {})
        own = records.get(role, {})
        result = {
            "id": case_id, "times": self._cases[case_id]["times"].copy(),
            "state": own.get("state", "new"), "version": own.get("version", 0),
            "answer": own.get("answer"),
        }
        if role == "judge":
            if _decision(records)[0] not in ("conflict", "adjudicated"):
                raise Error(404, "未找到需要裁定的样本。")
            result["opinions"] = [records[r]["answer"] for r in ("a", "b")]
        return result

    def get(self, role, case_id):
        with self._connect() as db:
            return self._get(db, role, case_id)

    def delivered(self, role, case_id, index):
        """Record server-side decoding separately from the viewer's acknowledgement."""
        with self._connect(write=True) as db:
            current = self._get(db, role, case_id)
            if type(index) is not int or not 0 <= index < len(current["times"]):
                raise Error(422, "请选择当前样本中的画面。")
            db.execute(
                "INSERT INTO delivered(role,case_id,frame) VALUES (?,?,?) ON CONFLICT DO NOTHING",
                (role, case_id, index),
            )

    def save(self, role, case_id, payload):
        with self._connect(write=True) as db:
            current = self._get(db, role, case_id)
            _fields(payload, "version request_id submit answer")
            if not _hex(payload["request_id"]):
                raise Error(422, "保存请求无效，请重新打开当前样本。")
            request = payload["request_id"].lower()
            previous = db.execute(
                "SELECT role,case_id,version,submitted,answer FROM revisions WHERE request_id=?",
                (request,),
            ).fetchone()
            # A lost response from the old client may be retried, but cannot create a new incomplete review.
            legacy = previous is not None and "followup" not in json.loads(previous[-1])
            answer = _validate(payload, current["times"], legacy=legacy)
            values = (role, case_id, payload["version"] + 1, int(payload["submit"]), answer)
            if previous:
                if previous != values:
                    raise Error(409, "保存请求已用于其他内容，请刷新后重试。")
                if current["version"] != previous[2]:
                    raise Error(409, "其他页面已保存新内容，请刷新后核对。")
                return current
            if current["state"] == "done":
                raise Error(409, "该样本已提交，无法修改。")
            if current["version"] != payload["version"]:
                raise Error(409, "其他页面已保存新内容，请刷新后核对。")
            seen = set(payload["answer"]["seen"])
            if current["answer"] and not seen.issuperset(current["answer"]["seen"]):
                raise Error(409, "已查看的画面记录不能回退，请刷新后核对。")
            delivered = db.execute(
                "SELECT frame FROM delivered WHERE role=? AND case_id=?", (role, case_id)
            )
            if not seen.issubset(row[0] for row in delivered):
                raise Error(422, "有画面尚未成功加载，请重新查看后保存。")
            db.execute(
                "INSERT INTO revisions(role,case_id,version,submitted,answer,request_id) VALUES (?,?,?,?,?,?)",
                (*values, request),
            )
            return self._get(db, role, case_id)

    def export(self):
        """Privileged archive. Only a visible-smoke verdict, never evidence of ignition."""
        with self._connect() as db:
            all_reviews = self._reviews(db)
        result = {"seal": json.loads(self._sealed)["seal"], **_FLAGS, "cases": []}
        for case in self._cases.values():
            reviews = all_reviews.get(case["id"], {})
            decision, answer = _decision(reviews)
            result["cases"].append({
                **case, "times": case["times"].copy(), **_FLAGS,
                "decision": decision, "answer": answer, "reviews": reviews,
            })
        return result

    def backup(self, path):
        with self._connect() as source, _new_file(Path(path)) as dest:
            source.backup(dest)
