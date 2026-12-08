import json
from http.client import HTTPConnection
from urllib.parse import urlsplit


class BoardUnavailable(Exception):
    """Raised when the configured board cannot answer over loopback."""


class BoardClient:
    def __init__(self, board_url, timeout=5):
        parts = urlsplit(board_url)
        if parts.scheme != 'http' or not parts.hostname or parts.path not in ('', '/'):
            raise ValueError('board-url must be an http base URL without a path')
        self.host = parts.hostname
        self.port = parts.port or 80
        self.timeout = timeout

    def _call(self, method, path, payload=None, query=None):
        url = path
        if query:
            url += '?' + query
        body = json.dumps(payload).encode('utf-8') if payload is not None else None
        headers = {'Content-Type': 'application/json'} if body is not None else {}
        try:
            connection = HTTPConnection(self.host, self.port, timeout=self.timeout)
            connection.request(method, url, body=body, headers=headers)
            response = connection.getresponse()
            data = json.loads(response.read().decode('utf-8'))
        except (OSError, ValueError) as error:
            raise BoardUnavailable(str(error)) from error
        finally:
            try:
                connection.close()
            except Exception:
                pass
        return response.status, data

    def post(self, path, **payload):
        return self._call('POST', path, payload=payload)

    def get(self, path, **query):
        from urllib.parse import urlencode

        return self._call('GET', path, query=urlencode(query))
