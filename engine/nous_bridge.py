"""Nous network worker, run with Hermes' own Python and normal OAuth loader.

Only request/response JSON crosses stdin/stdout; credentials never leave this
process. No book or credential is placed on a command line.
"""
import contextlib
import io
import json
import sys
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward OAuth credentials or book payloads to another URL.
        return None


def main():
    request = json.load(sys.stdin)
    sys.path.insert(0, request['hermes_root'])
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        from hermes_cli.auth import resolve_nous_runtime_credentials
        credentials = resolve_nous_runtime_credentials(timeout_seconds=30)
    base = credentials['base_url'].rstrip('/')
    # The user authorized this destination, not arbitrary operator overrides.
    if base != 'https://inference-api.nousresearch.com/v1':
        raise ValueError('unexpected Nous inference destination')
    catalog = request['action'] == 'catalog'
    if not catalog and request['action'] != 'chat':
        raise ValueError('unsupported Nous bridge action')
    body = None if catalog else json.dumps(request['body'], ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(base + ('/models' if catalog else '/chat/completions'),
        data=body, headers={'Content-Type':'application/json',
                           'Authorization':'Bearer '+credentials['api_key']})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=request['timeout']) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        # Retain upstream diagnostics, never authorization headers or auth state.
        result = {'bridge_error':'http_error','status':exc.code,
                  'upstream_body':exc.read().decode('utf-8',errors='replace')}
        if exc.headers.get('Retry-After') is not None:
            result['retry_after']=exc.headers['Retry-After']
    print(json.dumps(result,ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(json.dumps({'bridge_error':type(exc).__name__}))
        sys.exit(1)
