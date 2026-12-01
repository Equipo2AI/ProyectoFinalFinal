"""Recuperacion lexical (BM25) sobre los documentos reales del repositorio, sin red.

Contrato: ``retrieve(question, k)`` devuelve ``[{'source', 'page', 'text', ...}]``
con pasajes literales. Lo usa el agente de normatividad como respaldo cuando
Pinecone no responde y como mitad lexica de la busqueda hibrida.

- Busca en todos los archivos. El nombre del archivo suma puntos, pero ya no
  decide de antemano que archivos se revisan (antes el titulo largo del aviso
  de privacidad nunca ganaba y sus pasajes no se podian recuperar).
- Si existe ``.semantic_chunks_cache.json`` (lo genera ``upload_files.py``),
  usa exactamente los mismos fragmentos que se indexaron en Pinecone.
- Cada llamada MCP es un proceso nuevo: los fragmentos se guardan en disco
  (``RAG_LOCAL_INDEX_CACHE``) para no volver a leer los PDF en cada consulta.
"""
from collections import Counter
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import unicodedata

from proyecto.agents.normatividad_consulta import fuentes_mencionadas, siglas

REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / 'data_governance_files'
SEMANTIC_CACHE_NAME = '.semantic_chunks_cache.json'
EXTENSIONS = {'.pdf', '.txt'}
STOP = set('segun ley para por que cual cuales cuanto cuantos tiempo puede banco banamex los las del una uno unos unas como mis mi sus con sin este esta ellos estar sobre entre persona'.split())
# Expansiones ligeras que ya existian; las siglas vienen de normatividad_consulta.
EXPANSIONS = {'fines': 'finalidades propositos', 'utilizar': 'tratamiento', 'tiempo': 'plazo', 'plazo': 'termino'}

INDEX_VERSION = 2
CHUNK_CHARS = 1500        # tamano objetivo de un pasaje propio
CHUNK_MAX_CHARS = 2200    # una oracion muy larga se corta por tamano
BM25_K1 = 1.5
BM25_B = 0.75
TITLE_WEIGHT = 0.5        # cuanto multiplica la coincidencia con el nombre
MENTION_WEIGHT = 0.5      # bono si la consulta nombra el documento
EXPANSION_WEIGHT = 0.5    # peso de terminos que vienen de expansiones

_SENTENCE = re.compile(r'(?<=[.;:?!])\s+(?=[A-ZÁÉÍÓÚÑ¿¡0-9IVX])|\s+(?=Art[ií]culo\s+\d)')


# ----------------------------------------------------------------- terminos

def _plain(text):
    text = unicodedata.normalize('NFKD', (text or '').lower())
    return ''.join(c for c in text if not unicodedata.combining(c))


def tokens(text):
    """Terminos en orden, con raices ligeras para plurales y flexiones."""
    words = re.findall(r'[a-z]{3,}', _plain(text).replace('citibanamex', 'banamex'))
    return [('presentar' if w.startswith('presenta') else w.rstrip('s')[:6]) for w in words if w not in STOP]


def terms(text):
    return set(tokens(text))


# ----------------------------------------------------------------- fragmentos

def _split_passages(text):
    """Agrupa oraciones en pasajes de ~CHUNK_CHARS; corta antes de cada 'Articulo N'."""
    text = re.sub(r'\s+', ' ', text or '').strip()
    if not text:
        return []
    passages, current = [], ''
    for sentence in _SENTENCE.split(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        while len(sentence) > CHUNK_MAX_CHARS:
            cut = sentence.rfind(' ', 0, CHUNK_MAX_CHARS)
            cut = cut if cut > CHUNK_CHARS // 2 else CHUNK_MAX_CHARS
            if current:
                passages.append(current)
                current = ''
            passages.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        starts_article = re.match(r'Art[ií]culo\s+\d', sentence) is not None
        if current and (len(current) + len(sentence) + 1 > CHUNK_CHARS
                        or (starts_article and len(current) >= CHUNK_CHARS // 3)):
            passages.append(current)
            current = sentence
        else:
            current = f'{current} {sentence}'.strip()
    if current:
        passages.append(current)
    return passages


def _read_pages(path):
    if path.suffix.lower() == '.pdf':
        from pypdf import PdfReader
        return [page.extract_text() or '' for page in PdfReader(path).pages]
    return [path.read_text(encoding='utf-8')]


def _own_chunks(path):
    return [
        {'source': path.name, 'page': page, 'text': passage}
        for page, text in enumerate(_read_pages(path), 1)
        for passage in _split_passages(text)
    ]


def _semantic_chunks(path, semantic_cache):
    """Fragmentos de upload_files.py para este archivo si su contenido no cambio."""
    if not semantic_cache:
        return None
    prefix = f'{path.name}|'
    keys = [k for k in semantic_cache if unicodedata.normalize('NFC', k).startswith(unicodedata.normalize('NFC', prefix))]
    if not keys:
        return None
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    for key in keys:
        if key.split('|')[1:2] != [digest]:
            continue
        chunks = []
        for item in semantic_cache[key]:
            metadata = item.get('metadata') or {}
            text = re.sub(r'\s+', ' ', str(item.get('page_content') or '')).strip()
            if text:
                chunks.append({
                    'source': metadata.get('source') or path.name,
                    # Los .txt no tienen paginas; se reportan como pagina 1
                    # igual que el respaldo local anterior.
                    'page': metadata.get('page') or 1,
                    'row': metadata.get('row'),
                    'text': text,
                })
        return chunks
    return None


def _cache_path():
    value = os.getenv('RAG_LOCAL_INDEX_CACHE', 'proyecto/data/rag_local_index.json').strip()
    if value in {'', '0', 'false', 'False'}:
        return None
    path = Path(value)
    return path if path.is_absolute() else REPO / path


def _signature(path):
    stat = path.stat()
    return f'{stat.st_size}:{stat.st_mtime_ns}'


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    """Escritura atomica y best-effort: si no se puede escribir, se sigue sin cache."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, path)
    except OSError:
        pass


def _files(root):
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.suffix.lower() in EXTENSIONS and p.is_file())


def _folder_state(root):
    files = _files(root)
    semantic = root / SEMANTIC_CACHE_NAME
    marks = [(p.name, _signature(p)) for p in files]
    if semantic.exists():
        marks.append((SEMANTIC_CACHE_NAME, _signature(semantic)))
    return tuple(marks)


@lru_cache(maxsize=4)
def _index(root_str, state):
    """Fragmentos + estadisticas BM25. `state` invalida la cache si algo cambia."""
    root = Path(root_str)
    cache_file = _cache_path()
    stored = (_read_json(cache_file) if cache_file else None) or {}
    stored_files = stored.get('files', {}) if stored.get('version') == INDEX_VERSION else {}
    semantic_cache = _read_json(root / SEMANTIC_CACHE_NAME) or {}

    semantic_file = root / SEMANTIC_CACHE_NAME
    origin = f'semantico:{_signature(semantic_file)}' if semantic_cache else 'propio'
    files, changed = {}, False
    for path in _files(root):
        signature = _signature(path)
        entry = stored_files.get(path.name)
        if entry and entry.get('signature') == signature and entry.get('origin') == origin:
            files[path.name] = entry
            continue
        try:
            chunks = _semantic_chunks(path, semantic_cache)
            used = 'semantico'
            if chunks is None:
                chunks, used = _own_chunks(path), 'propio'
        except Exception:  # noqa: BLE001 - un archivo ilegible no tumba el corpus
            continue
        for chunk in chunks:
            chunk['tokens'] = ' '.join(tokens(chunk['text']))
        files[path.name] = {'signature': signature, 'origin': origin, 'used': used, 'chunks': chunks}
        changed = True

    if cache_file and (changed or set(files) != set(stored_files)):
        _write_json(cache_file, {'version': INDEX_VERSION, 'files': files})

    chunks = [chunk for entry in files.values() for chunk in entry['chunks']]
    frequencies = [Counter(chunk['tokens'].split()) for chunk in chunks]
    lengths = [sum(f.values()) for f in frequencies]
    document_frequency = Counter(term for f in frequencies for term in f)
    titles = {name: terms(Path(name).stem) for name in files}
    return {
        'chunks': chunks,
        'tf': frequencies,
        'len': lengths,
        'avgdl': (sum(lengths) / len(lengths)) if lengths else 0.0,
        'df': document_frequency,
        'titles': titles,
        'sources': sorted({chunk['source'] for chunk in chunks} | set(files)),
    }


def _load(root=None):
    root = Path(root or ROOT)
    return _index(str(root), _folder_state(root))


def available_sources(root=None):
    """Nombres de archivo del corpus local (para detectar documentos mencionados)."""
    try:
        return _load(root)['sources']
    except Exception:  # noqa: BLE001
        return []


# ----------------------------------------------------------------- consulta

def _query_weights(question):
    weights = Counter()
    for term in tokens(question):
        weights[term] = 1.0
    extra = ' '.join(v for w, v in EXPANSIONS.items() if w in _plain(question))
    extra += ' ' + ' '.join(siglas(question).values())
    for term in tokens(extra):
        weights[term] = max(weights[term], EXPANSION_WEIGHT)
    return weights


def retrieve(question, k=3):
    index = _load()
    chunks = index['chunks']
    if not chunks:
        return []
    weights = _query_weights(question)
    if not weights:
        return []
    total = len(chunks)
    idf = {t: math.log(1 + (total - index['df'][t] + 0.5) / (index['df'][t] + 0.5)) for t in weights}
    mentioned = set(fuentes_mencionadas(question, index['sources']))
    title_cov = {
        name: len(set(weights) & title) / max(1, len(title))
        for name, title in index['titles'].items()
    }

    ranked = []
    for i, chunk in enumerate(chunks):
        tf, length = index['tf'][i], index['len'][i]
        score = 0.0
        for term, weight in weights.items():
            f = tf.get(term)
            if not f:
                continue
            norm = BM25_K1 * (1 - BM25_B + BM25_B * length / (index['avgdl'] or 1))
            score += weight * idf[term] * f * (BM25_K1 + 1) / (f + norm)
        if score <= 0:
            continue
        # Nombre del archivo y mencion explicita: multiplican, nunca crean
        # relevancia en un pasaje que no comparte terminos con la consulta.
        score *= 1 + TITLE_WEIGHT * title_cov.get(chunk['source'], 0.0)
        if chunk['source'] in mentioned:
            score *= 1 + MENTION_WEIGHT
        ranked.append((score, i))
    ranked.sort(key=lambda r: r[0], reverse=True)
    # Pasajes literales y ubicaciones reales; el llamador no genera articulos.
    return [
        {
            'source': chunks[i]['source'],
            'page': chunks[i].get('page'),
            'row': chunks[i].get('row'),
            'text': chunks[i]['text'],
            'score': round(score, 4),
        }
        for score, i in ranked[:k]
    ]
