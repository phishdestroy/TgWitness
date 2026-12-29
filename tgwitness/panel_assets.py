import base64
import hashlib
import html
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from starlette.responses import HTMLResponse
from starlette.staticfiles import StaticFiles


POLICY = ("default-src 'self'; script-src 'self'{script_hash}; style-src 'self'; "
          "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
          "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
REFERENCE = re.compile(r'''["']([^"'\s<>]+\.js(?:\?[^"'\s<>]*)?)["']''')
TAG = re.compile(r'<(?:script|link)\b[^>]*>', re.I)
URL = re.compile(r'''\b(?:src|href)=["']([^"']+)["']''', re.I)
REVALIDATED = ('.js', '.css', '.svg')
KEPT = 'public, max-age=31536000, immutable'


def integrity(data):
    return 'sha384-' + base64.b64encode(hashlib.sha384(data).digest()).decode('ascii')


class PanelFiles(StaticFiles):
    def __init__(self, directory):
        super().__init__(directory=directory, html=True)
        root = Path(directory)
        files = {"/" + file.relative_to(root).as_posix(): file.read_bytes()
                 for file in root.rglob('*') if file.is_file() and file.suffix in ('.js', '.css')}
        hashes = {path: integrity(data) for path, data in files.items()}
        # An address that names the content can be kept by the browser for good; a changed file gets a new address.
        self.versions = {path: hashlib.sha256(data).hexdigest()[:16] for path, data in files.items()}
        kept = {path: path + '?h=' + version for path, version in self.versions.items()}
        document = (root / 'index.html').read_text(encoding='utf-8')
        modules = {path: path for path in hashes if path.endswith('.js')}
        for path, source in [('/index.html', document), *((p, d.decode('utf-8')) for p, d in files.items() if p.endswith('.js'))]:
            for reference in REFERENCE.findall(source):
                resolved = urljoin(path, reference)
                parts = urlsplit(resolved)
                if not parts.netloc and not parts.scheme and parts.path in hashes:
                    modules[resolved] = parts.path
        metadata = json.dumps({'imports': {address: kept[path] for address, path in modules.items()},
                               'integrity': {kept[path]: hashes[path] for path in modules.values()}}, separators=(',', ':'), sort_keys=True).replace('<', '\\u003c')
        metadata_hash = integrity(metadata.encode())

        def decorate(match):
            tag = match.group()
            reference = URL.search(tag)
            if not reference:
                return tag
            path = urlsplit(html.unescape(reference[1])).path
            if path not in hashes:
                return tag
            start, end = reference.span(1)
            return tag[:start] + kept[path] + tag[end:-1] + ' integrity="' + hashes[path] + '" crossorigin="anonymous">'

        self.document = TAG.sub(decorate, document).replace('<script', '<script type="importmap">' + metadata + '</script><script', 1)
        self.policy = POLICY.format(script_hash=" '" + metadata_hash + "'")
        self.showcase_documents = {name: TAG.sub(decorate, (root / name).read_text(encoding='utf-8'))
                                   for name in ('showcase.html', 'showcase-manage.html', 'watch.html')}

    async def get_response(self, path, scope):
        if path in self.showcase_documents and scope['method'] in ('GET', 'HEAD'):
            response = HTMLResponse(self.showcase_documents[path], headers={
                'Content-Security-Policy': POLICY.format(script_hash=''), 'Cache-Control': 'no-store'})
            if scope['method'] == 'HEAD':
                response.body = b''
            return response
        if path in ('.', '', 'index.html') and scope['method'] in ('GET', 'HEAD'):
            response = HTMLResponse(self.document, headers={'Content-Security-Policy': self.policy, 'Cache-Control': 'no-store'})
            if scope['method'] == 'HEAD':
                response.body = b''
            return response
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304) and Path(path).suffix in REVALIDATED:
            version = self.versions.get('/' + Path(path).as_posix())
            asked = parse_qs(scope.get('query_string', b'').decode('latin-1')).get('h')
            response.headers['Cache-Control'] = KEPT if version and asked == [version] else 'no-cache'
        return response
