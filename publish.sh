#!/usr/bin/env bash
# Gera a loja a partir do catálogo e publica: repo.json e ícones no git (branch "loja"),
# zips como assets da release "store".
#   ./publish.sh [url-do-catalogo]
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
CATALOGO="${1:-https://raw.githubusercontent.com/ohquebacan/OQB-HATS-PACK/main/nx-links.json}"
REPO="andrelsjunior/switch-store"
BRANCH="loja"

python3 tools/oqb_to_kefir.py "$CATALOGO" --saida store \
  --base-download "https://github.com/$REPO/releases/download/store"

gh release view store -R "$REPO" >/dev/null 2>&1 || \
  gh release create store -R "$REPO" --target "$BRANCH" --title "Arquivos da loja" --notes "Zips dos apps; gerados por publish.sh."
gh release upload store -R "$REPO" store/zips/*.zip --clobber

git add -A store filter.yaml tools README.md publish.sh .gitignore
git commit -m "Atualiza a loja" || echo "nada mudou"
git push origin "$BRANCH"
