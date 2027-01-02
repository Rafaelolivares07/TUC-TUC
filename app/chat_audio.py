# -*- coding: utf-8 -*-
"""Audio para hilos chat: hablable + troceo + sintesis edge-tts + subida Cloudinary.
Solo stdlib en import (edge/cloudinary lazy) para pruebas sin dependencias.
"""
import hashlib
import os
import re
import tempfile

VOZ = 'es-CO-SalomeNeural'
VOLUMEN = '+50%'
MAX_TROZO = 400
CACHE_DIR = os.path.join(tempfile.gettempdir(), 'tuctuc_voz_cache')


def hablable(texto):
    """Texto apto para voz: fuera markdown, espacios colapsados."""
    t = re.sub(r'[*#`>|_~]', '', texto or '')
    return re.sub(r'\s+', ' ', t).strip()


def trocear(texto, maximo=MAX_TROZO):
    """Parte en trozos hablables de maximo N chars sin perder texto."""
    texto = (texto or '').strip()
    if not texto:
        return []
    if len(texto) <= maximo:
        return [texto]
    out, cur = [], ''
    for parte in re.split(r'(?<=[.!?…])\s+', texto):
        parte = parte.strip()
        if not parte:
            continue
        while len(parte) > maximo:
            corte = parte.rfind(' ', 0, maximo)
            if corte <= 0:
                corte = maximo
            if cur:
                out.append(cur)
                cur = ''
            out.append(parte[:corte].strip())
            parte = parte[corte:].strip()
        if not parte:
            continue
        if len((cur + ' ' + parte).strip()) <= maximo:
            cur = (cur + ' ' + parte).strip()
        else:
            if cur:
                out.append(cur)
            cur = parte
    if cur:
        out.append(cur)
    return out or [texto[:maximo]]


def _clave(texto):
    return hashlib.sha1('|'.join((VOZ, VOLUMEN, texto)).encode('utf-8')).hexdigest()


def sintetizar(texto):
    """mp3 local con la voz (cache compartida omni). Lanza excepcion si falla."""
    if not texto or not texto.strip():
        raise ValueError('texto vacio')
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
    except OSError:
        pass
    path = os.path.join(CACHE_DIR, _clave(texto) + '.mp3')
    if os.path.exists(path):
        return path
    try:
        import edge_tts
    except ImportError:
        raise RuntimeError('edge-tts no instalado')
    import asyncio
    try:
        asyncio.run(edge_tts.Communicate(texto, VOZ, volume=VOLUMEN).save(path))
    except Exception:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
        raise
    return path


def subir(path):
    """Sube mp3 a Cloudinary (mismo patron audio chat). Devuelve secure_url."""
    try:
        import cloudinary
        import cloudinary.uploader
    except ImportError:
        raise RuntimeError('cloudinary no instalado')
    cloudinary.config(cloud_name=os.getenv('CLOUDINARY_CLOUD_NAME'),
                      api_key=os.getenv('CLOUDINARY_API_KEY'),
                      api_secret=os.getenv('CLOUDINARY_API_SECRET'))
    with open(path, 'rb') as f:
        r = cloudinary.uploader.upload(f, resource_type='video',
                                       folder='tuctuc_chat_audio', format='mp3')
    return r['secure_url']
