import json
import sqlite3
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPException, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread


def initialize_recorder(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS probe_sound ("
        "event_id INTEGER PRIMARY KEY, payload TEXT NOT NULL)"
    )


def record_sound(db, *, ticket_id, session_id, beat, voices):
    payload = {"ticket_id": ticket_id, "session_id": session_id, "beat": beat, "voices": voices}
    db.execute("INSERT INTO probe_sound (payload) VALUES (?)", (json.dumps(payload),))


def read_sounds(db):
    rows = db.execute("SELECT payload FROM probe_sound ORDER BY event_id")
    return [json.loads(row[0]) for row in rows]


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@contextmanager
def _listen(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def discard_success_reply(upstream_port):
    class Proxy(QuietHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            try:
                with closing(HTTPConnection("127.0.0.1", upstream_port, timeout=5)) as peer:
                    peer.request("POST", self.path, body=body, headers={"Content-Type": "application/json"})
                    with peer.getresponse() as response:
                        status = response.status
                        payload = response.read()
            except (OSError, HTTPException):
                self.send_error(502, "upstream response unavailable")
                return
            if status == 200:
                self.close_connection = True
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with _listen(Proxy) as port:
        yield port


def _check_recorder():
    frame = {"ticket_id": 7, "session_id": 4, "beat": 2, "voices": []}
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_recorder(db)
        record_sound(db, **frame)
        db.rollback()
        assert read_sounds(db) == []
        with db:
            record_sound(db, **frame)
            record_sound(db, **frame)
        assert read_sounds(db) == [frame, frame]
        return read_sounds(db)


def _check_discard():
    received = []

    class Echo(QuietHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    with _listen(Echo) as upstream, discard_success_reply(upstream) as proxy:
        with closing(HTTPConnection("127.0.0.1", proxy, timeout=5)) as client:
            client.request("POST", "/echo", body=b"{}")
            try:
                client.getresponse().close()
            except RemoteDisconnected:
                pass
            else:
                raise AssertionError("successful upstream reply was not dropped")
    assert received == [{}]
    return received


if __name__ == "__main__":
    print(json.dumps({"committed_sound_rows": _check_recorder(), "forwarded_bodies": _check_discard()}))
