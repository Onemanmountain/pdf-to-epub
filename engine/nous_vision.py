"""OpenAI-compatible Nous vision transport using existing Hermes OAuth.

Hermes authentication runs in its installed interpreter, isolating dependencies
and keeping credentials out of project configuration and saved evidence.
"""
import base64
import json
import os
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


class NousContextTooLarge(ValueError):
    """No request was sent; the complete context requires explicit partitioning."""


class NousTransportError(RuntimeError):
    def __init__(self,kind,status=None,retry_after=None):
        self.kind,self.status,self.retry_after=kind,status,retry_after
        self.retryable=kind in ('URLError','TimeoutError','worker_timeout') or kind=='http_error' and status in (429,502,503,504)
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


class NousVisionClient:
    def __init__(self, *, hermes_root=None, python=None, model=MODEL,
                 timeout=300, record=None, json_mode=False):
        self.root = Path(hermes_root or Path(os.environ['LOCALAPPDATA'])/'hermes'/'hermes-agent')
        self.python = Path(python or self.root/'venv'/'Scripts'/'python.exe')
        if not self.python.is_file() or not (self.root/'hermes_cli'/'auth.py').is_file():
            raise RuntimeError('Hermes runtime/auth loader unavailable')
        self.model, self.timeout, self.record = model, timeout, record
        self.json_mode = json_mode
        # One book shares this client: a cooldown also gates queued workers.
        self._send_lock=threading.Lock()
        self._unavailable=None

    def _send(self, action, body=None):
        with self._send_lock:
            if self._unavailable is not None:raise self._unavailable
            for attempt in range(3):
                try:
                    return self._send_once(action,body)
                except NousTransportError as exc:
                    if not exc.retryable:raise
                    delay=max((60 if exc.status==429 else 5)*2**attempt,
                              retry_after_seconds(exc.retry_after) or 0)
                    # A persistent outage stops this client for this run. Outer
                    # semantic retries must not restart the network retry budget.
                    if attempt==2 or delay>300:
                        self._unavailable=exc
                        raise
                    print(json.dumps(dict(event='transport_backoff',status=exc.status,
                                          seconds=delay,attempt=attempt+1)),flush=True)
                    while delay>0:
                        interval=min(60,delay);time.sleep(interval);delay-=interval

    def _send_once(self, action, body=None):
        request = dict(action=action, hermes_root=str(self.root),
                       timeout=self.timeout, body=body)
        env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
        env.pop('PYTHONPATH',None)
        try:
            result = subprocess.run([str(self.python),'-B',str(Path(__file__).with_name('nous_bridge.py'))],
                input=json.dumps(request,ensure_ascii=False).encode('utf-8'),
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,timeout=self.timeout+60)
        except subprocess.TimeoutExpired:
            if self.record:self.record(action,body,dict(bridge_error='worker_timeout'))
            raise NousTransportError('worker_timeout') from None
        try:
            data = json.loads(result.stdout.decode('utf-8'))
        except (ValueError,UnicodeError):
            raise RuntimeError('Nous bridge returned invalid JSON') from None
        if self.record:
            self.record(action,body,data)
        if result.returncode or data.get('bridge_error'):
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
