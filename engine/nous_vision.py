"""OpenAI-compatible Nous vision transport using existing Hermes OAuth.

Hermes authentication runs in its installed interpreter, isolating dependencies
and keeping credentials out of project configuration and saved evidence.
"""
import atexit
import base64
import json
import os
import queue
import re
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
import subprocess

from .structure_binding import MultiVisionResult, VisionResult, digest

MODEL = 'openai/gpt-6.1-sol'
BASE = 'https://inference-api.nousresearch.com/v1'
MAX_REQUEST_BYTES = 9_900_000  # Actual UTF-8 body, retaining 100 kB below upstream's 10 MB limit.
NETWORK_ERRORS = frozenset({
    'URLError', 'TimeoutError', 'worker_timeout', 'worker_exit', 'BrokenPipeError',
    'RemoteDisconnected', 'BadStatusLine', 'CannotSendRequest', 'ResponseNotReady',
    'IncompleteRead', 'ConnectionError', 'ConnectionResetError', 'ConnectionAbortedError',
    'ConnectionRefusedError', 'socket.gaierror', 'gaierror', 'OSError',
})


class NousContextTooLarge(ValueError):
    """No request was sent; the complete context requires explicit partitioning."""


class NousTransportError(RuntimeError):
    def __init__(self,kind,status=None,retry_after=None):
        self.kind,self.status,self.retry_after=kind,status,retry_after
        self.retryable=kind in NETWORK_ERRORS or kind=='http_error' and status in (429,502,503,504)
        super().__init__('Nous bridge failed: '+str(kind)+' status='+str(status or 'unavailable'))


def retry_after_seconds(value):
    """Only the standard Retry-After header controls the minimum delay."""
    if not isinstance(value,str):return None
    value=value.strip()
    if re.fullmatch(r'[0-9]+',value):return int(value)
    try:
        stamp=parsedate_to_datetime(value)
        if stamp.tzinfo is None:return None
        return max(0,stamp.timestamp()-time.time())
    except (ValueError,TypeError,OverflowError):return None


class _BridgeWorker:
    """One borrowed pipe pair, with a deadline spanning both writes and reads."""

    def __init__(self, command, env):
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, env=env)
        self.requests = queue.Queue()
        self._stop_lock = threading.Lock()
        self._stopped = False
        self.thread = threading.Thread(target=self._run, daemon=True, name='nous-bridge-io')
        self.thread.start()

    def _run(self):
        proc = self.process
        assert proc.stdin is not None and proc.stdout is not None
        try:
            with proc.stdin as writer, proc.stdout as reader:
                while (job := self.requests.get()) is not None:
                    payload, reply = job
                    try:
                        writer.write(payload + b'\n')
                        writer.flush()
                        line = reader.readline()
                    except (OSError, ValueError):
                        line = b''
                    reply.put(line)
                    if not line.endswith(b'\n'):
                        break
        except OSError:
            pass  # Buffered stdin can raise again on close after a broken pipe.

    def exchange(self, payload, timeout):
        reply = queue.Queue(maxsize=1)
        with self._stop_lock:
            if self._stopped:
                raise NousTransportError('client_closed')
            self.requests.put((payload, reply))
        try:
            line = reply.get(timeout=timeout)
        except queue.Empty:
            raise NousTransportError('worker_timeout') from None
        if not line.endswith(b'\n'):
            raise NousTransportError('worker_exit')
        return line

    def close(self):
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
            self.requests.put(None)  # Idle worker closes stdin (EOF) for a graceful exit.
            try:
                self.process.wait(timeout=.25)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.thread.join()


class NousVisionClient:
    def __init__(self, *, hermes_root=None, python=None, model=MODEL,
                 timeout=300, record=None, json_mode=False, max_workers=3, persistent=True):
        if type(max_workers) is not int or not 1 <= max_workers <= 8:
            raise ValueError('max_workers must be an integer in 1..8')
        if type(persistent) is not bool:
            raise ValueError('persistent must be a boolean')
        self.root = Path(hermes_root or Path(os.environ.get('LOCALAPPDATA', Path.home()/'AppData'/'Local'))/'hermes'/'hermes-agent')
        self.python = Path(python or self.root/'venv'/'Scripts'/'python.exe')
        self.model, self.timeout, self.record = model, timeout, record
        self.json_mode = json_mode
        self.max_workers, self.persistent = max_workers, persistent
        self._send_lock = threading.Lock()  # Legacy NousAdapter temporarily changes timeout.
        self._backoff_lock = threading.Lock()
        self._cooldown_until = 0
        self._unavailable = None
        self._pool = queue.LifoQueue(maxsize=max_workers)
        for _ in range(max_workers):
            self._pool.put_nowait(None)
        self._pool_ready = threading.Condition()
        self._workers = set()
        self._closed = False

    def _command(self):
        if not self.python.is_file() or not (self.root/'hermes_cli'/'auth.py').is_file():
            raise RuntimeError('Hermes runtime/auth loader unavailable')
        env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
        env.pop('PYTHONPATH', None)
        return [str(self.python), '-B', str(Path(__file__).with_name('nous_bridge.py'))], env

    def _borrow(self):
        with self._pool_ready:
            self._pool_ready.wait_for(lambda: self._closed or not self._pool.empty())
            if self._closed:
                raise NousTransportError('client_closed')
            worker = self._pool.get_nowait()
            try:
                if worker is not None and worker.process.poll() is not None:
                    worker.close()
                    self._workers.discard(worker)
                    worker = None
                if worker is None and self.persistent:
                    command, env = self._command()
                    worker = _BridgeWorker(command + ['--persistent'], env)
                    if not self._workers:
                        atexit.register(self.close)
                    self._workers.add(worker)
                return worker
            except BaseException:
                self._pool.put_nowait(None)
                self._pool_ready.notify()
                raise

    def _release(self, worker, healthy):
        if worker is not None and not healthy:
            worker.close()
        with self._pool_ready:
            if worker is not None and not healthy:
                self._workers.discard(worker)
            if not self._closed:
                self._pool.put_nowait(worker if healthy else None)
                self._pool_ready.notify()

    def close(self):
        """Close this client, including idle and borrowed child processes."""
        with self._pool_ready:
            self._closed = True
            self._pool_ready.notify_all()
            workers = tuple(self._workers)
            self._workers.clear()
        for worker in workers:
            worker.close()
        atexit.unregister(self.close)

    def _send(self, action, body=None):
        for attempt in range(3):
            while True:
                with self._backoff_lock:
                    if self._unavailable is not None:
                        raise self._unavailable
                    remaining = self._cooldown_until - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 60))
            try:
                return self._send_once(action, body)
            except NousTransportError as exc:
                if not exc.retryable:
                    raise
                delay = max((60 if exc.status == 429 else 5) * 2**attempt,
                            retry_after_seconds(exc.retry_after) or 0)
                with self._backoff_lock:
                    if attempt == 2 or delay > 300:
                        self._unavailable=exc
                        raise
                    self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)
                print(json.dumps(dict(event='transport_backoff', status=exc.status,
                                      seconds=delay, attempt=attempt+1)), flush=True)

    def _send_once(self, action, body=None):
        request = dict(action=action, hermes_root=str(self.root),
                       timeout=self.timeout, body=body)
        payload = json.dumps(request, ensure_ascii=False).encode('utf-8')
        worker = self._borrow()
        healthy = False
        try:
            returncode = 0
            if worker is not None:
                raw = worker.exchange(payload, request['timeout']+60)
            else:
                command, env = self._command()
                result = subprocess.run(command, input=payload, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, env=env, timeout=request['timeout']+60)
                raw, returncode = result.stdout, result.returncode
            try:
                data = json.loads(raw.decode('utf-8'))
                if not isinstance(data, dict):
                    raise ValueError('expected a bridge JSON object')
            except (ValueError, RecursionError):
                raise NousTransportError('invalid_response_json') from None
            healthy = True  # HTTP errors are valid messages; the process may be reused.
        except (subprocess.TimeoutExpired, NousTransportError) as exc:
            kind = exc.kind if isinstance(exc, NousTransportError) else 'worker_timeout'
            if self.record:
                self.record(action, body, dict(bridge_error=kind))
            raise NousTransportError(kind) from None
        finally:
            self._release(worker, healthy)
        if self.record:
            self.record(action,body,data)
        if returncode or data.get('bridge_error'):
            raise NousTransportError(data.get('bridge_error','worker_exit'),data.get('status'),data.get('retry_after'))
        return data

    def catalog(self):
        return self._send('catalog')

    def __call__(self, prompt, images, *, detail=False, completion_tokens=None):
        multi = isinstance(images,list)
        if multi:
            from .arbitrate import _multi_payloads
            payloads = _multi_payloads(images)
        elif isinstance(images,str):
            payloads = [images]
            base64.b64decode(images,validate=True)
        else:
            raise ValueError('explicit PNG image input required')
        raw,finish=self._completion(prompt,payloads,completion_tokens=completion_tokens)
        pd = digest(prompt.encode('utf-8'))
        ids = tuple(digest(base64.b64decode(p,validate=True)) for p in payloads)
        if multi:
            return MultiVisionResult(raw,'nous',finish,pd,ids)
        if detail:
            return VisionResult(raw,'nous',finish,pd,ids[0])
        return raw

    def reason(self, prompt):
        """Text-only candidate/veto lane, never an image observation envelope."""
        return self._completion(prompt,[])[0]

    def _completion(self,prompt,payloads,*,completion_tokens=None):
        # Bounded graph callers select an explicit output ceiling independently
        # of their complete input evidence. Other protocols retain their policy.
        if completion_tokens is not None and (type(completion_tokens) is not int or not 8192<=completion_tokens<=128000):
            raise ValueError('explicit completion budget must be an integer in 8192..128000')
        budget = max(8192,len(prompt)*2) if completion_tokens is None else completion_tokens
        if budget > 128000:
            raise NousContextTooLarge('Nous request needs splitting: full response budget exceeds model limit')
        body = dict(model=self.model,reasoning_effort='medium',
                    max_completion_tokens=budget,
                    messages=[dict(role='user',content=[dict(type='text',text=prompt)]+
                        [dict(type='image_url',image_url=dict(url='data:image/png;base64,'+p)) for p in payloads])])
        # Protocol callers opt in; ordinary text/candidate callers keep their
        # existing output contract. Local schema and evidence checks still apply.
        if self.json_mode:body['response_format']=dict(type='json_object')
        carrier=None
        if len(json.dumps(body,ensure_ascii=False).encode('utf-8'))>MAX_REQUEST_BYTES:
            if not payloads:raise NousContextTooLarge('complete Nous text request exceeds HTTP body limit')
            from .vision_pdf import pack
            pdf,carrier=pack(payloads)
            mapping='The attached native PDF is a LOSSLESS carrier for the ordered image inputs in REQUEST. '
            mapping+='PDF page n is exactly input image n; each page renders pixel-for-pixel to its canonical supplied PNG at 72 dpi. No page, glyph or registration mark was omitted. '
            mapping+='Use image IDs, coordinates and permissions from REQUEST, not PDF page numbering as book numbering. No OCR parser is permitted. CARRIER='+json.dumps(carrier,separators=(',',':'))
            body['messages'][0]['content']=[dict(type='text',text=prompt+'\n'+mapping),
                dict(type='file',file=dict(filename='vision-context.pdf',file_data='data:application/pdf;base64,'+base64.b64encode(pdf).decode('ascii')))]
            body['plugins']=[dict(id='file-parser',pdf=dict(engine='native'))]
            if len(json.dumps(body,ensure_ascii=False).encode('utf-8'))>MAX_REQUEST_BYTES:
                raise NousContextTooLarge('complete lossless Nous visual context exceeds HTTP body limit; splitting required')
        data = self._send('chat',body)
        choice = data['choices'][0]
        if choice.get('finish_reason') != 'stop':
            raise ValueError('Nous response did not finish normally')
        raw = choice['message']['content']
        if carrier and any(a.get('type')=='file' for a in choice['message'].get('annotations',[]) if isinstance(a,dict)):
            raise ValueError('Nous returned parsed-file annotations instead of the required native visual input')
        if not isinstance(raw,str) or not raw.strip():
            raise ValueError('Nous returned empty/non-text content')
        returned=data.get('model')
        if returned!=self.model and not re.fullmatch(re.escape(self.model)+r'-\d{8}',returned or ''):
            raise ValueError('Nous returned a model other than the selected model')
        finish = dict(finish_reason='stop',usage=data.get('usage'),model=data.get('model'),id=data.get('id'))
        if self.json_mode:finish['response_format']=dict(body['response_format'])
        if carrier:
            finish['vision_carrier']=carrier
        if carrier or self.json_mode:
            finish['wire_text_sha256']=digest(body['messages'][0]['content'][0]['text'].encode('utf-8'))
            finish['wire_body_sha256']=digest(json.dumps(body,ensure_ascii=False).encode('utf-8'))
        return raw,finish
