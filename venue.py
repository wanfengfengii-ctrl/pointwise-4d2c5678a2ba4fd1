import http.client
import json
import sqlite3
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen


class BusinessError(Exception):
    def __init__(self, status, code, **details):
        super().__init__(code)
        self.status = status
        self.body = {'error': code, **details}


class LinkUnavailable(Exception):
    pass


def identifier(value, field):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise BusinessError(400, 'invalid_identifier', field=field)
    return value


def fields(value, required, optional=()):
    if not isinstance(value, dict):
        raise BusinessError(400, 'expected_object')
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    if missing or extra:
        raise BusinessError(400, 'invalid_fields', missing=sorted(missing), unexpected=sorted(extra))
    return value


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


@contextmanager
def database(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys = ON')
        yield db
    finally:
        db.close()


@contextmanager
def transaction(db, *, write=True):
    db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def url_path(*segments):
    return '/' + '/'.join(quote(part, safe='') for part in segments)


def exchange(base, method, path, body=None):
    data = None if body is None else packed(body).encode('utf-8')
    request = Request(base.rstrip('/') + path, data=data, method=method,
                      headers={'Content-Type': 'application/json', 'Accept': 'application/json'})
    try:
        try:
            response = urlopen(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, json.loads(response.read())
    except (URLError, OSError, http.client.HTTPException, ValueError, UnicodeError) as exc:
        raise LinkUnavailable(str(exc)) from exc


class JSONHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.handle_json('GET')

    def do_POST(self):
        self.handle_json('POST')

    def log_message(self, format, *args):
        pass

    def read_json(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0:
                raise ValueError('empty body')
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError('incomplete body')
            return json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeError) as exc:
            raise BusinessError(400, 'invalid_json') from exc

    def handle_json(self, method):
        try:
            try:
                path = urlsplit(self.path).path
                parts = tuple(unquote(part, errors='strict') for part in path[1:].split('/'))
            except ValueError as exc:
                raise BusinessError(400, 'invalid_path') from exc
            reply = self.route(method, parts, self.read_json() if method == 'POST' else None)
        except BusinessError as exc:
            reply = exc.status, exc.body
        if reply is None:
            self.close_connection = True
            return
        status, payload = reply
        data = packed(payload).encode('utf-8')
        try:
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
