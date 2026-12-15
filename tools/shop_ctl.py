#!/usr/bin/env python3
"""Liga, desliga e mostra o servidor das lojas (shop-serve).

    shop-on       liga o servidor (escondido) e faz ele subir junto com o Windows
    shop-off      para o servidor e tira da inicialização do Windows
                  --firewall  também remove a regra do firewall (pede administrador)
    shop-status   mostra se está rodando, o endereço e as lojas

O servidor roda no WSL, lançado pelo Windows com wsl.exe escondido (um .vbs na pasta Inicializar),
então continua no ar depois que o terminal fecha. Log em ~/.local/state/shop-serve.log.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
from shop_serve import CATALOGS, PORT, ROOT, lan_ip  # noqa: E402

LOG = os.path.expanduser("~/.local/state/shop-serve.log")
SERVE = os.path.join(HERE, "shop_serve.py")
FW_RULE = "shop-serve-8787"
WSL_VM = "{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}"


def ps(cmd):
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    return r.stdout.strip()


def startup_vbs():
    """Caminho (Linux) do .vbs na pasta Inicializar do usuário do Windows."""
    win = ps("[Environment]::GetFolderPath('Startup')")
    lin = subprocess.run(["wslpath", "-u", win], capture_output=True, text=True).stdout.strip()
    return os.path.join(lin, "shop-serve.vbs")


def running():
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=3)
        return True
    except Exception:
        return False


def start():
    """Escreve o .vbs da inicialização e roda ele agora. Devolve True se o servidor respondeu."""
    distro = os.environ.get("WSL_DISTRO_NAME", "Ubuntu")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    inner = f"exec python3 '{SERVE}' --atualizar >> '{LOG}' 2>&1"
    vbs = startup_vbs()
    with open(vbs, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("' shop-serve: loja do Kefir Hub servida pelo WSL (criado por shop-on/shop-install; tire com shop-off)\n")
        f.write(f'CreateObject("WScript.Shell").Run "wsl.exe -d {distro} --exec bash -lc ""{inner}""", 0, False\n')
    if running():
        return True
    win_vbs = subprocess.run(["wslpath", "-w", vbs], capture_output=True, text=True).stdout.strip()
    subprocess.run(["wscript.exe", win_vbs], timeout=30)
    for _ in range(30):
        if running():
            return True
        time.sleep(0.5)
    return False


def stop(firewall=False):
    vbs = startup_vbs()
    removed_vbs = os.path.exists(vbs)
    if removed_vbs:
        os.remove(vbs)
    killed = subprocess.run(["pkill", "-f", "[s]hop[-_]serve"], capture_output=True).returncode == 0
    for _ in range(20):
        if not running():
            break
        time.sleep(0.25)
    print(("Servidor parado." if killed else "O servidor não estava rodando.") +
          (" Tirado da inicialização do Windows." if removed_vbs else " Já não estava na inicialização do Windows."))
    if firewall:
        script = f"Remove-NetFirewallHyperVRule -Name {FW_RULE} -ErrorAction SilentlyContinue"
        ps(f"Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile','-Command','{script}'")
        left = ps(f"Get-NetFirewallHyperVRule -Name {FW_RULE} -ErrorAction SilentlyContinue | % Name")
        print("Regra do firewall removida." if not left else "A regra do firewall continua (a janela de administrador foi recusada?).")
    print("As lojas continuam cadastradas no Switch, mas não abrem enquanto o servidor estiver desligado. Para ligar de novo: shop-on")


def status():
    on = running()
    vbs = os.path.exists(startup_vbs())
    fw = bool(ps(f"Get-NetFirewallHyperVRule -Name {FW_RULE} -ErrorAction SilentlyContinue | % Name"))
    print(f"Servidor:                 {'rodando' if on else 'parado'}")
    print(f"Sobe com o Windows:       {'sim' if vbs else 'não'}")
    print(f"Firewall liberado (8787): {'sim' if fw else 'não'}")
    try:
        with open(CATALOGS, encoding="utf-8") as f:
            cats = json.load(f)
    except (OSError, ValueError):
        cats = {}
    ip = lan_ip()
    print(f"Lojas ({len(cats)}):")
    for slug, cfg in cats.items():
        try:
            with open(os.path.join(ROOT, slug, "repo.json"), encoding="utf-8") as f:
                n = len(json.load(f).get("packages", []))
        except (OSError, ValueError):
            n = 0
        print(f"  http://{ip}:{PORT}/{slug}  ({n} apps{', sem filtro' if cfg.get('sem_filtro') else ''})  <- {cfg['url']}")
    if os.path.exists(LOG):
        with open(LOG, encoding="utf-8", errors="replace") as f:
            tail = f.read().splitlines()[-3:]
        print("Últimas linhas do log:")
        for line in tail:
            print("  " + line)


def main():
    cmd = os.path.basename(sys.argv[0]).replace("_", "-")
    args = sys.argv[1:]
    if cmd.endswith("shop-ctl.py") or cmd == "shop-ctl":
        cmd = "shop-" + (args.pop(0) if args else "status")
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    if cmd == "shop-on":
        ok = start()
        print(f"Servidor {'rodando' if ok else 'NÃO respondeu (veja ' + LOG + ')'} em http://{lan_ip()}:{PORT}/ e subindo com o Windows.")
        return 0 if ok else 1
    if cmd == "shop-off":
        stop(firewall="--firewall" in args)
        return 0
    status()
    return 0


if __name__ == "__main__":
    sys.exit(main())
