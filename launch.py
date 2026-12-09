"""Run the packaged demo on a local port and serve its report from the same origin."""
import argparse
import os
from pathlib import Path
import sys
import threading
from urllib.parse import parse_qs, unquote, urlsplit
import webbrowser


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.environ['TEA_DB'] = str(ROOT / 'session' / 'demo.sqlite3')
os.environ['TEA_AGENT_MODEL_ENABLED'] = 'false'
os.environ.pop('DASHSCOPE_API_KEY', None)
for name in ('LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY'):
    os.environ.pop(name, None)

from backend import server, wind_daily
from opening import seed_opening


class DeliveryHandler(server.Handler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == '/demo/index.html':
            view = 'wind' if parse_qs(url.query).get('view') == ['wind'] else 'board'
            self.send_response(302)
            self.send_header('Location', '/?view=' + view)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        super().do_GET()

    def translate_path(self, path):
        name = unquote(urlsplit(path).path)
        if name == '/product.html':
            return str(ROOT / '产品说明文档.html')
        if name == '/代码库.zip':
            return str(ROOT / '代码库.zip')
        return super().translate_path(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    first_open = not Path(os.environ['TEA_DB']).exists()
    server.init()
    server.install_skills()
    server.knowledge_base.validate()
    seed_opening(ROOT / 'opening_wind.json', first_open=first_open)
    # Public source search uses the shipped edition and locally indexed articles.
    wind_daily._public_lookup = lambda _query: ([], 'sources_only', None)
    stop = threading.Event()
    with server.ThreadingHTTPServer(('127.0.0.1', 0), DeliveryHandler) as httpd:
        threading.Thread(target=server.scheduler, args=(stop,), daemon=True).start()
        report_url = f'http://127.0.0.1:{httpd.server_port}/product.html'
        print(f'Demo ready: {report_url}', flush=True)
        if not args.no_browser:
            webbrowser.open(report_url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == '__main__':
    main()
