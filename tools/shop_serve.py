#!/usr/bin/env python3
"""shop-serve: serve a loja do Kefir Hub direto do PC, pela rede de casa, sem GitHub.

    shop-serve [--pasta ~/switch-store/store] [--porta 8787]

O Switch e o PC precisam estar na mesma rede. Enquanto o comando roda, a loja fica em
http://<ip-do-pc>:<porta>; aponte o Switch para ela uma vez com:

    shop-install http://<ip-do-pc>:<porta>

A pasta é a que o oqb-to-kefir gera (repo.json, packages/, zips/). O repo.json é servido sem o
campo "download" (que aponta para o GitHub): assim o Kefir Hub baixa cada app de /zips/<nome>.zip
deste mesmo servidor.
"""
import argparse
import functools
import http.server
import json
import os
import socket
import sys


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.0.1", 9))  # não envia nada: só escolhe a interface da rede local
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class StoreHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?", 1)[0].rstrip("/") == "/repo.json":
            return self.send_repo()
        return super().do_GET()

    def do_HEAD(self):
        if self.path.split("?", 1)[0].rstrip("/") == "/repo.json":
            return self.send_repo(body=False)
        return super().do_HEAD()

    def send_repo(self, body=True):
        try:
            with open(os.path.join(self.directory, "repo.json"), encoding="utf-8") as f:
                repo = json.load(f)
        except (OSError, ValueError) as e:
            self.send_error(500, f"repo.json ilegível: {e}")
            return
        for p in repo.get("packages", []):
            p.pop("download", None)  # baixa de /zips deste servidor, não do GitHub
        data = json.dumps(repo, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if body:
            self.wfile.write(data)

    def log_message(self, fmt, *args):
        sys.stderr.write(f"{self.client_address[0]} {fmt % args}\n")


def main():
    here = os.path.dirname(os.path.realpath(__file__))
    ap = argparse.ArgumentParser(prog="shop-serve", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pasta", default=os.path.join(here, "..", "store"), help="pasta da loja (com repo.json)")
    ap.add_argument("--porta", type=int, default=8787)
    args = ap.parse_args()

    folder = os.path.realpath(args.pasta)
    if not os.path.exists(os.path.join(folder, "repo.json")):
        sys.exit(f"erro: {folder}/repo.json não existe. Gere a loja antes com oqb-to-kefir.")
    if not os.path.isdir(os.path.join(folder, "zips")):
        sys.exit(f"erro: {folder}/zips não existe. Gere a loja antes com oqb-to-kefir.")
    with open(os.path.join(folder, "repo.json"), encoding="utf-8") as f:
        count = len(json.load(f).get("packages", []))

    handler = functools.partial(StoreHandler, directory=folder)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", args.porta), handler)
    url = f"http://{lan_ip()}:{args.porta}"
    print(f"Loja com {count} apps servida de {folder}")
    print(f"Endereço: {url}")
    print(f"Na primeira vez, aponte o Switch para ela:  shop-install {url}")
    print("Ctrl+C para parar.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nparado")
    return 0


if __name__ == "__main__":
    sys.exit(main())
