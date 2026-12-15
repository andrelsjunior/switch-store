# switch-store

Loja de apps homebrew para o **Kefir Hub** (Nintendo Switch), no formato do Homebrew App Store.
Ela é gerada a partir de um catálogo no formato AIO/OQB (`nx-links.json`), filtrado: só entram apps
homebrew livres baixados da release oficial de cada autor. Ports de jogos comerciais, lojas e
instaladores de jogos, streaming sem licença e pacotes com BIOS ficam de fora.

## Usar no Switch (loja servida pelo PC, sem GitHub)

Com o Switch ligado no PC por cabo e o MTP aberto no Kefir Hub, no WSL:

```
shop-install <link-do-catálogo>     # ex.: https://github.com/ohquebacan/OQB-HATS-PACK
```

O que acontece:

1. acha o catálogo (`nx-links.json`, formato AIO/OQB) no link, mesmo que seja só o repositório;
2. converte e filtra (`filter.yaml`) numa loja local em `~/switch-store/lojas/<nome>`; nas próximas
   vezes só baixa os apps que mudaram de versão;
3. liga o servidor (`shop-serve`) escondido e faz ele subir junto com o Windows; ao subir e a cada
   24 h ele reatualiza as lojas a partir dos catálogos;
4. grava `http://<ip-atual-do-pc>:8787/<nome>` em `/config/kefir/appstore_sources.txt` no cartão,
   trocando o endereço antigo se o IP do PC mudou.

Depois, no Switch: feche e abra o Kefir Hub, **Tools → Software → Homebrew App Store**.
A loja só abre com o PC ligado. Fixe o IP do PC no roteador para não precisar repetir o `shop-install`.

| Comando | O que faz |
|---|---|
| `shop-install <link>` | adiciona/atualiza a loja (catálogo ou loja pronta com `repo.json`) |
| `shop-install <link> --sem-filtro` | converte o catálogo sem o `filter.yaml` |
| `shop-install <link> --atualizar` | reconverte mesmo se a loja foi atualizada há menos de 6 h |
| `shop-install --list` / `--remove <link>` / `--dry-run <link>` | lojas no Switch / tirar / simular |
| `shop-on` | liga o servidor e põe na inicialização do Windows |
| `shop-off` | para o servidor e tira da inicialização (`--firewall` também remove a regra do firewall) |
| `shop-status` | servidor, inicialização, firewall, lojas e fim do log |

Uma vez só (já feito neste PC): regra no firewall do Hyper-V liberando a porta 8787 para o WSL:
`New-NetFirewallHyperVRule -Name shop-serve-8787 -DisplayName "shop-serve (loja do Switch)" -Direction Inbound -VMCreatorId "{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}" -Protocol TCP -LocalPorts 8787 -Action Allow` (PowerShell como administrador).

Log do servidor: `~/.local/state/shop-serve.log`.

### Loja pronta no GitHub

`shop-install` também aceita uma loja já publicada (com `repo.json`), como esta:
`shop-install https://github.com/andrelsjunior/switch-store` (usa a internet, não o PC).

## Gerar e publicar

```
./publish.sh                      # catálogo padrão do OQB
./publish.sh <url-ou-arquivo>     # outro catálogo no mesmo formato
```

`publish.sh` roda o conversor, sobe os zips como assets da release `store` e faz commit de
`store/repo.json` e dos ícones na branch `loja`.

## O conversor

```
python3 tools/oqb_to_kefir.py <url-ou-arquivo.json> [--filtro filter.yaml] [--saida store]
                              [--base-download URL] [--manter-duplicados] [--so-relatorio] [--sem-filtro]
```

- `--so-relatorio`: só mostra o que entra e o que sai (com o motivo), sem baixar nada.
- `--sem-filtro`: modo de desenvolvimento; ignora o `filter.yaml` inteiro e deixa entrar todos os links.
- `--fontes`: lista os domínios de links diretos do catálogo e se estão liberados; não muda nada.
- `--manter-duplicados`: não tira os apps que já estão na loja padrão do Kefir Hub.
- O filtro fica em `filter.yaml` (categorias, donos e nomes bloqueados, ajustes por app).
  **Sem o arquivo, o catálogo é convertido inteiro, sem filtrar.**

Fontes aceitas: releases do **GitHub**, **GitLab** e **Codeberg** (versão = tag da release). Links
diretos (`https://site/app.zip`) só entram se o domínio ou o app estiver em `fontes_permitidas` no
`filter.yaml`; a versão vem do `ETag`/`Last-Modified` do servidor ou do hash do arquivo. Com
`permitir_links_do_catalogo: true` (padrão), os domínios de links diretos de cada catálogo são cadastrados
sozinhos em `fontes_do_catalogo.yaml` e valem como permitidos, mas os bloqueios do `filter.yaml` têm
prioridade. Com `--sem-filtro` (desenvolvimento) tudo entra.
Arquivos locais também valem no catálogo: `/caminho/app.nro`, `~/app.zip` ou `file:///...`; a versão é a
data de modificação, então cada nova compilação aparece como atualização. Em `fontes_permitidas.apps` dá
para acrescentar apps que não estão no catálogo.

Para cada app ele baixa a release, monta o zip no layout do cartão (com `manifest.install` e
`info.json`, como o Kefir Hub espera) e tira o ícone de dentro do `.nro`.

Dependências: Python 3, Pillow e PyYAML (só quando há filtro). Usa o login do `gh` para a API do
GitHub (sem ele, só 60 consultas por hora).

Instalar os comandos: `for c in shop-on shop-off shop-status; do ln -sf "$PWD/tools/shop_ctl.py" ~/.local/bin/$c; done`,
e `tools/shop_install.py` → `shop-install`, `tools/shop_serve.py` → `shop-serve`, `tools/oqb_to_kefir.py` → `oqb-to-kefir`.
