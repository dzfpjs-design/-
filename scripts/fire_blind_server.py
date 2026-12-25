"""Offline review on loopback. No model, live API, source URLs or field write path."""

import argparse
from collections import OrderedDict
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time

from scripts.fire_archive_clips import read
from scripts.fire_blind_archive import load_pack
from scripts.fire_blind_store import Error, Store

ROLES = ("a", "b", "judge")
PAGE = Path(__file__).with_name("fire_blind_review.html")
CASE = re.compile(r"/api/cases/([a-f0-9]{32})(?:/frames/(0|[1-9][0-9]{0,4}))?")
TTL = 8 * 3600


class Frames:
    """One sequential decoder per reader, with a small cache for nearby comparisons."""

    def __init__(self):
        self.lock = threading.Lock()
        self.active = None
        self.media = None
        self.cache = OrderedDict()

    def close(self):
        if self.media is not None:
            self.media.close()
        self.active = self.media = self.reader = None
        self.cache.clear()

    def get(self, clip, index):
        if not 0 <= index < len(clip.epochs):
            raise Error(404, "画面不存在")
        with self.lock:
            try:
                if hasattr(clip, "verified_frame"):
                    return clip.verified_frame(index)
                import av

                st = clip.path.stat()
                identity = (
                    clip.digest,
                    st.st_dev,
                    st.st_ino,
                    st.st_size,
                    st.st_mtime_ns,
                    st.st_ctime_ns,
                )
                if self.active != identity:
                    self.close()
                    raw = read(clip.path, clip.digest)
                    self.media = av.open(
                        io.BytesIO(raw),
                        mode="r",
                        format="mov",
                        options={"enable_drefs": "0", "use_absolute_path": "0"},
                    )
                    (stream,) = self.media.streams.video
                    if stream.frames != len(clip.epochs):
                        raise ValueError("frame count")
                    self.active = identity
                    self.position = -1
                    self.reader = self.media.decode(video=0)
                if index in self.cache:
                    return self.cache[index]
                if index <= self.position:
                    self.media.seek(0)
                    self.reader = self.media.decode(video=0)
                    self.position = -1
                while self.position < index:
                    picture = next(self.reader)
                    if picture.is_corrupt:
                        raise ValueError("corrupt")
                    self.position += 1
                out = io.BytesIO()
                picture.to_image().save(out, "JPEG", quality=96, subsampling=0)
                self.cache[index] = out.getvalue()
                if len(self.cache) > 12:
                    self.cache.popitem(last=False)
                return self.cache[index]
            except Exception:
                self.close()
                raise Error(503, "录像读取失败，请检查原文件后重试") from None


class ReviewServer(ThreadingHTTPServer):
    def __init__(self, archive, store, keys, port=0):
        if (
            set(keys) != set(ROLES)
            or len(set(keys.values())) != len(ROLES)
            or any(not re.fullmatch("[a-f0-9]{64}", v) for v in keys.values())
        ):
            raise ValueError("Invalid reviewer keys")
        self.keys = keys.copy()
        self.store = store
        self.archive = archive
        self.page = PAGE.read_bytes()
        self.sessions = {}
        self.lock = threading.Lock()
        self.frames = {r: Frames() for r in ROLES}
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.cookie = f"review_{self.server_port}"

    def server_close(self):
        super().server_close()
        for frames in self.frames.values():
            with frames.lock:
                frames.close()

    def login(self, key, old):
        role = None
        if isinstance(key, str) and key.isascii():
            for person, value in self.keys.items():
                if hmac.compare_digest(key, value):
                    role = person
        if not role:
            raise Error(401, "口令有误，请重新输入")
        session = secrets.token_hex(32)
        with self.lock:
            self.sessions = {
                s: e
                for s, e in self.sessions.items()
                if e[1] > time.monotonic() and s != old
            }
            self.sessions[session] = (role, time.monotonic() + TTL)
        return session

    def role(self, session):
        with self.lock:
            role, expires = self.sessions.get(session, (None, 0))
            if expires <= time.monotonic():
                self.sessions.pop(session, None)
                raise Error(401, "请重新登录")
            return role


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def reply(self, data, kind="application/json", status=200, cookie=None):
        if isinstance(data, dict):
            data = json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; "
            "img-src 'self' blob:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'",
        )
        if cookie is not None:
            age = TTL if cookie else 0
            self.send_header(
                "Set-Cookie",
                f"{self.server.cookie}={cookie}; Path=/api/; Max-Age={age}; HttpOnly; SameSite=Strict",
            )
        self.end_headers()
        self.wfile.write(data)

    def parse_body(self, *, saving=False):
        if (
            self.headers.get_content_type() != "application/json"
            or "Transfer-Encoding" in self.headers
            or len(self.headers.get_all("Content-Length", [])) != 1
        ):
            raise Error(400, "请求格式有误")
        length = self.headers["Content-Length"]
        maximum = 8 * 1024**2 if saving else 16384
        if not re.fullmatch("[0-9]{1,7}", length) or not 2 <= int(length) <= maximum:
            raise Error(413, "本次保存内容过长，请检查备注和标记后重试")
        try:
            data = json.loads(self.rfile.read(int(length)).decode())
            if not isinstance(data, dict):
                raise ValueError()
            # Only a dense first minute with multiple marks may need more than the old limit.
            answer = data.get("answer")
            if int(length) > 16384 and not (isinstance(answer, dict)
                                            and isinstance(answer.get("followup"), list)
                                            and answer["followup"]
                                            and int(length) <= max(65536, 16384 + min(6000, len(answer["followup"])) * 1300)
                                            and len(str(answer.get("note", ""))) <= 500):
                raise Error(413, "本次保存内容过长，请检查备注和标记后重试")
            json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
            return data
        except (ValueError, RecursionError):
            raise Error(400, "请检查填写的内容") from None

    def dispatch(self):
        app = self.server
        post = self.command == "POST"
        source = self.headers.get("Origin")
        if (
            self.headers.get_all("Host") != [app.host]
            or self.headers.get("Sec-Fetch-Site") == "cross-site"
            or ((post or source is not None) and source != "http://" + app.host)
            or (post and self.headers.get("X-Review") != "1")
        ):
            raise Error(403, "请从本机复核页面打开")
        if self.path == "/" and not post:
            return self.reply(app.page, "text/html; charset=utf-8")
        cookies = SimpleCookie(self.headers.get("Cookie", ""))
        session = cookies[app.cookie].value if app.cookie in cookies else ""
        if self.path == "/api/login" and post:
            body = self.parse_body()
            return self.reply(dict(ok=True), cookie=app.login(body.get("key"), session))
        role = app.role(session)
        expected = self.headers.get("X-Review-Role")
        if (expected is not None or post) and expected != role:
            raise Error(401, "登录身份已切换，请重新登录")
        if self.path == "/api/logout" and post:
            self.parse_body()
            with app.lock:
                app.sessions.pop(session, None)
            return self.reply(dict(ok=True), cookie="")
        if self.path == "/api/queue" and not post:
            return self.reply({**app.store.queue(role), "role": role})
        match = CASE.fullmatch(self.path)
        if not match:
            raise Error(404, "未找到对应录像")
        cid, index = match.groups()
        if post:
            if index is not None:
                raise Error(405, "画面只可查看")
            return self.reply(app.store.save(role, cid, self.parse_body(saving=True)))
        case = app.store.get(role, cid)
        if index is None:
            return self.reply(case)
        picture = app.frames[role].get(app.archive.clips[cid], int(index))
        if app.role(session) != role:
            raise Error(401, "请重新登录")
        app.store.delivered(role, cid, int(index))
        return self.reply(picture, "image/jpeg")

    def handle_request(self):
        try:
            self.dispatch()
        except Error as exc:
            self.reply(dict(detail=str(exc)), status=exc.status)
        except OSError:
            self.reply(dict(detail="读取或保存失败，请重试"), status=503)
        except Exception:
            self.reply(dict(detail="操作未完成，请重试"), status=500)

    do_GET = do_POST = handle_request


def publish(path, data):
    """Never truncate a previous state or export."""
    with tempfile.NamedTemporaryFile(dir=path.parent) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
        os.link(out.name, path)


def private_folder(state):
    if (
        state.is_symlink()
        or not state.is_dir()
        or state.stat().st_mode & 0o077
        or state.stat().st_uid != os.getuid()
    ):
        raise ValueError("请检查复核目录及访问权限")


def provision(state, key, archive, source=None):
    state.mkdir(mode=0o700)
    private_folder(state)
    publish(state / "mapping", key)
    for role in ROLES:
        publish(state / (role + ".key"), secrets.token_hex(32).encode() + b"\n")
    if source is not None:
        source.backup(state / "review.sqlite")
    return Store(state / "review.sqlite", archive.manifest)


def reopen(state, archive):
    database = state / "review.sqlite"
    private_folder(state)
    if not database.is_file() or database.is_symlink():
        raise ValueError("未找到复核记录，请先恢复备份")
    return Store(database, archive.manifest)


def credentials(state):
    private_folder(state)
    keys = {}
    for role in ROLES:
        path = state / (role + ".key")
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            raise ValueError("请检查复核口令文件及权限")
        keys[role] = path.read_text().strip()
    return keys


def main():
    parser = argparse.ArgumentParser(description="林区录像独立复核")
    parser.add_argument(
        "action", choices=("check", "init", "serve", "backup", "export")
    )
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--collection", choices=("hpwren", "projectx", "projectx-followup",
                                                "projectx-supplement"), default="hpwren")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--provenance", type=Path,
                        help="仅供保管人导出第二批及补录录像的来源、地形与过火范围核对记录")
    parser.add_argument("--port", type=int, default=0)
    opt = parser.parse_args()
    if opt.provenance and (opt.action != "export"
                           or opt.collection not in ("projectx-followup", "projectx-supplement")):
        parser.error("来源核对仅适用于第二批及补录录像的离线导出")
    os.umask(0o077)
    state = opt.state
    if opt.action not in ("init", "check"):
        if not state:
            parser.error("请指定复核目录 --state")
        private_folder(state)
        key = (state / "mapping").read_bytes()
    else:
        key = secrets.token_bytes(32)
    loader = load_pack
    if opt.collection != "hpwren":
        from scripts.fire_projectx_review import load_views, load_followup, load_supplement
        loader = {"projectx": load_views, "projectx-followup": load_followup,
                  "projectx-supplement": load_supplement}[opt.collection]
    verify = opt.action != "serve" and not (opt.collection != "hpwren" and opt.action == "export")
    archive = loader(opt.root, key, verify_bytes=verify)
    if opt.action == "check":
        print(f"已校验 {len(archive.clips)} 段录像，未解码画面。")
        return
    if opt.action == "init":
        if not state:
            parser.error("请指定新的私有目录 --state")
        provision(state, key, archive)
        print("已建立独立复核档案。")
        return
    store = reopen(state, archive)
    if opt.action in ("backup", "export") and not opt.output:
        parser.error("请指定新的保存位置 --output")
    if opt.action == "backup":
        restored = provision(opt.output, key, archive, store)
        print(
            f"已备份 {len(restored.export()['cases'])} 条，恢复时使用备份目录中的新口令。"
        )
    elif opt.action == "export":
        data = archive.snapshot(store)
        if opt.provenance:
            from scripts.fire_projectx_exposure import append_evidence
            data = append_evidence(data, opt.provenance)
        publish(
            opt.output, json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        )
        completed = sum(c["answer"] is not None for c in data["cases"])
        print(f"已导出 {len(data['cases'])} 条，已定稿 {completed} 条。")
        if opt.provenance:
            held = sum(c["provenance"]["eligibility"] == "hold" for c in data["cases"])
            print(f"{held} 条与已有资料交叉，其余 {len(data['cases'])-held} 条独立性待核。")
    else:
        from importlib.util import find_spec

        # Project X serves previously verified JPEG bytes without a decoder.
        if opt.collection == "hpwren" and (find_spec("av") is None or find_spec("PIL") is None):
            raise RuntimeError("请检查解码环境")
        with ReviewServer(archive, store, credentials(state), opt.port) as server:
            print("http://" + server.host + "/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
