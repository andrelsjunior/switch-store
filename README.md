# switch-store

Loja de apps homebrew para o **Kefir Hub** (Nintendo Switch), no formato do Homebrew App Store.
Ela é gerada a partir de um catálogo no formato AIO/OQB (`nx-links.json`), filtrado: só entram apps
homebrew livres baixados da release oficial de cada autor. Ports de jogos comerciais, lojas e
instaladores de jogos, streaming sem licença e pacotes com BIOS ficam de fora.

## Usar no Switch

Crie (ou edite) no cartão o arquivo `/config/kefir/appstore_sources.txt` com a linha:

```
https://raw.githubusercontent.com/andrelsjunior/switch-store/loja/store
```

Ou, com o Switch ligado no PC e o MTP aberto no Kefir Hub, pelo WSL:

```
shop-install https://github.com/andrelsjunior/switch-store
shop-install --list                 # lojas que estão no Switch
shop-install --remove <link>        # tira uma loja
shop-install --dry-run <link>       # só mostra o que faria
```

`shop-install` aceita o link do repositório (acha a branch e o `repo.json` sozinho), confere que a loja
responde, acrescenta a linha no arquivo do cartão sem apagar as outras e confere lendo de volta.
Instalar o comando: `ln -s "$PWD/tools/shop_install.py" ~/.local/bin/shop-install`.

Reabra o Kefir Hub. Os apps aparecem em **Tools → Software → Homebrew App Store**, junto com os da loja padrão.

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
- `--sem-filtro`: ignora o `filter.yaml` (mesmo efeito de não ter o arquivo).
- `--manter-duplicados`: não tira os apps que já estão na loja padrão do Kefir Hub.
- O filtro fica em `filter.yaml` (categorias, donos e nomes bloqueados, ajustes por app).
  **Sem o arquivo, o catálogo é convertido inteiro, sem filtrar.** Só ficam de fora os links que
  não são releases do GitHub, porque o conversor precisa da release para montar o pacote.

Para cada app ele baixa a release, monta o zip no layout do cartão (com `manifest.install` e
`info.json`, como o Kefir Hub espera) e tira o ícone de dentro do `.nro`.

Dependências: Python 3, Pillow e PyYAML (só quando há filtro).
