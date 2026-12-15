#!/usr/bin/env python3
"""shop-install: adiciona uma loja do Kefir Hub no Switch conectado por MTP.

    shop-install <link>            adiciona a loja (link do GitHub ou endereço da loja)
    shop-install --remove <link>   tira a loja
    shop-install --list            mostra as lojas que estão no Switch
    shop-install --dry-run <link>  só mostra o que faria

Links aceitos:
    https://github.com/<dono>/<repo>                     (acha a branch padrão e onde está o repo.json)
    https://github.com/<dono>/<repo>/tree/<branch>/<pasta>
    https://raw.githubusercontent.com/<dono>/<repo>/<branch>/<pasta>[/repo.json]
    qualquer https://... que sirva <endereço>/repo.json

O Switch precisa estar com o MTP aberto (no Kefir Hub) e ligado no PC por cabo.
A loja vai para /config/kefir/appstore_sources.txt, uma por linha, sem apagar as outras.
Roda no WSL e fala com o Windows (Shell.Application) por powershell.exe.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

SOURCES_DIR = ["config", "kefir"]
SOURCES_FILE = "appstore_sources.txt"
WIN_WORK = "/mnt/c/Users/Public/shop-install"  # pasta de troca entre WSL e Windows
UA = {"User-Agent": "shop-install"}


# ------------------------------------------------------------------ link -> endereço da loja

def http_get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def gh_api(path):
    return json.loads(http_get("https://api.github.com/" + path))


def is_store(base):
    """True se <base>/repo.json existe e tem uma lista de pacotes."""
    try:
        data = json.loads(http_get(base + "/repo.json"))
    except (urllib.error.URLError, ValueError, OSError):
        return False
    return isinstance(data, dict) and isinstance(data.get("packages"), list)


def resolve_store(link):
    """Devolve (endereço da loja, quantos apps). Erro claro se o link não levar a uma loja."""
    link = link.strip().rstrip("/")
    link = re.sub(r"\.git$", "", link)
    link = re.sub(r"/repo\.json$", "", link)

    m = re.match(r"^https://github\.com/([^/]+)/([^/]+)(?:/tree/([^/]+)(?:/(.*))?)?$", link)
    if m:
        owner, repo, branch, path = m.groups()
        if not branch:
            branch = gh_api(f"repos/{owner}/{repo}")["default_branch"]
        raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}"
        if path:
            candidates = [f"{raw}/{path}"]
        else:
            # procura o repo.json: raiz, store/, e depois qualquer pasta do repositório
            candidates = [raw, f"{raw}/store"]
            try:
                tree = gh_api(f"repos/{owner}/{repo}/git/trees/{branch}?recursive=1")["tree"]
                for t in tree:
                    if t["path"].endswith("repo.json") and t["path"] not in ("repo.json", "store/repo.json"):
                        candidates.append(f"{raw}/{t['path'][:-len('/repo.json')]}")
            except Exception:
                pass
        for c in candidates:
            if is_store(c):
                return c, len(json.loads(http_get(c + "/repo.json"))["packages"])
        sys.exit(f"erro: não achei um repo.json de loja em {link} (procurei em: {', '.join(candidates)})")

    if not re.match(r"^https?://", link):
        sys.exit("erro: o link precisa começar com http:// ou https://")
    if not is_store(link):
        sys.exit(f"erro: {link}/repo.json não existe ou não é uma loja (precisa ter \"packages\")")
    return link, len(json.loads(http_get(link + "/repo.json"))["packages"])


# ------------------------------------------------------------------ MTP via PowerShell

PS_COMMON = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$sh = New-Object -ComObject Shell.Application
$dev = $sh.NameSpace(17).Items() | Where-Object { $_.Path -like '*vid_057e*' } | Select-Object -First 1
if (-not $dev) { Write-Output 'ERRO: Switch não encontrado. Abra o MTP no Kefir Hub e ligue o cabo.'; exit 3 }
$sd = $dev.GetFolder.Items() | Where-Object { $_.Name -match 'SD' } | Select-Object -First 1
if (-not $sd) { Write-Output 'ERRO: o MTP do Switch não mostra o cartão SD.'; exit 3 }
function Child($f, $name) { $f.GetFolder.Items() | Where-Object { $_.Name -eq $name } | Select-Object -First 1 }
$cur = $sd
foreach ($p in @(__DIRS__)) {
  $next = Child $cur $p
  if (-not $next) {
    if ('__MODE__' -eq 'read') { Write-Output 'SEM_ARQUIVO'; exit 0 }
    $cur.GetFolder.NewFolder($p); Start-Sleep -Milliseconds 800; $next = Child $cur $p
    if (-not $next) { Write-Output "ERRO: não consegui criar a pasta $p"; exit 4 }
  }
  $cur = $next
}
$work = '__WORK__'
New-Item -ItemType Directory -Force $work | Out-Null
"""

PS_READ = r"""
$f = Child $cur '__FILE__'
if (-not $f) { Write-Output 'SEM_ARQUIVO'; exit 0 }
$dst = Join-Path $work 'lido'
New-Item -ItemType Directory -Force $dst | Out-Null
Remove-Item (Join-Path $dst '__FILE__') -ErrorAction SilentlyContinue
$sh.NameSpace($dst).CopyHere($f, 0x614)
for ($i = 0; $i -lt 50 -and -not (Test-Path (Join-Path $dst '__FILE__')); $i++) { Start-Sleep -Milliseconds 200 }
Start-Sleep -Milliseconds 300
if (-not (Test-Path (Join-Path $dst '__FILE__'))) { Write-Output 'ERRO: não consegui ler o arquivo do Switch'; exit 5 }
Write-Output 'LIDO'
"""

PS_WRITE = r"""
$old = Child $cur '__FILE__'
if ($old) {
  $old.InvokeVerb('delete')
  for ($i = 0; $i -lt 50 -and (Child $cur '__FILE__'); $i++) { Start-Sleep -Milliseconds 200 }
}
$src = Join-Path (Join-Path $work 'novo') '__FILE__'
$cur.GetFolder.CopyHere($src, 0x614)
for ($i = 0; $i -lt 50 -and -not (Child $cur '__FILE__'); $i++) { Start-Sleep -Milliseconds 200 }
if (-not (Child $cur '__FILE__')) { Write-Output 'ERRO: o arquivo não apareceu no Switch'; exit 6 }
Write-Output 'GRAVADO'
"""


def win_path(p):
    return subprocess.run(["wslpath", "-w", p], capture_output=True, text=True, check=True).stdout.strip()


def run_ps(body, mode):
    os.makedirs(WIN_WORK, exist_ok=True)
    script = (PS_COMMON + body) \
        .replace("__DIRS__", ",".join(f"'{d}'" for d in SOURCES_DIR)) \
        .replace("__FILE__", SOURCES_FILE) \
        .replace("__WORK__", win_path(WIN_WORK)) \
        .replace("__MODE__", mode)
    ps_file = os.path.join(WIN_WORK, f"{mode}.ps1")
    with open(ps_file, "w", encoding="utf-8-sig") as f:  # BOM: o PowerShell 5 lê acentos certo
        f.write(script)
    r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", win_path(ps_file)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0 or "ERRO:" in out:
        msg = next((l for l in out.splitlines() if "ERRO:" in l), out or f"powershell saiu com {r.returncode}")
        sys.exit(msg.replace("ERRO:", "erro:").strip())
    return out


def read_sources():
    """Linhas atuais do arquivo no Switch ([] se ele não existe)."""
    out = run_ps(PS_READ, "read")
    if "SEM_ARQUIVO" in out:
        return None
    with open(os.path.join(WIN_WORK, "lido", SOURCES_FILE), encoding="utf-8-sig", errors="replace") as f:
        return f.read().splitlines()


def write_sources(lines):
    os.makedirs(os.path.join(WIN_WORK, "novo"), exist_ok=True)
    with open(os.path.join(WIN_WORK, "novo", SOURCES_FILE), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines).rstrip("\n") + "\n")
    run_ps(PS_WRITE, "write")
    # confere lendo de volta
    back = read_sources() or []
    if [l.strip() for l in back] != [l.strip() for l in lines]:
        sys.exit("erro: o arquivo gravado no Switch não confere com o esperado; rode shop-install --list")


def store_lines(lines):
    return [l.split("#", 1)[0].strip().rstrip("/") for l in lines if l.split("#", 1)[0].strip()]


# ------------------------------------------------------------------ principal

def main():
    ap = argparse.ArgumentParser(prog="shop-install", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("link", nargs="?", help="link da loja no GitHub ou endereço da loja")
    ap.add_argument("--remove", action="store_true", help="tira a loja do Switch")
    ap.add_argument("--list", action="store_true", help="lista as lojas que estão no Switch")
    ap.add_argument("--dry-run", action="store_true", help="só mostra o que faria, sem gravar no Switch")
    args = ap.parse_args()

    if args.list:
        lines = read_sources()
        if lines is None:
            print(f"O Switch não tem /{'/'.join(SOURCES_DIR)}/{SOURCES_FILE}: só a loja padrão do Kefir Hub.")
        else:
            stores = store_lines(lines)
            print(f"{len(stores)} loja(s) extra no Switch:" if stores else "Nenhuma loja extra no Switch.")
            for s in stores:
                print("  " + s)
        return 0
    if not args.link:
        ap.error("informe o link da loja (ou use --list)")

    if args.remove:
        target = args.link.strip().rstrip("/")
        target = re.sub(r"/repo\.json$", "", target)
        if target.startswith("https://github.com/"):
            target, _ = resolve_store(target)
    else:
        target, count = resolve_store(args.link)
        print(f"Loja encontrada: {target} ({count} apps)")

    try:
        lines = read_sources()
    except SystemExit as e:
        if not args.dry_run:
            raise
        print(f"[dry-run] não li o Switch ({e}); considerando o arquivo vazio")
        lines = None
    existing = lines or []
    have = store_lines(existing)

    if args.remove:
        if target not in have:
            print("Essa loja não está no Switch. Nada a fazer.")
            return 0
        new = [l for l in existing if l.split("#", 1)[0].strip().rstrip("/") != target]
        action = "tirar"
    else:
        if target in have:
            print("Essa loja já está no Switch. Nada a fazer.")
            return 0
        new = list(existing) if existing else ["# Lojas extras do Kefir Hub, uma por linha (shop-install)"]
        new.append(target)
        action = "adicionar"

    if args.dry_run:
        print(f"[dry-run] iria {action} a loja. Arquivo ficaria:")
        print("\n".join("  " + l for l in new))
        return 0

    write_sources(new)
    if args.remove:
        print("Loja tirada do Switch.")
    else:
        print(f"Loja adicionada em /{'/'.join(SOURCES_DIR)}/{SOURCES_FILE}.")
        print("No Switch: feche e abra o Kefir Hub, depois Tools → Software → Homebrew App Store.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
