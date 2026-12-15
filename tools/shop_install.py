#!/usr/bin/env python3
"""shop-install: coloca uma loja no Kefir Hub do Switch conectado por MTP.

    shop-install <link>               adiciona a loja
    shop-install <link> --sem-filtro  catálogo convertido sem o filter.yaml
    shop-install --remove <link>      tira a loja
    shop-install --list               mostra as lojas que estão no Switch
    shop-install --dry-run <link>     só mostra o que faria

O link pode ser:
  * um CATÁLOGO no formato AIO/OQB (nx-links.json), ou o repositório do GitHub que tem um:
    ele é convertido e filtrado numa loja local (~/switch-store/lojas/<nome>), servida pelo PC
    (shop-serve, liga sozinho e sobe com o Windows; desligar: shop-off) e o Switch recebe
    http://<ip-atual-do-pc>:8787/<nome>. Se o IP mudou, o endereço antigo é trocado.
    O servidor reatualiza a loja a partir do catálogo ao subir e a cada 24 h.
  * uma LOJA pronta (com repo.json): https://github.com/<dono>/<repo>[/tree/<branch>/<pasta>],
    https://raw.githubusercontent.com/... ou qualquer https://... que sirva <endereço>/repo.json.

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


# ------------------------------------------------------------------ progresso

import time as _time

_T0 = _time.time()
_STEP = {"n": 0, "total": 0, "t": _T0}


def steps(total):
    _STEP.update(n=0, total=total, t=_time.time())


def step(msg):
    now = _time.time()
    if _STEP["n"]:
        print(f"      ({now - _STEP['t']:.1f} s)", flush=True)
    _STEP["n"] += 1
    _STEP["t"] = now
    print(f"[{_STEP['n']}/{_STEP['total']}] {msg}", flush=True)


def note(msg):
    print(f"      {msg}", flush=True)


def finish(msg):
    now = _time.time()
    if _STEP["n"]:
        print(f"      ({now - _STEP['t']:.1f} s)", flush=True)
    print(f"✔ {msg}  [total {now - _T0:.1f} s]", flush=True)


# ------------------------------------------------------------------ link -> endereço da loja

def http_get(url):
    req = urllib.request.Request(url, headers=UA)
    if "api.github.com" in url:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        from oqb_to_kefir import github_token  # login do gh: sem ele a API só deixa 60 consultas/hora
        if github_token():
            req.add_header("Authorization", f"Bearer {github_token()}")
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


def is_catalog(data):
    """Catálogo AIO/OQB: seções apps* com nome -> link."""
    return isinstance(data, dict) and any(
        k.startswith("apps") and isinstance(v, dict) and any(isinstance(x, str) and x.startswith("http") for x in v.values())
        for k, v in data.items())


def fetch_json(url):
    try:
        return json.loads(http_get(url))
    except (urllib.error.URLError, ValueError, OSError):
        return None


def to_raw(link):
    m = re.match(r"^https://github\.com/([^/]+)/([^/]+)/(?:blob|raw)/([^/]+)/(.+)$", link)
    return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{m.group(3)}/{m.group(4)}" if m else link


def find_catalog(link):
    """URL (ou caminho local) de um catálogo AIO/OQB a partir do link: .json direto, arquivo no PC ou repositório do GitHub."""
    local = os.path.expanduser(link[7:] if link.startswith("file://") else link)
    if os.path.isfile(local):
        try:
            with open(local, encoding="utf-8") as f:
                return os.path.abspath(local) if is_catalog(json.load(f)) else None
        except (OSError, ValueError):
            return None
    link = to_raw(link.strip().rstrip("/"))
    if link.endswith(".json"):
        return link if is_catalog(fetch_json(link)) else None
    m = re.match(r"^https://github\.com/([^/]+)/([^/]+?)(?:\.git)?(?:/tree/([^/]+))?$", link)
    if not m:
        return None
    owner, repo, branch = m.groups()
    try:
        branch = branch or gh_api(f"repos/{owner}/{repo}")["default_branch"]
        tree = gh_api(f"repos/{owner}/{repo}/git/trees/{branch}?recursive=1")["tree"]
    except Exception:
        return None
    jsons = [t["path"] for t in tree if t["path"].endswith(".json") and not t["path"].endswith("repo.json")]
    jsons.sort(key=lambda p: (os.path.basename(p) != "nx-links.json", p.count("/"), p))
    for path in jsons[:15]:
        url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
        if is_catalog(fetch_json(url)):
            return url
    return None


def catalog_slug(url):
    if url.startswith("/"):  # catálogo local: nome do arquivo
        return re.sub(r"[^a-z0-9]+", "-", ("local-" + os.path.basename(url).rsplit(".json", 1)[0]).lower()).strip("-")
    m = re.match(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/", url)
    base = f"{m.group(1)}-{m.group(2)}" if m else re.sub(r"^https?://", "", url).rsplit(".json", 1)[0]
    return re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")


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
        sys.exit("erro: o link precisa começar com http:// ou https://, ou ser um arquivo .json de catálogo no PC")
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
    note("lendo o cartão pelo MTP ...")
    out = run_ps(PS_READ, "read")
    if "SEM_ARQUIVO" in out:
        return None
    with open(os.path.join(WIN_WORK, "lido", SOURCES_FILE), encoding="utf-8-sig", errors="replace") as f:
        return f.read().splitlines()


def write_sources(lines):
    os.makedirs(os.path.join(WIN_WORK, "novo"), exist_ok=True)
    with open(os.path.join(WIN_WORK, "novo", SOURCES_FILE), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines).rstrip("\n") + "\n")
    note("gravando ...")
    run_ps(PS_WRITE, "write")
    note("conferindo ...")
    back = read_sources() or []
    if [l.strip() for l in back] != [l.strip() for l in lines]:
        sys.exit("erro: o arquivo gravado no Switch não confere com o esperado; rode shop-install --list")


def store_lines(lines):
    return [l.split("#", 1)[0].strip().rstrip("/") for l in lines if l.split("#", 1)[0].strip()]


# ------------------------------------------------------------------ loja local (catálogo)

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import shop_ctl as ctl  # noqa: E402
from shop_serve import load_catalogs  # noqa: E402
ctl.load_catalogs = load_catalogs


def save_catalogs(cats):
    os.makedirs(ctl.ROOT, exist_ok=True)
    with open(ctl.CATALOGS, "w", encoding="utf-8") as f:
        json.dump(cats, f, ensure_ascii=False, indent=1)


FRESH_HOURS = 6  # loja convertida há menos que isso não é refeita (o servidor reatualiza sozinho)


def build_local_store(catalog, slug, sem_filtro, link, force=False):
    out = os.path.join(ctl.ROOT, slug)
    repo = os.path.join(out, "repo.json")
    cats = load_catalogs()
    prev = cats.get(slug, {})
    same_filter = bool(prev.get("sem_filtro")) == bool(sem_filtro)
    if not force and same_filter and os.path.exists(repo):
        age = _time.time() - os.path.getmtime(repo)
        if age < FRESH_HOURS * 3600:
            note(f"atualizada há {int(age // 60)} min; pulando (force com --atualizar)")
            cats[slug] = dict(prev, url=catalog, sem_filtro=bool(sem_filtro), link=link)
            save_catalogs(cats)
            return
    cmd = [sys.executable, "-u", os.path.join(os.path.dirname(os.path.realpath(__file__)), "oqb_to_kefir.py"),
           catalog, "--saida", out]
    if sem_filtro:
        cmd.append("--sem-filtro")
    note(f"em {out} (só baixa o que mudou)")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    tail = []
    for line in proc.stdout:
        line = line.rstrip()
        tail = (tail + [line])[-20:]
        if line.startswith("  [") or line.startswith("== ") or "apps ->" in line:
            # progresso de cada app em uma linha só, sobrescrita; o resto normal
            if line.startswith("  [") and sys.stdout.isatty():
                print("\r\033[K      " + line.strip()[:100], end="", flush=True)
            else:
                if sys.stdout.isatty():
                    print("\r\033[K", end="")
                print("      " + line.strip(), flush=True)
    err = proc.stderr.read()
    proc.wait()
    if proc.returncode != 0 or not os.path.exists(repo):
        sys.exit("erro na conversão:\n" + (err.strip()[-1500:] or "\n".join(tail)))
    cats = load_catalogs()
    cats[slug] = {"url": catalog, "sem_filtro": bool(sem_filtro), "link": link}
    save_catalogs(cats)


# ------------------------------------------------------------------ principal

def main():
    ap = argparse.ArgumentParser(prog="shop-install", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("link", nargs="?", help="link da loja no GitHub ou endereço da loja")
    ap.add_argument("--remove", action="store_true", help="tira a loja do Switch")
    ap.add_argument("--list", action="store_true", help="lista as lojas que estão no Switch")
    ap.add_argument("--dry-run", action="store_true", help="só mostra o que faria, sem gravar no Switch")
    ap.add_argument("--sem-filtro", action="store_true", help="catálogo: converte sem o filter.yaml")
    ap.add_argument("--atualizar", action="store_true", help="catálogo: reconverte mesmo se foi atualizado há pouco")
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

    link = args.link.strip().rstrip("/")
    known = {c.get("link"): c["url"] for c in load_catalogs().values() if c.get("link")}
    known.update({c["url"]: c["url"] for c in load_catalogs().values()})
    steps(4 if not args.remove else 2)
    if link in known:
        step("Catálogo já conhecido")
        catalog = known[link]
        note(catalog)
    else:
        step("Procurando a loja ou o catálogo no link ...")
        catalog = find_catalog(link) if (os.path.exists(os.path.expanduser(link)) or link.startswith("file://")) \
            else (None if is_store(re.sub(r"/repo\.json$", "", link)) else find_catalog(link))
        if not catalog:
            steps(2)
            _STEP["n"] = 1
    local_suffix = None  # catálogo: linhas que terminam em :8787/<nome> são desta loja, com qualquer IP
    if catalog:
        slug = catalog_slug(catalog)
        local_suffix = f":{ctl.PORT}/{slug}"
        target = f"http://{ctl.lan_ip()}:{ctl.PORT}/{slug}"
        if args.remove:
            cats = ctl.load_catalogs() if hasattr(ctl, "load_catalogs") else {}
            if cats.pop(slug, None) is not None:
                save_catalogs(cats)
                print(f"Catálogo {slug} tirado do servidor (os arquivos ficam em {os.path.join(ctl.ROOT, slug)}).")
        else:
            if link not in known:
                note(f"catálogo: {catalog}")
            if args.dry_run:
                note(f"[dry-run] iria converter em {os.path.join(ctl.ROOT, slug)}, ligar o servidor e usar {target}")
            else:
                step("Atualizando a loja local ...")
                build_local_store(catalog, slug, args.sem_filtro, link, force=args.atualizar)
                step("Ligando o servidor ...")
                if not ctl.start():
                    sys.exit(f"erro: o servidor não respondeu; veja {ctl.LOG}")
                if not is_store(target):
                    sys.exit(f"erro: o servidor está no ar mas {target}/repo.json não responde")
                note(f"loja em {target}")
    elif args.remove:
        target = args.link.strip().rstrip("/")
        target = re.sub(r"/repo\.json$", "", target)
        if target.startswith("https://github.com/"):
            target, _ = resolve_store(target)
    else:
        target, count = resolve_store(args.link)
        note(f"loja pronta: {target} ({count} apps)")

    step("Switch: cadastrando a loja ...")
    try:
        lines = read_sources()
    except SystemExit as e:
        if not args.dry_run:
            raise
        print(f"[dry-run] não li o Switch ({e}); considerando o arquivo vazio")
        lines = None
    existing = lines or []
    have = store_lines(existing)

    def same_store(line):
        url = line.split("#", 1)[0].strip().rstrip("/")
        return url == target or (local_suffix is not None and url.endswith(local_suffix))

    if args.remove:
        if not any(same_store(l) for l in existing):
            print("Essa loja não está no Switch. Nada a fazer.")
            return 0
        new = [l for l in existing if not same_store(l)]
        action = "tirar"
    else:
        if target in have:
            finish("A loja já está no Switch com o endereço atual. Nada a mudar no cartão.")
            return 0
        old = [l.strip() for l in existing if same_store(l)]
        if old:
            print("Endereço antigo desta loja será trocado: " + ", ".join(old))
        new = [l for l in existing if not same_store(l)] if existing else \
            ["# Lojas extras do Kefir Hub, uma por linha (shop-install)"]
        new.append(target)
        action = "adicionar"

    if args.dry_run:
        print(f"[dry-run] iria {action} a loja. Arquivo ficaria:")
        print("\n".join("  " + l for l in new))
        return 0

    write_sources(new)
    if args.remove:
        finish("Loja tirada do Switch.")
    else:
        finish(f"Loja cadastrada em /{'/'.join(SOURCES_DIR)}/{SOURCES_FILE}.")
        print("  No Switch: feche e abra o Kefir Hub → Tools → Software → Homebrew App Store.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
