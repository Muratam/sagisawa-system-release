"""Web サーバーの安全の層の試験（本人確認、送り元、許可する操作、配信するファイル）。

一時の保存先と偽のランタイムだけを使う。本物のランタイム 2 つをつないだ確認は、sagisysctl/setup/check.py の「別のホスト」の項目にある。
"""
import contextlib
import gzip
import http.client
import io
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import unittest
from base64 import b64encode
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Thread
from typing import Any
from unittest.mock import patch

from runtime import platform
from runtime.config import Environment, load, web_port
from runtime.pc import operations as pc
from runtime.web import gateway, loopback, server

MARK = "見えてはいけない中身"
OWNER_EMAIL = "boss+x@example.com"
INSTANCE = {"X-Sagisawa-Instance": "0123456789abcdef" * 2}
OWNER = {"Host": "sagisawa.example", "X-Sagisawa-Email": OWNER_EMAIL, "X-Sagisawa-Expected-Email": "Boss%2Bx%40example.com"}
WRITE = {**OWNER, **INSTANCE, "Origin": "https://sagisawa.example", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}
FID = "ab" * 16
CHAT = {"provider": "claude", "role": "chat"}
CHOICE = {"model": "claude-opus-5[1m]", "effort": "high"}
DATA, PART = f"attachments/{FID}/data", {"offset": 0, "data": "eA=="}


class _Case(unittest.TestCase):
    """本物の受け口と、届いた要求を控える偽のランタイム。"""
    base = "/system/"

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory(dir=None if sys.platform == "win32" else "/tmp"))).resolve()
        self.place = Environment(self.top)
        self.place.runtime.mkdir(parents=True)
        self.dist = self.top / "dist"
        self.enterContext(patch.object(gateway, "HERE", self.place))
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.seen, self.answers = list[tuple[str, str, set[str]]](), dict[str, tuple[int, object]]()
        self.api = self.base + "api/v1/"
        self.launch()
        self.runtime()

    def launch(self) -> None:
        raise unittest.SkipTest("入口ごとの試験の土台")

    def run_server(self, listener: socket.socket, check: server.Check) -> None:
        self.server = server.Server(listener, self.base, self.dist, check)
        Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def runtime(self) -> None:
        seen, answers = self.seen, self.answers

        class Fake(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen.append((self.command, self.path, {name.lower() for name in self.headers}))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                code, body = answers.get(self.path, (200, {}))
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_POST = do_PUT = do_GET

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.fake = platform.LocalServer(str(self.place.api), Fake)
        Thread(target=self.fake.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.halt)

    def halt(self) -> None:
        self.fake.shutdown()
        self.fake.server_close()

    def connect(self) -> socket.socket:
        raise NotImplementedError

    def send(self, method: str, path: str, body: object = None, headers: Mapping[str, str] | list[tuple[str, str]] | None = None,
             ) -> tuple[int, http.client.HTTPMessage, bytes]:
        """headers は辞書か、同じ名前を重ねられる組の並び。"""
        given = headers if headers is not None else self.headers(method)
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        connection = http.client.HTTPConnection("x")
        connection.sock = self.connect()
        with contextlib.closing(connection):
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in given.items() if isinstance(given, Mapping) else given:
                connection.putheader(name, value)
            if data is not None or method != "GET":
                connection.putheader("Content-Length", str(len(data or b"")))
            connection.endheaders(data)
            response = connection.getresponse()
            found = response.read()
            if response.status != 304:
                self.assertEqual(int(response.headers["Content-Length"]), len(found))
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            return response.status, response.headers, found

    def headers(self, method: str) -> dict[str, str]:
        raise NotImplementedError

    def ask(self, *args: Any) -> tuple[int, Any]:
        status, headers, data = self.send(*args)
        self.assertEqual((headers["Cache-Control"], headers.get_content_type()), ("no-store", "application/json"))
        return status, json.loads(data)

    def status(self, *args: Any) -> int:
        return self.ask(*args)[0]

    def build(self, place: Path, mark: str = "a") -> None:
        (place / "assets").mkdir(parents=True)
        for name in ("index.html", "elements.js", "partner.js", f"assets/core-{mark}.js"):
            (place / name).write_text(f"{name} {mark}")


class _Nginx(_Case):
    """接続元の判定だけは、試験を動かす OS ユーザーに替える。"""

    def launch(self) -> None:
        if sys.platform != "linux":
            raise unittest.SkipTest("Linux の入口")
        import pwd

        from runtime.web import nginx

        self.enterContext(patch.object(nginx, "USER", pwd.getpwuid(os.getuid()).pw_name))
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(self.top / "web.sock"))
        listener.listen()
        self.run_server(listener, nginx.check)

    def connect(self) -> socket.socket:
        return platform.connect(self.top / "web.sock", 10)

    def headers(self, method: str) -> dict[str, str]:
        return OWNER if method == "GET" else WRITE


class OwnerTest(_Nginx):
    """nginx の入口は、ユーザーだけが使える。"""
    CALLS = (("GET", "", None), ("GET", "elements.js", None), ("GET", "assets/core-a.js", None), ("GET", "api/peers", None), ("GET", "api/v1/status", None),
             ("POST", "api/v1/conversations", CHAT), ("PUT", "api/v1/conversations/C1/archive", {"archived": True}),
             ("POST", "api/peers/desktop-pc/v1/conversations", CHAT))

    def setUp(self) -> None:
        super().setUp()
        self.build(self.dist)

    def refused(self, change: Mapping[str, str | list[str] | None]) -> None:
        """change を当てたヘッダでは、画面のファイルも含めて、どれも断る。"""
        for method, path, body in self.CALLS:
            given = {**self.headers(method), **change}
            headers = [(k, v) for k, vs in given.items() if vs is not None for v in (vs if isinstance(vs, list) else [vs])]
            self.assertEqual(self.status(method, self.base + path, body, headers), 403, (method, path, change))

    def test_email(self) -> None:
        for method, path, body in self.CALLS:
            self.assertEqual(self.send(method, self.base + path, body)[0], 200, path)
        self.seen.clear()
        want = OWNER["X-Sagisawa-Expected-Email"]
        for change in ({"X-Sagisawa-Email": None}, {"X-Sagisawa-Email": ""}, {"X-Sagisawa-Email": "friend@example.com"},
                       {"X-Sagisawa-Email": [OWNER_EMAIL, OWNER_EMAIL]}, {"X-Sagisawa-Email": [OWNER_EMAIL, "friend@example.com"]},
                       {"X-Sagisawa-Email": OWNER_EMAIL + ",friend@example.com"},
                       {"X-Sagisawa-Expected-Email": None}, {"X-Sagisawa-Expected-Email": ""}, {"X-Sagisawa-Expected-Email": ["", want]},
                       {"X-Sagisawa-Email": "", "X-Sagisawa-Expected-Email": ""}, {"X-Sagisawa-Email": " ", "X-Sagisawa-Expected-Email": "%20"}):
            self.refused(change)
        for cookie in ("sagisawa_view=friend", "sagisawa_view=public", 'a=b; sagisawa_view = "friend" ; c=d',
                       "sagisawa_view=other; sagisawa_view=public; sagisawa_view=other", ["a=b", "sagisawa_view=friend"]):
            self.refused({"Cookie": cookie})
        self.assertEqual(self.seen, [], "断った要求がランタイムに届いた")

    def test_peer(self) -> None:
        """接続元はカーネルの情報で決まり、ヘッダでは変えられない。"""
        with patch("runtime.web.nginx.USER", "nobody"):
            self.refused({})
            self.assertEqual(self.ask("GET", self.base + "api/health", None, {}), (200, {"ok": True}))

    def test_write(self) -> None:
        """書き込みは、同じオリジンからの、上限までの JSON だけ。"""
        writes = [call for call in self.CALLS if call[0] != "GET"]
        for change, want in (({"Origin": "https://other.example"}, 403), ({"Origin": "null", "Sec-Fetch-Site": None}, 403),
                             ({"Sec-Fetch-Site": "same-site"}, 403), ({"Sec-Fetch-Site": "none", "Origin": None}, 403),
                             ({"Origin": None, "Sec-Fetch-Site": None}, 403), ({"Host": "", "Origin": "https://"}, 403),
                             ({"Content-Type": "text/plain"}, 415), ({"Content-Type": None}, 415)):
            for method, path, body in writes:
                headers = {k: v for k, v in {**WRITE, **change}.items() if v is not None}
                self.assertEqual(self.status(method, self.base + path, body, headers), want, (path, change))
        for method, path, body in writes:
            for bad in (None, b"", b"{", b"[]", b"1", b"[" * 100_000):
                self.assertEqual(self.status(method, self.base + path, bad), 400, (path, bad and bad[:5]))
            for size in (server.MAX_BODY + 1, 1 << 20):
                self.assertEqual(self.status(method, self.base + path, b" " * size), 413)
            self.assertEqual(self.status(method, self.base + path, json.dumps(body).encode().ljust(server.MAX_BODY)), 200)

    def test_unknown(self) -> None:
        for path in ("/", "/system", "/system/api", "/system/api/", "/system/api/health/", "/system/api/Peers", "/system/api/v1", "/system/api/v1/",
                     "/%73ystem/api/peers", "/system/x/../api/peers", "/system/../system/api/peers", "http://x/system/api/peers", "/portal/host/peers"):
            self.assertEqual((self.status("GET", path, None, {}), self.status("GET", path)), (403, 404), path)
        for method, path in ("POST", "health"), ("POST", "peers"), ("PUT", "peers"), ("POST", "files/list"), ("POST", "system/files/roots"), ("POST", "peers/desktop-pc/files/roots"):
            self.assertEqual(self.status(method, self.base + "api/" + path, {}), 404, path)
        self.assertEqual(self.status("POST", self.base + "elements.js", {}), 404)
        for method in ("DELETE", "PATCH", "OPTIONS"):
            self.assertEqual(self.status(method, self.base + "api/peers", None, OWNER), 501, method)
        self.assertEqual(self.status("GET", self.base + "api/peers?x=1"), 400)

    def test_log(self) -> None:
        """記録に残るのは、決まった経路と状態コードだけ。"""
        for method, path, body in (
                ("GET", "v1/conversations/C1/messages", None), ("GET", "v1/conversations/C1/messages?himitsu", None),
                ("POST", "v1/conversations/C1/messages", {"text": MARK}), ("GET", "v1/himitsu?path=himitsu", None),
                ("GET", "peers/himitsu/v1/status?himitsu", None)):
            self.ask(method, self.base + "api/" + path, body)
        self.ask("GET", self.base + "himitsu.js")
        with patch.object(gateway, "peers", side_effect=RuntimeError(MARK)), self.assertRaises((OSError, http.client.HTTPException)):
            self.ask("GET", self.base + "api/peers")
        with self.connect() as raw:
            raw.sendall(b"himitsu " + OWNER_EMAIL.encode() + b" x y z\r\n\r\n")
            raw.recv(4096)
        self.server.shutdown()
        self.server.server_close()
        self.assertEqual(sorted(self.log.getvalue().splitlines()), sorted([
            f"GET {self.api}conversations/C1/messages 400", f"POST {self.api}conversations/C1/messages 200", "- 404",
            f"GET {self.base}api/peers/-/v1/status 400", "- 404", "異常 RuntimeError", "- 400"]))


class _Loopback(_Case):
    base = "/"

    def launch(self) -> None:
        listeners = loopback.listen(0)[:1]  # 空いているポート。[::1] には別の番号が付くので、使わない。
        self.port = listeners[0].getsockname()[1]
        self.run_server(listeners[0], loopback.check)

    def connect(self) -> socket.socket:
        return socket.create_connection(("127.0.0.1", self.port), 10)

    def headers(self, method: str) -> dict[str, str]:
        name = f"localhost:{self.port}"
        return {"Host": name} if method == "GET" else {"Host": name, "Origin": f"http://{name}", **INSTANCE, "Content-Type": "application/json"}


class LocalTest(_Loopback):
    """localhost の入口は、認証しない代わりに、ほかのサイトのページから読み書きさせない。"""

    def test_site(self) -> None:
        port, say = self.port, "api/peers/desktop-pc/v1/conversations/C1/messages"
        for name in (f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"):
            for path, body in ("api/v1/status", None), (say, {"text": "x"}):
                method = "GET" if body is None else "POST"
                self.assertEqual(self.status(method, self.base + path, body, {**self.headers(method), "Host": name, "Origin": f"http://{name}"}), 200, name)
        self.seen.clear()
        me = f"localhost:{port}"
        for change in ({"Host": None}, {"Host": ""}, {"Host": "localhost"}, {"Host": f"localhost:{port + 1}"}, {"Host": [me, me]}, {"Host": f"{me}.evil.example"},
                       {"Host": f"evil.example:{port}", "Origin": f"http://evil.example:{port}"},  # DNS リバインディング
                       {"Host": f"evil.example:{port}", "Origin": None}, {"Host": f"0.0.0.0:{port}"},
                       {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": ""}, {"Origin": [f"http://{me}", "https://evil.example"]},
                       {"Origin": f"http://localhost:{port + 1}"}, {"Origin": "http://localhost"}, {"Origin": f"https://{me}"}, {"Origin": f"http://127.0.0.1:{port}"}):
            for method, path, body in ("GET", "", None), ("GET", "api/v1/status", None), ("POST", say, {"text": "x"}):
                given: dict[str, Any] = {**self.headers(method), **change}
                headers = [(k, v) for k, vs in given.items() if vs is not None for v in (vs if isinstance(vs, list) else [vs])]
                self.assertEqual(self.status(method, self.base + path, body, headers), 403, (method, path, change))
        without = {k: v for k, v in self.headers("POST").items() if k != "Origin"}
        for site in ({}, {"Sec-Fetch-Site": "same-origin"}):
            self.assertEqual(self.status("POST", self.base + say, {"text": "x"}, {**without, **site}), 403)
        self.assertEqual(self.seen, [], "断った要求がランタイムに届いた")

    def test_listen(self) -> None:
        """ループバックの外からはつながらず、ポートがふさがっていれば始めない。"""
        for each in loopback.listen(0):
            with each:
                self.assertIn(each.getsockname()[0], ("127.0.0.1", "::1"))
        with self.assertRaisesRegex(OSError, f"ポート {self.port} は"):
            loopback.listen(self.port)

    def test_port(self) -> None:
        """[web] の誤りは Web サーバーだけを止め、ほかの項目の誤りは Web サーバーを止めない。"""
        self.place.config.mkdir()
        for text, port in ("", 3110), ("[web]\n", 3110), ("[web]\nport = 4000\n", 4000), ("unknown = 1\n[web]\nport = 4000\n", 4000):
            self.place.settings.write_text(text)
            self.assertEqual(web_port(self.place), port)
        for text in ("web = 1\n", "[web]\nport = '3110'\n", "[web]\nport = true\n", "[web]\nport = 80\n", "[web]\nport = 65536\n", "[web]\nhost = 'x'\n"):
            self.place.settings.write_text(text)
            load(self.place)
            with self.assertRaisesRegex(OSError, "web"):
                web_port(self.place)


class FileTest(_Loopback):
    """配信するのは、成果物のフォルダの決めた場所だけ。"""

    def get(self, path: str, **headers: str) -> tuple[int, http.client.HTTPMessage, bytes]:
        return self.send("GET", self.base + path, None, {**self.headers("GET"), **{k.replace("_", "-"): v for k, v in headers.items()}})

    def test_switch(self) -> None:
        """dist はリンクでもよく、付け替えも、中のファイルの置き換えも、次の要求から効く。成果物がなくても API は動く。"""
        self.assertEqual([self.get(path)[0] for path in ("", "elements.js", "assets/core-a.js", "api/v1/status")], [503, 503, 404, 200])
        for mark in "ab":
            self.build(self.top / mark, mark)
        platform.link_folder(self.dist, self.top / "a")
        for path, name in ("", "index.html"), ("?on=desktop-pc&open=C1", "index.html"), ("elements.js", "elements.js"), ("partner.js", "partner.js"):
            status, headers, data = self.get(path)
            self.assertEqual((status, data.decode(), headers["Cache-Control"]), (200, f"{name} a", "no-cache"))
            self.assertEqual(self.get(path, If_None_Match=headers["ETag"])[::2], (304, b""))
        self.assertIn("script-src 'self';", headers["Content-Security-Policy"])
        self.assertIn("immutable", self.get("assets/core-a.js")[1]["Cache-Control"])
        old = self.get("elements.js")[1]["ETag"]
        os.rmdir(self.dist) if sys.platform == "win32" else self.dist.unlink()
        platform.link_folder(self.dist, self.top / "b")
        self.assertEqual(self.get("elements.js", If_None_Match=old)[::2], (200, b"elements.js b"))
        self.assertEqual([self.get(f"assets/core-{mark}.js")[0] for mark in "ab"], [404, 200])
        (self.top / "new").write_text("new")
        os.replace(self.top / "new", self.top / "b/elements.js")
        self.assertEqual(self.get("elements.js")[2], b"new")

    def test_replaced_while_reading(self) -> None:
        """開いた後に置き換わっても、開いたものを最後まで返す。長さが中身と合うことは、send が確かめる。"""
        self.build(self.dist)
        whole = b"a" * 3_000_000
        (self.dist / "elements.js").write_bytes(whole)
        opened = platform.open_beneath

        def swap(root: Path, *names: str) -> int:
            file = opened(root, *names)
            (self.top / "new").write_bytes(b"b")
            os.replace(self.top / "new", self.dist / "elements.js")
            return file

        with patch.object(platform, "open_beneath", swap):
            self.assertEqual(self.get("elements.js")[2], whole)
        self.assertEqual(self.get("elements.js")[2], b"b")

    def test_outside(self) -> None:
        self.build(self.dist)
        (self.top / "secret.js").write_text(MARK)
        (self.dist / "other.js").write_text(MARK)
        (self.dist / "assets/.env.js").write_text(MARK)
        (self.dist / "assets/key.pem").write_text(MARK)
        (self.dist / "assets/sub.js").mkdir()
        (self.dist / "assets/sub.js/x.js").write_text(MARK)
        if sys.platform != "win32":  # 普通のユーザーは、ファイルのリンクを作れない。
            (self.dist / "assets/link.js").symlink_to(self.top / "secret.js")
            self.assertEqual(self.get("assets/link.js")[0], 404)
        for path in ("other.js", "../secret.js", "assets/../../secret.js", "assets/../other.js", "assets/%2e%2e/other.js", "assets/..%5cother.js", "assets/..\\other.js",
                     "assets/", "assets", "assets//core-a.js", "assets/.env.js", "assets/key.pem", "assets/sub.js", "assets/sub.js/x.js", "assets/core-a.js::$DATA",
                     "assets/core-a.js.", "abc", "/etc/passwd", "assets//etc/passwd", "secret.js"):
            status, _, data = self.get(path)
            self.assertEqual((status, MARK.encode() in data), (404, False), path)
        shutil.rmtree(self.dist / "assets")
        (self.top / "outside").mkdir()
        (self.top / "outside/core-a.js").write_text(MARK)
        platform.link_folder(self.dist / "assets", self.top / "outside")
        self.assertEqual(self.get("assets/core-a.js")[0], 404, "途中のリンクをたどった")


class AllowedTest(_Loopback):
    """ランタイムに届く操作と入力。"""

    def test_allowed(self) -> None:
        """通す操作の全部。経路を足したら、ここにも足す。"""
        c, an = "conversations/C1/", "conversations/AN1/"
        gets = (*(an + p for p in ("messages", "messages/1/progress", "settings", "prompt")), "status", "conversations", "tasks", "capabilities", "models",
                "limits", "host-metrics", "events", "events?after=0", "overview", "overview?after=0", "conversations?ids=C1", "conversations?ids=C1,AN1",
                c + "messages", c + "settings", c + "prompt", c + "progress", c + "messages/1/progress", c + "messages/1/added",
                "jobs/1", "jobs/1/output", "jobs/1/output?offset=65536", c + "messages/1/steps/2/data?offset=0", c + f"blobs/{'a' * 64}?offset=0",
                c + "messages/1/steps?after=1000", "attachments/" + FID, DATA, DATA + "?offset=524288", c + "attachments", "conversations/P1/messages", "partners/sagisawa/icon", "user/icon", "streaming")
        posts = (*(("conversations", {"provider": p, "role": "chat", **x}) for p in ("claude", "codex", "agy")
                   for x in ({}, {"model": "opus"}, {"effort": "low"}, CHOICE, {"model": "", "effort": ""})),
                 *((path, {"provider": "agy", **x}) for path in ("models", "limits") for x in ({}, {"refresh": True})),
                 (c + "messages", {"text": "x"}), (c + "messages", {"text": "", "file_ids": [FID]}), (c + "attachments", {"name": "あ.png", "size": 0}),
                 ("conversations/SV1/resume", {}), ("conversations/A1/resume", CHOICE), (an + "messages", {"text": "x"}), (an + "resume", {}),
                 (an + "steer", {"message_id": 1, "text": "x"}), (c + "steer", {"message_id": 1, "text": "x"}), ("conversations/P1/messages", {"text": "x"}),
                 ("partners/sagisawa/conversation", {}), (f"permission-requests/{FID}/cancel", {}),
                 ("streaming/connect", {"name": "sagisawa"}), ("streaming/connect", {"name": "sagisawa", "offer": "v=0"}), ("streaming/destroy", {"name": "sagisawa"}))
        puts = ((DATA, PART), (c + "settings", CHOICE), (c + "archive", {"archived": False}), (an + "settings", CHOICE), (an + "archive", {"archived": True}),
                ("supervisor/next", {"provider": "codex"}))
        values = {"profile_id": "0123abcd", "level": "read", "answer": "once", "choice": "ask", "feature": "chrome", "tab_ids": ["a-1"], "window_ids": ["a-1"], "from": ["signing"]}
        gets = (*gets, *(f"pc/{route}" + "".join(f"?{name}={values[name]}" for name in rules) for route, (_, rules) in pc.READS.items()))
        writes = {each: [("pc/" + route.replace("{id}", "windows-k1"), {name: rules[name]["enum"][0] if name == "name" else values.get(name, "x") for name in rules}) for route, (method, _, rules) in pc.WRITES.items() if method == each] for each in ("POST", "PUT")}
        want = list[tuple[str, str]]()
        calls: tuple[tuple[str, Any], ...] = ("GET", [(path, None) for path in gets]), ("POST", (*posts, *writes["POST"])), ("PUT", (*puts, *writes["PUT"]))
        for method, group in calls:
            for path, body in group:
                self.assertEqual(self.status(method, self.api + path, body), 200, (method, path, body))
                want.append((method, "/api/v1/" + path))
        self.assertEqual([each[:2] for each in self.seen], want)
        self.assertEqual({p for m, rules in gateway.ROUTES.items() for p, _ in rules
                          if not any(re.fullmatch(p, path[8:].partition("?")[0]) for method, path in want if method == m)}, set())
        # 画面が分割する 128 KiB は、base64 にしても本文の上限に収まる。
        self.assertLess(len(json.dumps({"offset": 2**63 - 1, "data": b64encode(b"x" * (128 << 10)).decode()})), server.MAX_BODY)

    def test_headers(self) -> None:
        """ランタイムに渡すヘッダは、種類と起動の識別だけ。"""
        write = self.headers("POST")
        self.ask("POST", self.api + "conversations/C1/messages", {"text": "x"}, {**write, "Cookie": "a=b", "Authorization": "x"})
        self.assertLessEqual(self.seen[0][2], {"host", "accept-encoding", "content-length", "content-type", "x-sagisawa-instance"})
        self.seen.clear()
        plain = [each for each in write.items() if each[0] not in INSTANCE]
        [(name, value)] = INSTANCE.items()
        for bad in ([], [""], [value.upper()], [value[:-1]], ["g" * 32], [value, value], [value + "," + value]):
            more = [(name, each) for each in bad]
            self.assertEqual(self.status("POST", self.api + "conversations", CHAT, [*plain, *more]), 400, bad)
            self.assertEqual(self.status("PUT", self.api + DATA, PART, [*plain, *more]), 400, bad)
            if bad:
                self.assertEqual(self.status("GET", self.api + "status", None, [*self.headers("GET").items(), *more]), 400, bad)
        self.assertEqual(self.seen, [])

    def test_closed_routes(self) -> None:
        """ランタイムにあっても通さない操作。"""
        closed = {
            "POST": ("restart", "stop", "conversations/C1/stop", "conversations/SV1/stop", "conversations/A1/stop", "conversations/AN1/stop", "conversations/anonymous",
                     "conversations/AN0/resume", "conversations/N1/resume", "jobs/1/stop", "supervisor/brief", "tasks/T1/start", "tasks/T1/resume", "tasks/T1/cancel",
                     "tasks/T1/return", "tasks/T1/steer", "conversations/C1", "conversations/C0/resume", "conversations/C1/progress", "conversations/C1/archive",
                     "conversations/C1/settings", "conversations/C1/interrupt", "supervisor/next", "status", "capabilities", "models/claude", "limits/", "limits/claude",
                     DATA, "attachments/" + FID, "search", "tasks", "tasks/T1/complete", "supervisor/handover", "tasks/T1/report", "tasks/T1/receive", "tasks/T1/cleanup",
                     "files", "self/attachments", "self/messages"),
            "PUT": ("self/title", "self/response/metadata", "tasks/T1", "tasks/T1/progress", "tasks/T1/work", "tasks/T1/stage", "tasks/T1/question", "tasks/T1/pull-requests", "limits", "models",
                    "conversations", "conversations/C1/attachments", "conversations/C1/messages", "conversations/C0/archive", "attachments/" + FID,
                    "attachments/../x/data", "supervisor", "restart"),
            "GET": ("version", "health", "openapi.json", "events/stream", "supervisor", "jobs", "restart", "stop", "title", "messages", "files", "attachments", "files/roots",
                    "files/list?path=a:/", "files/read?path=a:/b", "conversations/C1", "conversations/C0/attachments", "conversations/%2e%2e/jobs", "conversations/C1/steer",
                    "tasks/T1", "tasks/T1/progress", "jobs/0", "jobs/" + "1" * 20, "jobs/1/", "jobs/1%0a", "jobs/../restart", "attachments/" + FID.upper(),
                    "attachments/" + FID[:-1], "limits/", "limits%0a", "limits/../restart", "limits/claude", "models/", "host-metrics/", "machine", "/status", "../v1/status")}
        for method, paths in closed.items():
            for path in paths:
                self.assertEqual(self.status(method, self.api + path, None if method == "GET" else {"text": "x"}), 404, (method, path))
        self.assertEqual(self.seen, [])

    def test_bad_input(self) -> None:
        """通す経路でも、決めた項目と形だけ。"""
        c = "conversations/C1/"
        for path in ("status?details", "tasks?path=/", "models?refresh=true", "limits?refresh=true", "host-metrics?x=1", "events?after=-1", "events?after=0&after=1",
                     "events?offset=0", "overview?after=", "overview?after=0&host=desktop-pc", "conversations?ids=", "conversations?ids=C1,", "conversations?ids=T1",
                     "conversations?ids=C1&ids=C2", "conversations?ids=" + ",".join(["C1"] * 201), "jobs/1?offset=0", "jobs/1/output?offset=", "jobs/1/output?offset=-1",
                     "jobs/1/output?offset=" + "1" * 20, "jobs/1/output?after=0", DATA + "?path=/", c + "messages?message=1", c + "progress?message=1",
                     c + "messages/1/progress?path=/", c + "messages/1/steps?after=", c + "messages/1/steps/2/data?after=0"):
            self.assertEqual(self.status("GET", self.api + path), 400, path)
        steer = {"message_id": 1, "text": "x"}
        bad_choice = ({"model": "--resume"}, {"model": "a b"}, {"model": "a" * 101}, {"model": "x\n"}, {"model": None}, {"effort": "HIGH"},
                      {"effort": "a" * 17}, {"effort": ["high"]}, {"tools": ["shell"]}, {"permissions": ["shell"]}, {"cwd": "/"}, {"session": "x"})
        bad_engine = tuple({"provider": x} for x in ("", "x", "Codex", "codex\n", "agy ", "../agy", "claude|codex", ["codex"], None, 1))
        cases: tuple[tuple[str, str, dict[str, Any], tuple[dict[str, Any], ...]], ...] = (
            ("POST", "conversations", CHAT, (*bad_choice, *bad_engine, {"role": "supervisor"}, {"role": "anonymous"}, {"role": "worker"}, {"role": "worker", "task": "T1"},
                                             {"role": "reviewer", "task": "T1"}, {"role": None}, {"task": "T1"}, {"config": {}})),
            ("POST", "conversations/SV1/resume", {}, bad_choice), ("PUT", c + "settings", CHOICE, bad_choice),
            ("POST", "models", {"provider": "claude", "refresh": True}, (*bad_engine, {"refresh": 1}, {"refresh": None}, {"args": "x"}, {"cwd": "/"}, {"model": "x"})),
            ("PUT", "supervisor/next", {"provider": "codex"}, (*bad_engine, {"model": "x"}, {"supervisor": "SV1"})),
            ("PUT", c + "archive", {"archived": True}, ({"archived": 1}, {"archived": None}, {"stop": True})),
            ("POST", c + "steer", steer, (*({"message_id": x} for x in (0, -1, True, "1", 1.0, None, 2**63)), {"text": " "}, {"text": "a\0"}, {"file_ids": [FID]}, {"command": "x"})),
            ("POST", c + "messages", {"text": "x"}, ({"text": " "}, {"command": "x"}, *({"file_ids": x} for x in (
                [], None, FID, [FID, FID], ["../x"], [[FID]], [f"{i:032x}" for i in range(9)])))),
            ("POST", c + "attachments", {"name": "x", "size": 1}, ({"name": " "}, {"name": "a\0"}, {"size": -1}, {"size": True}, {"size": 1.5}, {"path": "/x"})),
            ("PUT", "pc/chrome/permissions/site", {"profile_id": "0123abcd", "site": "x", "level": None}, ({"level": "always"}, {"level": True}, {"site": " "}, {"site": None}, {"host": "x"})),
            ("POST", "pc/computer-use/child-session/quit", {"from": ["signing"]}, ({"from": []}, {"from": ["x"]}, {"from": "signing"}, {"from": None}, {"order": "open"})),
            ("POST", "pc/asks/windows-k1/answer", {"revision": "x", "answer": "once"}, ({"answer": "always"}, {"revision": None}, {"conversation_id": "C1"})),
            ("PUT", DATA, PART, ({"offset": -1}, {"offset": "0"}, {"offset": True}, {"data": ""}, {"data": 1}, {"path": "/x"})))
        for method, path, good, bads in cases:
            for bad in bads:
                self.assertEqual(self.status(method, self.api + path, {**good, **bad}), 400, (path, bad))
            for name in good:
                if name != "refresh":
                    self.assertEqual(self.status(method, self.api + path, {k: v for k, v in good.items() if k != name}), 400, (path, name))
            self.assertEqual(self.status(method, self.api + path + "?x=1", good), 400, path)
        self.assertEqual(self.seen, [])

    def test_away(self) -> None:
        """別のホストの分は、経路の名前だけを host に付けて、同じ検査の後で渡す。つながる前の失敗は、書き込みだけ 424。"""
        away, say = self.base + "api/peers/desktop-pc/v1/", "conversations/C1/messages"
        self.assertEqual([self.status("GET", away + "status"), self.status("GET", away + "events?after=0"), self.status("POST", away + say, {"text": "x"})], [200] * 3)
        self.assertEqual([each[:2] for each in self.seen], [
            ("GET", "/api/v1/status?host=desktop-pc"), ("GET", "/api/v1/events?after=0&host=desktop-pc"), ("POST", f"/api/v1/{say}?host=desktop-pc")])
        self.seen.clear()
        own, text, name = self.api, {"text": "x"}, self.base + "api/peers/"
        for method, path, body, want in (
                ("GET", away + "status?host=other", None, 400), ("GET", away + "events?after=0&host=other", None, 400), ("GET", own + "status?host=desktop-pc", None, 400),
                ("POST", away + say + "?host=other", text, 400), ("POST", own + say + "?host=desktop-pc", text, 400),
                ("POST", away + "restart", {}, 404), ("POST", away + "conversations", {**CHAT, "role": "supervisor"}, 400),
                ("GET", name + "desktop-pc&host=other/v1/status", None, 404), ("GET", name + "desktop-pc%26x/v1/status", None, 404), ("GET", name + "/v1/status", None, 404)):
            self.assertEqual(self.status(method, path, body), want, path)
        plain = {k: v for k, v in self.headers("POST").items() if k not in INSTANCE}
        self.assertEqual(self.status("POST", away + say, text, plain), 400)
        for _ in range(server.MAX_AWAY):
            self.assertTrue(server.AWAYS.acquire(blocking=False))
        busy = self.status("GET", away + "status"), self.status("POST", away + say, text), self.status("GET", self.base + "api/peers")
        server.AWAYS.release(server.MAX_AWAY)
        self.assertEqual((busy, [each[1] for each in self.seen]), ((503, 424, 200), ["/api/v1/peers"]))
        self.halt()
        for _ in range(2):  # 残ったソケットがあるときと、保存先ごとないとき
            self.assertEqual([self.status("GET", own + "status"), self.status("POST", own + say, text), self.status("GET", self.base + "api/peers"),
                              self.status("GET", away + "status"), self.status("POST", away + say, text)], [503, 503, 503, 503, 424])
            shutil.rmtree(self.place.data, ignore_errors=True)
        self.assertFalse(self.place.data.exists())

    def test_gzip(self) -> None:
        """圧縮するのは、gzip を受け取れる相手への、大きな GET の 200 だけ。どの形でも中身は変わらない。"""
        big, edge = {"x": "あ" * 300_000}, gateway.GZIP_MIN - len(json.dumps({"x": ""}))

        def get(path: str, accept: str, method: str = "GET") -> tuple[bool, int, object]:
            status, headers, data = self.send(method, path, None if method == "GET" else {"provider": "claude"}, {**self.headers(method), "Accept-Encoding": accept})
            packed = headers["Content-Encoding"] == "gzip"
            return packed, status, json.loads(gzip.decompress(data) if packed else data)

        for query, base in ("", self.api), ("?host=desktop-pc", self.base + "api/peers/desktop-pc/v1/"):
            at = "/api/v1/status" + query
            for body, large in (big, True), ({"x": "a" * edge}, True), ({"x": "a" * (edge - 1)}, False):
                self.answers[at] = 200, body
                for accept, able in ("gzip, deflate, br, zstd", True), ("br;q=1, GZIP;q=0.5", True), ("identity", False), ("gzip;q=0", False), ("br, gzip; q=0.0", False):
                    self.assertEqual(get(base + "status", accept), (large and able, 200, body), (base, accept))
            self.answers.update({at: (500, big), f"/api/v1/{DATA}{query}": (200, big), "/api/v1/limits" + query: (200, big)})
            self.assertEqual(get(base + "status", "gzip"), (False, 500, big))
            self.assertEqual(get(base + DATA, "gzip"), (False, 200, big), "添付の中身")
            self.assertEqual(get(base + "limits", "gzip", "POST"), (False, 200, big))


if __name__ == "__main__":
    unittest.main()
