"""Thin workbench adapter for the shared Search/Fetch service."""
from pathlib import Path

from ..websearch import SearchConflict, WebSearchService


def page(handler):
    html = Path(__file__).with_name('static').joinpath('websearch.html').read_text(encoding='utf-8')
    handler._send(200, html.replace('__FINRISK_TOKEN__', handler.app.token).encode('utf-8'),
                  'text/html; charset=utf-8')


def get(handler, path):
    service = WebSearchService(handler.app.db)
    if path == '/api/websearch/status':
        return handler._json(200, service.client.status())
    return handler._json(200, {'records': service.history(handler._query().get('task_id') or None)})


def post(handler, path, body):
    service = WebSearchService(handler.app.db)
    try:
        value = service.execute(path.rsplit('/', 1)[-1], body)
    except SearchConflict as exc:
        return handler._json(409, {'status': 'conflict', 'message': str(exc)})
    handler._json(200, value)
