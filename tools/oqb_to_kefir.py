#!/usr/bin/env python3
"""Converte um catálogo no formato AIO/OQB (nx-links.json) numa loja para o Kefir Hub.

    python3 tools/oqb_to_kefir.py <url-ou-arquivo.json> [--filtro filter.yaml] [--saida store]
                                  [--base-download URL] [--manter-duplicados] [--so-relatorio] [--sem-filtro]

    --filtro: YAML (padrão: filter.yaml ao lado de tools/); sem o arquivo, converte tudo sem filtrar.

O que faz:
  1. lê o catálogo (seções apps_*, com nome -> link direto de download);
  2. tira o que o filtro bloqueia (categorias, donos, nomes) e o que não está no GitHub;
  3. tira o que já existe na loja padrão do Kefir Hub (fortheusers), a não ser com --manter-duplicados;
  4. baixa cada app da release do GitHub, monta o zip no layout do cartão
     (com manifest.install e info.json) e extrai o ícone de dentro do .nro;
  5. escreve <saida>/repo.json, <saida>/packages/<nome>/{icon.png,manifest.install} e <saida>/zips/<nome>.zip.

Os zips ficam fora do git: suba-os como assets de uma release (ver publish.sh). Por isso cada
entrada do repo.json traz "download" = <base-download>/<nome>.zip.

Formato de saída: o do Homebrew App Store, que o Kefir Hub lê de /config/kefir/appstore_sources.txt.
Filtros em filter.yaml (PyYAML); sem o arquivo, nada é filtrado.
Biblioteca padrão + Pillow (ícone JPEG do .nro -> PNG) + PyYAML (só com filtro).
"""
import argparse
import hashlib
import io
import json
import os
import re
import struct
import sys
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime

FORTHEUSERS = "https://switch.cdn.fortheusers.org/repo.json"
SD_ROOTS = ("switch/", "atmosphere/", "config/", "retroarch/", "roms/", "bootloader/")
GH_LINK = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/releases/(?:latest/download|download/([^/]+))/([^/?#]+)$")
UA = {"User-Agent": "switch-store-builder"}


# ---------------------------------------------------------------- rede

_TOKEN = None


def github_token():
    """GITHUB_TOKEN, ou o login do gh se houver: sem token a API do GitHub só deixa 60 consultas por hora."""
    global _TOKEN
    if _TOKEN is None:
        _TOKEN = os.environ.get("GITHUB_TOKEN", "")
        if not _TOKEN:
            import subprocess
            envs = [None]
            personal = os.path.expanduser("~/.config/gh-personal")
            if os.path.isdir(personal):  # rodando escondido (sem o shell do usuário) o gh não acha o login
                envs.append(dict(os.environ, GH_CONFIG_DIR=personal))
            for env in envs:
                try:
                    _TOKEN = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True,
                                            timeout=10, env=env).stdout.strip()
                except (OSError, subprocess.SubprocessError):
                    _TOKEN = ""
                if _TOKEN:
                    break
    return _TOKEN


def fetch(url, binary=False):
    if url.startswith("/"):  # arquivo local
        with open(url, "rb") as f:
            data = f.read()
        return data if binary else json.loads(data)
    req = urllib.request.Request(url, headers=dict(UA))
    token = github_token()
    if token and "api.github.com" in url:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    return data if binary else json.loads(data)


def load_json(src):
    if re.match(r"^https?://", src):
        return fetch(src)
    with open(src, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- catálogo + filtro

def slug(text):
    s = re.sub(r"\(.*?\)", "", text).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "app"


def collect(catalog):
    """[(nome, link, grupo)] de todas as seções apps_*; a seção 'apps' (que repete tudo) só completa."""
    seen, out = set(), []
    for key, section in catalog.items():
        if not key.startswith("apps_") or not isinstance(section, dict):
            continue
        if key in ("apps_descripciones", "apps_grupos"):
            continue
        for name, link in section.items():
            if isinstance(link, str) and name not in seen:
                seen.add(name)
                out.append((name, link, key))
    for name, link in (catalog.get("apps") or {}).items():
        if isinstance(link, str) and name not in seen:
            seen.add(name)
            out.append((name, link, "apps"))
    return out


def load_filter(path):
    """Lê o YAML de filtros. Sem o arquivo, devolve um filtro vazio: nada é bloqueado."""
    if not os.path.exists(path):
        print(f"aviso: {path} não existe; convertendo o catálogo inteiro, sem filtrar", file=sys.stderr)
        return {}
    import yaml  # só é preciso quando há filtro
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


GL_LINK = re.compile(r"^https://gitlab\.com/(.+?)/-/releases/(?:permalink/latest|([^/]+))/downloads/([^?#]+)$")
CB_LINK = re.compile(r"^https://codeberg\.org/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/?#]+)$")


def parse_link(link):
    """Fonte de um link: github / gitlab / codeberg (releases com versão), local (arquivo no PC) ou direct (link solto)."""
    if link.startswith("file://") or link.startswith("/") or link.startswith("~"):
        path = os.path.expanduser(urllib.parse.unquote(link[7:]) if link.startswith("file://") else link)
        return {"kind": "local", "id": path, "owner": "local", "tag": None, "asset": os.path.basename(path)}
    m = GH_LINK.match(link)
    if m:
        return {"kind": "github", "id": f"{m.group(1)}/{m.group(2)}", "owner": m.group(1),
                "tag": m.group(3), "asset": m.group(4)}
    m = GL_LINK.match(link)
    if m:
        return {"kind": "gitlab", "id": m.group(1), "owner": m.group(1).split("/")[0],
                "tag": m.group(2), "asset": os.path.basename(m.group(3))}
    m = CB_LINK.match(link)
    if m:
        return {"kind": "codeberg", "id": f"{m.group(1)}/{m.group(2)}", "owner": m.group(1),
                "tag": None if m.group(3) == "latest" else m.group(3), "asset": m.group(4)}
    host = urllib.parse.urlparse(link).hostname or ""
    return {"kind": "direct", "id": link, "owner": host, "tag": None,
            "asset": os.path.basename(urllib.parse.urlparse(link).path) or "download"}


def direct_allowed(name, src, filt):
    if filt.get("_sem_filtro"):  # modo de desenvolvimento: tudo entra
        return True
    host = src["owner"].lower()
    # domínios cadastrados automaticamente a partir dos catálogos (fontes_do_catalogo.yaml): valem só com o
    # filtro ligado, e os bloqueios vêm antes (blocked_reason), então têm prioridade sobre esta permissão
    if filt.get("permitir_links_do_catalogo") and not filt.get("_sem_filtro") and host in (filt.get("_auto_hosts") or set()):
        return True
    allow = filt.get("fontes_permitidas") or {}
    domains = [d.lower().lstrip(".") for d in (allow.get("dominios") or [])]
    return name in (allow.get("apps") or {}) or any(host == d or host.endswith("." + d) for d in domains)


def auto_sources_path(filter_path):
    return os.path.join(os.path.dirname(os.path.abspath(filter_path)), "fontes_do_catalogo.yaml")


def register_catalog_sources(path, catalog_ref, entries):
    """Grava os domínios de links diretos deste catálogo em fontes_do_catalogo.yaml. Devolve todos os domínios do arquivo."""
    import yaml
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except OSError:
        data = {}
    hosts = data.get("dominios") or {}
    for name, link, group in entries:
        src = parse_link(link)
        if src["kind"] != "direct":
            continue
        h = hosts.setdefault(src["owner"].lower(), {"catalogos": [], "exemplos": []})
        if catalog_ref not in h["catalogos"]:
            h["catalogos"].append(catalog_ref)
        if len(h["exemplos"]) < 3 and name not in h["exemplos"]:
            h["exemplos"].append(name)
    data["dominios"] = hosts
    with open(path, "w", encoding="utf-8") as f:
        f.write("# Gerado pelo oqb-to-kefir: domínios de links diretos achados nos catálogos.\n"
                "# Valem como permitidos só com o filtro ligado (permitir_links_do_catalogo: true), e os bloqueios\n"
                "# do filter.yaml têm prioridade. Com --sem-filtro não valem: para isso, copie o domínio para\n"
                "# fontes_permitidas.dominios no filter.yaml. Pode apagar uma linha para descadastrar.\n")
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=True)
    return set(hosts)


def blocked_reason(name, link, group, filt):
    if group in (filt.get("categorias_bloqueadas") or {}):
        return filt["categorias_bloqueadas"][group]
    for rx, why in (filt.get("nomes_bloqueados") or {}).items():
        if re.search(rx, name):
            return why
    src = parse_link(link)
    host = (urllib.parse.urlparse(link).hostname or "").lower()
    for dom, why in (filt.get("dominios_bloqueados") or {}).items():
        d = dom.lower().lstrip(".")
        if host == d or host.endswith("." + d):
            return why
    if src["kind"] == "direct" and not direct_allowed(name, src, filt):
        return "link direto fora de GitHub/GitLab/Codeberg e não permitido (veja fontes_permitidas no filter.yaml)"
    if src["owner"].lower() in {k.lower() for k in (filt.get("donos_bloqueados") or {})}:
        return (filt.get("donos_bloqueados") or {}).get(src["owner"], "dono bloqueado")
    return None


def default_store_index():
    """Repos e nomes da loja padrão; a lista (grande) fica em cache por 24 h."""
    import time
    cache = os.path.expanduser("~/.cache/switch-store/fortheusers.json")
    try:
        if time.time() - os.path.getmtime(cache) < 24 * 3600:
            with open(cache, encoding="utf-8") as f:
                pkgs = json.load(f)["packages"]
            return _index(pkgs)
    except (OSError, ValueError, KeyError):
        pass
    try:
        data = fetch(FORTHEUSERS)
        pkgs = data["packages"]
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception as e:  # sem a loja padrão, não dá para tirar duplicados: segue sem
        print(f"aviso: não consegui ler a loja padrão ({e})", file=sys.stderr)
        return set(), set()
    return _index(pkgs)


def _index(pkgs):
    repos = set()
    for p in pkgs:
        m = re.match(r"https://github\.com/([^/]+/[^/#?]+)", p.get("url", ""))
        if m:
            repos.add(m.group(1).lower().removesuffix(".git").removesuffix("/releases"))
    names = {re.sub(r"[^a-z0-9]", "", (p.get("title") or p["name"]).lower()) for p in pkgs}
    return repos, names


# ---------------------------------------------------------------- pacote

def nro_icon_png(nro):
    """Ícone embutido no .nro (seção ASET), convertido para PNG 256x256. None se não houver."""
    if len(nro) < 0x20 or nro[0x10:0x14] != b"NRO0":
        return None
    size = struct.unpack_from("<I", nro, 0x18)[0]
    if nro[size:size + 4] != b"ASET":
        return None
    off, length = struct.unpack_from("<QQ", nro, size + 8)
    raw = nro[size + off:size + off + length]
    if not raw:
        return None
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(raw)).convert("RGB").resize((256, 256))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()
    except Exception:
        return None


def plan_layout(asset_name, members, install_dir):
    install_dir = install_dir.strip("/")
    if members is None:
        return [(f"{install_dir}/{os.path.basename(asset_name)}", None)]
    files = [m for m in members if not m.endswith("/") and not m.startswith("__MACOSX/")
             and os.path.basename(m) != ".DS_Store"]
    # zip com uma pasta só por cima (ex.: "Fizeau/switch/..."): descasca essa pasta
    tops = {m.split("/", 1)[0] for m in files}
    if len(tops) == 1 and all("/" in m for m in files):
        inner = [m.split("/", 1)[1] for m in files]
        if any(i.lower().startswith(SD_ROOTS) for i in inner):
            files, strip = inner, dict(zip(inner, files))
        else:
            strip = {m: m for m in files}
    else:
        strip = {m: m for m in files}
    if any(m.lower().startswith(SD_ROOTS) for m in files):
        # já vem no layout do cartão: pastas ficam na raiz (ex.: "ultimate/" do ARCropolis),
        # arquivos soltos (README, LICENSE) vão para a pasta do app
        return [(m if "/" in m else f"{install_dir}/{m}", strip[m]) for m in files]
    return [(f"{install_dir}/{m}", strip[m]) for m in files]


def build_zip(asset_name, data, install_dir, info):
    src, members = None, None
    if asset_name.lower().endswith(".zip"):
        src = zipfile.ZipFile(io.BytesIO(data))
        members = src.namelist()
    layout = plan_layout(asset_name, members, install_dir)
    paths = [p for p, _ in layout]
    # o app que o Kefir Hub abre: um .nro em switch/ (plugins em atmosphere/ não são apps)
    binary = next(("/" + p for p in paths if p.lower().endswith(".nro") and p.lower().startswith("switch/")), "")
    icon, extracted = None, 0
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, member in layout:
            body = data if member is None else src.read(member)
            extracted += len(body)
            z.writestr(path, body)
            if icon is None and path.lower().endswith(".nro"):
                icon = nro_icon_png(body)
        manifest = "".join(f"U: {p}\n" for p in paths)
        z.writestr("manifest.install", manifest)
        z.writestr("info.json", json.dumps(dict(info, binary=binary)) + "\n")
    return out.getvalue(), extracted, binary, manifest, icon


def get_release(src, tag):
    """Release normalizada: tag, assets [{name, url}], body, published (AAAA-MM-DD), page."""
    kind, sid = src["kind"], src["id"]
    if kind == "github":
        r = fetch(f"https://api.github.com/repos/{sid}/releases/" +
                  (f"tags/{urllib.parse.quote(tag)}" if tag else "latest"))
        return {"tag": r.get("tag_name", ""), "body": r.get("body") or "", "published": (r.get("published_at") or "")[:10],
                "assets": [{"name": a["name"], "url": a["browser_download_url"]} for a in r.get("assets", [])],
                "page": f"https://github.com/{sid}"}
    if kind == "gitlab":
        proj = urllib.parse.quote(sid, safe="")
        r = fetch(f"https://gitlab.com/api/v4/projects/{proj}/releases/" +
                  (urllib.parse.quote(tag, safe="") if tag else "permalink/latest"))
        links = (r.get("assets") or {}).get("links") or []
        return {"tag": r.get("tag_name", ""), "body": r.get("description") or "", "published": (r.get("released_at") or "")[:10],
                "assets": [{"name": l["name"], "url": l.get("direct_asset_url") or l["url"]} for l in links],
                "page": f"https://gitlab.com/{sid}"}
    if kind == "codeberg":
        r = fetch(f"https://codeberg.org/api/v1/repos/{sid}/releases/" +
                  (f"tags/{urllib.parse.quote(tag)}" if tag else "latest"))
        return {"tag": r.get("tag_name", ""), "body": r.get("body") or "", "published": (r.get("published_at") or "")[:10],
                "assets": [{"name": a["name"], "url": a["browser_download_url"]} for a in r.get("assets", [])],
                "page": f"https://codeberg.org/{sid}"}
    if kind == "local":  # arquivo no PC (app em desenvolvimento): versão = data de modificação
        if not os.path.exists(sid):
            raise RuntimeError(f"arquivo local não existe: {sid}")
        mtime = datetime.fromtimestamp(os.path.getmtime(sid))
        return {"tag": mtime.strftime("dev-%Y.%m.%d-%H%M%S"), "body": "", "published": mtime.strftime("%Y-%m-%d"),
                "assets": [{"name": src["asset"], "url": sid}], "page": "file://" + sid}
    # direct: sem release; a versão vem do ETag/Last-Modified (ou do hash do arquivo, depois de baixar)
    version = ""
    try:
        req = urllib.request.Request(sid, headers=dict(UA), method="HEAD")
        with urllib.request.urlopen(req, timeout=30) as r:
            etag = (r.headers.get("ETag") or "").strip('W/"')
            mod = r.headers.get("Last-Modified") or ""
        if etag:
            version = "etag-" + etag[:16]
        elif mod:
            version = datetime.strptime(mod, "%a, %d %b %Y %H:%M:%S %Z").strftime("%Y.%m.%d-%H%M")
    except Exception:
        pass
    return {"tag": version, "body": "", "published": "", "assets": [{"name": src["asset"], "url": sid}],
            "page": f"https://{src['owner']}", "direct": True}


def build_package(app, out_dir, base_download, descs, previous=None):
    src = app["src"]
    release = get_release(src, app.get("tag"))
    tag = release["tag"]
    name = app["name"]
    old = (previous or {}).get(name)
    if tag and old and old.get("version") == tag and os.path.exists(os.path.join(out_dir, "zips", f"{name}.zip")):
        old = dict(old)  # mesma versão: reaproveita o zip, só atualiza textos e o link
        old.update(category=app["category"], title=app["title"])
        old.pop("download", None)
        if base_download:
            old["download"] = f"{base_download.rstrip('/')}/{name}.zip"
        return old, -1
    rx = re.compile(app["asset"])
    asset = next((a for a in release["assets"] if rx.search(a["name"])), None)
    if not asset:
        raise RuntimeError(f"nenhum arquivo da release {tag} casa com {app['asset']!r}")
    data = fetch(asset["url"], binary=True)
    if not tag:  # link direto sem ETag/Last-Modified: versão = hash do conteúdo
        tag = "sha-" + hashlib.sha256(data).hexdigest()[:12]
        if old and old.get("version") == tag and os.path.exists(os.path.join(out_dir, "zips", f"{name}.zip")):
            return dict(old, category=app["category"], title=app["title"]), -1
    info = {"version": tag, "name": name, "title": app["title"]}
    zbytes, extracted, binary, manifest, icon = build_zip(asset["name"], data, app["install_dir"], info)

    os.makedirs(os.path.join(out_dir, "zips"), exist_ok=True)
    with open(os.path.join(out_dir, "zips", f"{name}.zip"), "wb") as f:
        f.write(zbytes)
    pdir = os.path.join(out_dir, "packages", name)
    os.makedirs(pdir, exist_ok=True)
    with open(os.path.join(pdir, "manifest.install"), "w", encoding="utf-8", newline="\n") as f:
        f.write(manifest)
    if icon:
        with open(os.path.join(pdir, "icon.png"), "wb") as f:
            f.write(icon)

    published = release["published"]
    desc = app.get("descricao") or descs.get(app["orig"], "")
    entry = {
        "category": app["category"],
        "name": name,
        "title": app["title"],
        "author": src["owner"],
        "version": tag,
        "updated": datetime.strptime(published, "%Y-%m-%d").strftime("%d/%m/%Y") if published else "",
        "description": desc[:120],
        "details": desc,
        "changelog": release["body"][:4000],
        "url": release["page"],
        "license": "",
        "binary": binary or "none",
        "filesize": max(1, len(zbytes) // 1024),
        "extracted": max(1, extracted // 1024),
        "md5": hashlib.md5(zbytes).hexdigest(),
        "screens": 0,
        "app_dls": 0,
    }
    if base_download:  # sem base, o Kefir Hub baixa de <loja>/zips/<nome>.zip
        entry["download"] = f"{base_download.rstrip('/')}/{name}.zip"
    return entry, len(zbytes)


def list_sources(entries, filt):
    """Domínios de links diretos do catálogo, para decidir à mão o que liberar em fontes_permitidas."""
    hosts = {}
    kinds = {}
    for name, link, group in entries:
        src = parse_link(link)
        kinds[src["kind"]] = kinds.get(src["kind"], 0) + 1
        if src["kind"] == "direct":
            hosts.setdefault(src["owner"], []).append((name, group))
    print("Links por tipo: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())))
    if not hosts:
        print("Nenhum link direto: tudo vem de releases do GitHub, GitLab ou Codeberg.")
        return 0
    auto = filt.get("permitir_links_do_catalogo") and not filt.get("_sem_filtro")
    print("Links diretos " + ("(permitir_links_do_catalogo ligado: entram se passarem pelos bloqueios):" if auto else
                              "(só entram se o domínio ou o app estiver em fontes_permitidas no filter.yaml):"))
    for host, items in sorted(hosts.items(), key=lambda x: -len(x[1])):
        blocked = [n for n, g in items if blocked_reason(n, "https://" + host + "/x", g,
                                                         dict(filt, permitir_links_do_catalogo=False, fontes_permitidas={"dominios": [host]}))]
        ok = direct_allowed(items[0][0], {"owner": host}, filt) and len(blocked) < len(items)
        groups = sorted({g for _, g in items})
        sample = ", ".join(n for n, _ in items[:4]) + (f" e mais {len(items) - 4}" if len(items) > 4 else "")
        state = "[permitido]" if ok else "[bloqueado]"
        extra = f" ({len(blocked)} caem nos bloqueios)" if blocked else ""
        print(f"  {state} {host}: {len(items)} link(s){extra}, seções {', '.join(groups)}")
        print(f"      ex.: {sample}")
    print("Para liberar um domínio, confira o que ele serve e acrescente em fontes_permitidas.dominios no filter.yaml.")
    return 0


# ---------------------------------------------------------------- principal

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("catalogo", help="URL ou arquivo do nx-links.json")
    ap.add_argument("--filtro", default=os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "filter.yaml"),
                    help="YAML com os filtros; se o arquivo não existir, converte tudo sem filtrar")
    ap.add_argument("--saida", default="store")
    ap.add_argument("--base-download", default="",
                    help="endereço onde ficam os zips (ex.: assets de uma release); vazio = <loja>/zips/")
    ap.add_argument("--sem-filtro", action="store_true",
                    help="ignora o filter.yaml e converte o catálogo inteiro (só links de release do GitHub)")
    ap.add_argument("--manter-duplicados", action="store_true", help="não tira o que já está na loja padrão")
    ap.add_argument("--so-relatorio", action="store_true", help="só mostra o que entra e o que sai, sem baixar")
    ap.add_argument("--fontes", action="store_true",
                    help="lista os domínios de links diretos do catálogo (fora de GitHub/GitLab/Codeberg) e se "
                         "estão em fontes_permitidas; não muda nada")
    args = ap.parse_args()

    catalog = load_json(args.catalogo)
    filt = load_filter(args.filtro)
    if args.sem_filtro:
        # só os bloqueios saem; links diretos continuam precisando estar em fontes_permitidas
        print("aviso: --sem-filtro: filter.yaml ignorado, todos os links entram (modo de desenvolvimento)", file=sys.stderr)
        filt = {"_sem_filtro": True}
    descs = dict(catalog.get("apps_descripciones") or {})
    descs.update(filt.get("descricoes_pt") or {})
    dedupe = filt.get("tirar_duplicados_da_loja_padrao", False) and not args.manter_duplicados
    default_repos, default_names = default_store_index() if dedupe else (set(), set())

    entries = collect(catalog)
    if filt.get("permitir_links_do_catalogo"):
        filt["_auto_hosts"] = register_catalog_sources(auto_sources_path(args.filtro), args.catalogo, entries)
    if args.fontes:
        return list_sources(entries, filt)
    known = {n for n, _, _ in entries}
    extra = ((filt.get("fontes_permitidas") or {}).get("apps") or {})
    for name, cfg in extra.items():  # apps que não estão no catálogo, listados à mão no filtro
        if name not in known and isinstance(cfg, dict) and cfg.get("url"):
            entries.append((name, cfg["url"], "extra"))

    keep, removed = [], []
    for name, link, group in entries:
        ov = dict((filt.get("substituicoes") or {}).get(name, {}))
        if isinstance(extra.get(name), dict):
            ov = {**extra[name], **ov}
        forced = ov.get("repo") or ov.get("fonte")
        why = None if forced else blocked_reason(name, link, group, filt)
        if why:
            removed.append((name, why))
            continue
        if ov.get("fonte"):
            src = parse_link(ov["fonte"])
        elif ov.get("repo"):  # atalho antigo: dono/repo no GitHub
            src = {"kind": "github", "id": ov["repo"], "owner": ov["repo"].split("/")[0], "tag": None, "asset": ""}
        else:
            src = parse_link(link)
        repo = src["id"] if src["kind"] != "direct" else src["owner"]
        if (src["kind"] == "github" and repo.lower() in default_repos) or \
                re.sub(r"[^a-z0-9]", "", re.sub(r"\(.*?\)", "", name).lower()) in default_names:
            removed.append((name, "já está na loja padrão do Kefir Hub"))
            continue
        asset_name = src["asset"]
        asset_rx = ov.get("asset") or ("^" + re.escape(asset_name) + "$" if asset_name else r"\.(nro|zip)$")
        tag = ov["tag"] if "tag" in ov else src["tag"]
        if tag is None and src["tag"]:  # versão fixada no link mas liberada no filtro: casa por extensão
            asset_rx = ov.get("asset") or (r"\.zip$" if asset_name.endswith(".zip") else r"\.nro$")
        pkg_name = slug(name)
        if any(k["name"] == pkg_name for k in keep):  # ex.: "CardsNX (nuevo menú HOME)" e "CardsNX (como app)"
            pkg_name = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        keep.append({
            "orig": name,
            "name": pkg_name,
            "title": ov.get("titulo", re.sub(r"\s*\((?:\d[\w.+-]*)\)\s*$", "", name)),
            "repo": f"{src['kind']}:{repo}",
            "src": src,
            "tag": tag,
            "descricao": ov.get("descricao", ""),
            "asset": asset_rx,
            "install_dir": ov.get("install_dir", f"/switch/{pkg_name}"),
            "category": ov.get("categoria") or (filt.get("categoria_por_grupo") or {}).get(group, "tool"),
        })

    print(f"== Entram ({len(keep)})")
    for a in keep:
        print(f"  + {a['orig']}  [{a['repo']}{' @' + a['tag'] if a['tag'] else ''}] -> {a['category']}")
    print(f"== Ficam de fora ({len(removed)})")
    by_reason = {}
    for n, why in removed:
        by_reason.setdefault(why, []).append(n)
    for why, names in sorted(by_reason.items(), key=lambda x: -len(x[1])):
        sample = ", ".join(names[:6]) + (f" e mais {len(names) - 6}" if len(names) > 6 else "")
        print(f"  - {why} ({len(names)}): {sample}")
    if args.so_relatorio:
        return 0

    os.makedirs(args.saida, exist_ok=True)
    try:
        with open(os.path.join(args.saida, "repo.json"), encoding="utf-8") as f:
            previous = {e["name"]: e for e in json.load(f).get("packages", [])}
    except (OSError, ValueError):
        previous = {}
    from concurrent.futures import ThreadPoolExecutor

    def one(a):
        try:
            return a, build_package(a, args.saida, args.base_download, descs, previous), None
        except Exception as e:  # um app quebrado não derruba a loja
            return a, None, e

    from concurrent.futures import as_completed

    packages, failed = [], []
    results = {}
    total = len(keep)
    # consultas ao GitHub em paralelo (8 por vez); o progresso sai na ordem em que terminam,
    # a loja fica na ordem do catálogo
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(one, a) for a in keep]
        for done, fut in enumerate(as_completed(futures), 1):
            a, res, err = fut.result()
            results[a["name"]] = (res, err)
            tag = f"[{done}/{total}]"
            if err is not None:
                print(f"  {tag} FALHOU {a['name']}: {err}", flush=True)
            elif res[1] < 0:
                print(f"  {tag} = {a['name']} {res[0]['version']} (sem mudança)", flush=True)
            else:
                icon = os.path.exists(os.path.join(args.saida, "packages", a["name"], "icon.png"))
                print(f"  {tag} baixado {a['name']} {res[0]['version']} ({res[1] // 1024} KB)"
                      f"{'' if icon else ' sem ícone'}", flush=True)
    for a in keep:
        res, err = results[a["name"]]
        if err is not None:
            failed.append((a["orig"], str(err)))
            if a["name"] in previous:  # mantém a versão anterior em vez de sumir com o app
                packages.append(previous[a["name"]])
            continue
        packages.append(res[0])
    with open(os.path.join(args.saida, "repo.json"), "w", encoding="utf-8") as f:
        json.dump({"packages": packages}, f, ensure_ascii=False, indent=1)
    print(f"{len(packages)} apps -> {args.saida}/repo.json; {len(failed)} falharam")
    return 1 if failed and not packages else 0


if __name__ == "__main__":
    sys.exit(main())
