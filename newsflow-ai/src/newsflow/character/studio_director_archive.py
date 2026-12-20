"""Keep only the director's bounded text response, protected for this account and attempt."""
import base64
from contextvars import ContextVar
from hashlib import sha256
import json
import re

from newsflow.intelligence.credentials import CredentialError, _entropy
from .registry import atomic_json, safe_path

on_reply = ContextVar("studio_director_reply", default=None)
scoped_crypt = ContextVar("studio_director_archive_crypt", default=None)
BLOCK = 24 * 1024
MAX_BYTES = 3 * 1024 * 1024
NAME = re.compile(r'director-(plan|recovery)-([1-9][0-9]*)\.private\.json')


def filename(key, attempt):
    return f'director-{"plan" if key == "director" else "recovery"}-{attempt}.private.json'


def entropy(project_id,name,block):
    label = project_id+'/'+name
    if block is not None:
        digest,index = block
        label += f'/v2/{digest}/{index}'
    return _entropy(label.encode())


def crypt(folder,project_id,name,block,payload,writing):
    if operation := scoped_crypt.get():
        return operation(folder,project_id,name,block,payload,writing)
    from newsflow.intelligence.credentials import _native_cipher
    cipher = _native_cipher()
    method = cipher.protect if writing else cipher.unprotect
    return method(bytearray(payload),entropy(project_id,name,block))


def store(folder,project,key,attempt,reply):
    name = filename(key,attempt)
    data = json.dumps(reply,ensure_ascii=False,separators=(',',':')).encode()
    if not 0 < len(data) <= MAX_BYTES:
        return {'storage':'unavailable'}
    digest = sha256(data).hexdigest()
    try:
        parts = []
        for index,offset in enumerate(range(0,len(data),BLOCK)):
            encrypted = crypt(folder,project['id'],name,(digest,index),data[offset:offset+BLOCK],True)
            parts.append(base64.b64encode(encrypted).decode('ascii'))
        atomic_json(folder/name,{'version':2,'sha256':digest,'parts':parts},folder)
    except (CredentialError,OSError,ValueError):
        return {'storage':'unavailable'}
    return {'file':name,'storage':'protected'}


def read(folder,project,name):
    if not isinstance(name,str) or not NAME.fullmatch(name):
        return None
    path = safe_path(folder/name,folder)
    if path.stat().st_size > 6*1024*1024:
        return None
    raw = json.loads(path.read_bytes())
    if isinstance(raw,str):  # Original single-blob archives.
        data = crypt(folder,project['id'],name,None,base64.b64decode(raw,validate=True),False)
    else:
        if not isinstance(raw,dict) or raw.get('version') != 2:
            return None
        digest,parts = raw.get('sha256'),raw.get('parts')
        if (not isinstance(digest,str) or not re.fullmatch(r'[a-f0-9]{64}',digest)
                or not isinstance(parts,list) or not 0 < len(parts) <= MAX_BYTES//BLOCK):
            return None
        data = bytearray()
        for index,part in enumerate(parts):
            encrypted = base64.b64decode(part,validate=True)
            if len(encrypted) > 2*BLOCK:
                return None
            plain = crypt(folder,project['id'],name,(digest,index),encrypted,False)
            if not 0 < len(plain) <= BLOCK or index < len(parts)-1 and len(plain)!=BLOCK:
                return None
            data.extend(plain)
        if sha256(data).hexdigest()!=digest:
            return None
    return json.loads(data)
