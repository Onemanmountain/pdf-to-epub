"""Nous network worker, run with Hermes' own Python and normal OAuth loader.

Only request/response JSON crosses stdin/stdout; credentials never leave this
process. No book or credential is placed on a command line.
"""
import contextlib
from datetime import datetime, timezone
import email.utils
import http.client
import io
import json
import math
import sys
import urllib.error
import urllib.request


HOST = 'inference-api.nousresearch.com'
BASE = f'https://{HOST}/v1'
_STALE = (http.client.BadStatusLine, http.client.CannotSendRequest,
          http.client.ResponseNotReady, ConnectionError)
# Preserve the supported legacy urllib request header in the persistent transport.
_USER_AGENT = f'Python-urllib/{sys.version_info.major}.{sys.version_info.minor}'


def _resolver(hermes_root):
    sys.path.insert(0, hermes_root)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        from hermes_cli.auth import resolve_nous_runtime_credentials
    return resolve_nous_runtime_credentials


def _credentials(resolve, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return resolve(timeout_seconds=30, **kwargs)


def _route(action):
    if action == 'catalog':
        return 'GET', '/models'
    if action == 'chat':
        return 'POST', '/chat/completions'
    raise ValueError('unsupported Nous bridge action')


def _sanitize_retry_after(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            parsed = email.utils.parsedate_to_datetime(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            seconds = (parsed - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    clamped = min(60.0, max(0.5, seconds))
    return str(int(clamped)) if clamped.is_integer() else f'{clamped:.2f}'


def _http_error(status, payload, retry_after):
    result = {'bridge_error': 'http_error', 'status': status,
              'upstream_body': payload.decode('utf-8', errors='replace')}
    clean = _sanitize_retry_after(retry_after)
    if clean is not None:
        result['retry_after'] = clean
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward OAuth credentials or book payloads to another URL.
        return None


def main():
    request = json.load(sys.stdin)
    credentials = _credentials(_resolver(request['hermes_root']))
    base = credentials['base_url'].rstrip('/')
    # The user authorized this destination, not arbitrary operator overrides.
    if base != BASE:
        raise ValueError('unexpected Nous inference destination')
    method, path = _route(request['action'])
    body = None if method == 'GET' else json.dumps(request['body'], ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(base + path,
        data=body, headers={'Content-Type':'application/json',
                           'Authorization':'Bearer '+credentials['api_key']})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=request['timeout']) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        # Retain upstream diagnostics, never authorization headers or auth state.
        with exc:
            result = _http_error(exc.code, exc.read(), exc.headers.get('Retry-After'))
    print(json.dumps(result,ensure_ascii=False))


class _PersistentBridge:
    def __init__(self, hermes_root):
        self.connection = None
        self.resolve = _resolver(hermes_root)
        self.key = self._key()

    def _key(self, **kwargs):
        credentials = _credentials(self.resolve, **kwargs)
        if credentials['base_url'] != BASE:
            raise ValueError('unexpected Nous inference destination')
        key = credentials['api_key']
        if not isinstance(key, str) or not key or any(not 33 <= ord(c) <= 126 for c in key):
            raise ValueError('invalid Nous runtime credentials')
        return key

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def _exchange(self, method, path, data, timeout):
        for attempt in range(2):
            if self.connection is None:
                self.connection = http.client.HTTPSConnection(HOST, timeout=timeout)
            conn = self.connection
            reused = conn.sock is not None
            response_started = False
            try:
                conn.timeout = timeout
                if reused:
                    conn.sock.settimeout(timeout)
                conn.request(method, '/v1' + path, body=data, headers={
                    'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.key,
                    'User-Agent': _USER_AGENT})
                with conn.getresponse() as response:
                    response_started = True
                    if not 200 <= response.status < 300:
                        self.close()
                        return response.status, b'', response.getheader('Retry-After')
                    return response.status, response.read(), response.getheader('Retry-After')
            except (http.client.HTTPException, OSError) as exc:
                self.close()
                # Retry a stale reused socket once, not a partial response or a timeout.
                if attempt or not reused or response_started or not isinstance(exc, _STALE):
                    raise
        raise AssertionError('unreachable reconnect loop')

    def send(self, request):
        method, path = _route(request['action'])
        timeout = request['timeout']
        if type(timeout) not in (int, float) or not 0 < timeout < math.inf:
            raise ValueError('invalid request timeout')
        data = None if method == 'GET' else json.dumps(request['body'], ensure_ascii=False).encode('utf-8')
        status, payload, retry_after = self._exchange(method, path, data, timeout)
        if status == 401:
            initial = self.key
            try:
                self.key = self._key(force_refresh=True, stale_access_token=initial)
            except Exception:
                # Failed refresh is still an authentication failure, not a transient network retry.
                return {'bridge_error': 'http_error', 'status': 401}
            if self.key != initial:
                status, payload, retry_after = self._exchange(method, path, data, timeout)
        if not 200 <= status < 300:
            # Do not relay arbitrary diagnostics/headers that could echo secrets or input.
            error = {'bridge_error': 'http_error', 'status': status}
            clean = _sanitize_retry_after(retry_after)
            if clean is not None:
                error['retry_after'] = clean
            return error
        # A provider response is not an opportunity to expose the authorization header.
        payload = payload.replace(self.key.encode('ascii'), b'[redacted]')
        try:
            return _strict_json(payload)
        except (ValueError, RecursionError):
            return {'bridge_error': 'invalid_response_json'}


def _strict_json(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('duplicate JSON field')
        return result

    def invalid_constant(_):
        raise ValueError('invalid JSON constant')

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)


def persistent_main():
    bridge = None
    try:
        for line in sys.stdin:
            try:
                request = _strict_json(line)
                if request['action'] == 'shutdown':
                    break
                # The protocol's first request carries the runtime root; credentials
                # never pass through the parent process or the command line.
                if bridge is None:
                    bridge = _PersistentBridge(request['hermes_root'])
                result = bridge.send(request)
            except Exception as exc:
                result = {'bridge_error': type(exc).__name__}
            print(json.dumps(result), flush=True)
    finally:
        if bridge is not None:
            bridge.close()


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--persistent']:
            persistent_main()
        else:
            main()
    except Exception as exc:
        print(json.dumps({'bridge_error':type(exc).__name__}))
        sys.exit(1)
