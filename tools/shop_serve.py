#!/usr/bin/env python3
"""shop-serve: serve as lojas do Kefir Hub direto do PC, pela rede de casa, sem GitHub.

    shop-serve [--porta 8787] [--atualizar]

Serve ~/switch-store/lojas/: cada loja é uma pasta (repo.json, packages/, zips/) e fica em
http://<ip-do-pc>:<porta>/<nome-da-loja>. Normalmente quem chama é o shop-install / shop-on, que
deixam o servidor rodando escondido e subindo junto com o Windows.

--atualizar: ao subir, e depois a cada 24 h, regenera cada loja a partir do catálogo de origem
(lojas/catalogos.json). Só baixa apps que mudaram de versão.

O repo.json é servido sem o campo "download", para o Kefir Hub baixar os zips deste servidor.
"""
import argparse
import functools
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.realpath(os.path.join(HERE, "..", "lojas"))
CATALOGS = os.path.join(ROOT, "catalogos.json")
PORT = 8787


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.0.1", 9))  # não envia nada: só escolhe a interface da rede local
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def load_catalogs():
    try:
        with open(CATALOGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def refresh_all():
    for slug, cfg in load_catalogs().items():
        cmd = [sys.executable, os.path.join(HERE, "oqb_to_kefir.py"), cfg["url"], "--saida", os.path.join(ROOT, slug)]
        if cfg.get("sem_filtro"):
            cmd.append("--sem-filtro")
        log(f"atualizando {slug} ...")
        r = subprocess.run(cmd, capture_output=True, text=True)
        last = (r.stdout.strip().splitlines() or ["(sem saída)"])[-1]
        log(f"{slug}: {last}" + (f" | erro: {r.stderr.strip()[-300:]}" if r.returncode else ""))


def refresher():
    while True:
        try:
            refresh_all()
        except Exception as e:  # o servidor continua mesmo se a atualização falhar
            log(f"atualização falhou: {e}")
        time.sleep(24 * 3600)


class StoreHandler(http.server.SimpleHTTPRequestHandler):
    def _is_repo(self):
        return self.path.split("?", 1)[0].rstrip("/").endswith("/repo.json")

    def do_GET(self):
        return self.send_repo() if self._is_repo() else super().do_GET()

    def do_HEAD(self):
        return self.send_repo(body=False) if self._is_repo() else super().do_HEAD()

    def send_repo(self, body=True):
        path = self.translate_path(self.path.split("?", 1)[0])
        try:
            with open(path, encoding="utf-8") as f:
                repo = json.load(f)
        except OSError:
            self.send_error(404)
            return
        except ValueError as e:
            self.send_error(500, f"repo.json ilegível: {e}")
            return
        for p in repo.get("packages", []):
            p.pop("download", None)  # baixa de <loja>/zips deste servidor
        data = json.dumps(repo, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if body:
            self.wfile.write(data)

    def log_message(self, fmt, *args):
        log(f"{self.client_address[0]} {fmt % args}")


def main():
    ap = argparse.ArgumentParser(prog="shop-serve", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--porta", type=int, default=PORT)
    ap.add_argument("--atualizar", action="store_true", help="regenera as lojas ao subir e a cada 24 h")
    args = ap.parse_args()

    os.makedirs(ROOT, exist_ok=True)
    handler = functools.partial(StoreHandler, directory=ROOT)
    try:
        server = http.server.ThreadingHTTPServer(("0.0.0.0", args.porta), handler)
    except OSError as e:
        sys.exit(f"erro: a porta {args.porta} já está em uso ({e}). Já há um shop-serve rodando? Veja shop-status.")
    lojas = sorted(load_catalogs()) or sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, "repo.json")))
    log(f"servindo {ROOT} em http://{lan_ip()}:{args.porta}/ ({len(lojas)} loja(s): {', '.join(lojas) or 'nenhuma'})")
    if args.atualizar:
        threading.Thread(target=refresher, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("parado")
    return 0


if __name__ == "__main__":
    sys.exit(main())
