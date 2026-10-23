"""Tool-owned v2 call binding, not visual authority.

Protects ordinary API use, not hostile Python with access to module internals.
Frozen construction is not issuance. Controlled transports may return VisionResult
for protocol tests; only production wrappers establish real network observations.
"""
import base64
import hashlib
import json
import uuid
import weakref
from dataclasses import dataclass


def digest(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


@dataclass(frozen=True,eq=False)
class VisionResult:
    raw: str
    backend: str
    finish: dict
    prompt_digest: str
    image_digest: str


@dataclass(frozen=True,eq=False)
class MultiVisionResult:
    raw: str
    backend: str
    finish: dict
    prompt_digest: str
    image_digests: tuple


def normal_finish(result):
    if result.backend == 'ollama':
        return result.finish.get('done') is True and result.finish.get('done_reason') == 'stop'
    return result.backend in ('ark','nous','controlled') and result.finish.get('finish_reason') == 'stop'


@dataclass(frozen=True,eq=False)
class BoundRawObservation:
    payload: str


_ISSUED = weakref.WeakKeyDictionary()
_CALLS = {}
_BOUND_RESULTS = weakref.WeakKeyDictionary()


def manifest(request):
    return [dict(label=str(i),source_id=s['source_id'],page=s['page'],
                 reading_order=s['reading_order'],bbox=s['bbox'])
            for i,s in enumerate(request['sources'])]


def call_bound_observation(request,image,prompt,call,*,protocol_version=2,tier,recheck=False):
    if type(protocol_version) is not int or protocol_version != 2 or request.get('protocol_version') != 2:
        raise ValueError('unsupported binding protocol version')
    unsigned={k:v for k,v in request.items() if k not in ('image','request_digest')}
    if digest(canonical(unsigned).encode('utf-8')) != request['request_digest']:
        raise ValueError('tool request digest mismatch')
    picture_digest=digest(base64.b64decode(image,validate=True))
    if picture_digest != request['image']['image_digest']:
        raise ValueError('binding image bytes changed')
    result=call(prompt,image)
    if type(result) is not VisionResult or not isinstance(result.raw,str) or not normal_finish(result):
        raise ValueError('v2 requires normal-end VisionResult; no historical string adoption')
    if result.prompt_digest != digest(prompt.encode('utf-8')) or result.image_digest != picture_digest:
        raise ValueError('transport prompt/image binding mismatch')
    if result in _BOUND_RESULTS:
        raise ValueError('transport result already bound; independent call required')
    data=dict(protocol_version=2,call_id=uuid.uuid4().hex,tier=tier,
              observation_pass='recheck' if recheck else 'proposal',request=request,
              manifest=manifest(request),prompt=prompt,prompt_digest=result.prompt_digest,
              raw=result.raw,raw_digest=digest(result.raw.encode('utf-8')),
              backend=result.backend,finish=result.finish,image_digest=picture_digest)
    payload=canonical(data)
    bound=BoundRawObservation(payload)
    _ISSUED[bound]=payload;_CALLS[data['call_id']]=payload
    _BOUND_RESULTS[result]=data['call_id']
    return bound


def binding_data(bound,request,*,tier,recheck=False,prompt):
    if type(bound) is BoundRawObservation:
        if _ISSUED.get(bound) != bound.payload:
            raise ValueError('unissued raw observation')
        data=json.loads(bound.payload)
    elif type(bound) is dict:
        data=bound
    else:
        raise ValueError('unissued raw observation')
    if _CALLS.get(data.get('call_id')) != canonical(data):
        raise ValueError('raw observation seal changed or unissued')
    if (data['protocol_version'] != 2 or request.get('protocol_version') != 2 or
            data['request'] != request or data['manifest'] != manifest(request) or
            data['tier'] != tier or data['observation_pass'] != ('recheck' if recheck else 'proposal') or
            data['prompt'] != prompt or data['prompt_digest'] != digest(prompt.encode('utf-8')) or
            data['image_digest'] != request['image']['image_digest'] or
            data['raw_digest'] != digest(data['raw'].encode('utf-8')) or
            not normal_finish(VisionResult(data['raw'],data['backend'],data['finish'],data['prompt_digest'],data['image_digest']))):
        raise ValueError('raw observation binding mismatch')
    return data
