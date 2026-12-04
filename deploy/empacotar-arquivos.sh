#!/usr/bin/env bash
# =============================================================================================================
# CTRL Fiscal — empacota os ARQUIVOS versionados de implantação (scripts, Compose, licenças, instruções) de um
# commit, para atualizar /opt/ctrlfiscal/app na VPS sem copiar a árvore inteira. Roda na máquina de build.
#
# Uso:  deploy/empacotar-arquivos.sh <COMMIT> [pasta-de-saida]
#
# O conteúdo vem dos blobs do Git daquele commit (não da cópia de trabalho). Saída (padrão ./pacotes/):
#   ctrlfiscal-deploy-<V>.tar.gz     pasta ctrlfiscal-deploy-<V>/ com:
#       arquivos/<caminho>           os arquivos, com o modo do Git (755 nos scripts)
#       MANIFESTO.tsv                caminho, sha256 novo, modo
#       CONHECIDOS.tsv               caminho, sha256 de cada versão publicada antes (histórico do Git), commit
#       SHA256SUMS                   somas de tudo acima
#       instalar-arquivos.sh         o instalador (cópia de deploy/instalar-arquivos.sh do mesmo commit)
#   ctrlfiscal-deploy-<V>.SHA256SUMS soma do .tar.gz
# Nunca inclui .env, segredos, certificados, dados, backups ou pacotes de imagens.
# =============================================================================================================
set -euo pipefail
# shellcheck source=deploy/comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/comum.sh"

# Arquivos da implantação que podem mudar entre versões (o resto da árvore não é usado na VPS).
ARQUIVOS=(
  deploy/comum.sh deploy/implantar.sh deploy/rollback.sh deploy/versoes.sh deploy/conferir-fila.sh deploy/rtc.sh deploy/rtc-sonda.py
  deploy/compose.prod.yaml deploy/compose.rtc.yaml deploy/env.producao.exemplo
  deploy/empacotar-imagens.sh deploy/empacotar-arquivos.sh deploy/instalar-arquivos.sh
  deploy/gerar-segredos.sh deploy/apuracao-cofre.sh
  deploy/rtc/Dockerfile deploy/rtc/LICENSE.receitafederal
  compose.yaml LICENSE README.md
)

REF="${1:?uso: $0 <COMMIT> [pasta-de-saida]}"
SAIDA="${2:-$RAIZ/pacotes}"
exigir_comando git tar gzip sha256sum
COMMIT="$(git -C "$RAIZ" rev-parse --verify "$REF^{commit}")" || morrer "commit inválido: $REF"
V="${COMMIT:0:12}"
NOME="ctrlfiscal-deploy-$V"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
D="$TMP/$NOME"
mkdir -p "$D/arquivos"
: > "$D/MANIFESTO.tsv"; : > "$D/CONHECIDOS.tsv"

for f in "${ARQUIVOS[@]}"; do
  modo="$(git -C "$RAIZ" ls-tree "$COMMIT" -- "$f" | awk '{print $1}')"
  [[ -n "$modo" ]] || morrer "$f não existe em $V"
  mkdir -p "$D/arquivos/$(dirname "$f")"
  git -C "$RAIZ" cat-file blob "$COMMIT:$f" > "$D/arquivos/$f"
  case "$modo" in 100755) chmod 755 "$D/arquivos/$f"; m=755 ;; *) chmod 644 "$D/arquivos/$f"; m=644 ;; esac
  printf '%s\t%s\t%s\n' "$f" "$(sha256sum < "$D/arquivos/$f" | cut -d' ' -f1)" "$m" >> "$D/MANIFESTO.tsv"
  # Versões anteriores publicadas do arquivo (todo o histórico que leva ao commit): permitem saber, na VPS, se o
  # arquivo instalado é uma versão conhecida (pode ser substituído) ou uma alteração local (o instalador para).
  for c in $(git -C "$RAIZ" log --format=%H "$COMMIT" -- "$f"); do
    git -C "$RAIZ" cat-file -e "$c:$f" 2>/dev/null || continue
    printf '%s\t%s\t%s\n' "$f" "$(git -C "$RAIZ" cat-file blob "$c:$f" | sha256sum | cut -d' ' -f1)" "${c:0:12}"
  done | awk -F'\t' '!visto[$1 FS $2]++' >> "$D/CONHECIDOS.tsv"
done
git -C "$RAIZ" cat-file blob "$COMMIT:deploy/instalar-arquivos.sh" > "$D/instalar-arquivos.sh"; chmod 755 "$D/instalar-arquivos.sh"
{ printf 'commit=%s\n' "$COMMIT"; printf 'gerado_em=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"; } > "$D/VERSAO.txt"
( cd "$D" && find . -type f ! -name SHA256SUMS -printf '%P\n' | LC_ALL=C sort | xargs -d '\n' sha256sum > SHA256SUMS )

mkdir -p "$SAIDA"
# Nome relativo: o tar do Git Bash leria "C:/..." como máquina remota.
( cd "$SAIDA" && tar -C "$TMP" --owner=0 --group=0 --numeric-owner -czf "$NOME.tar.gz" "$NOME" \
    && sha256sum "$NOME.tar.gz" > "$NOME.SHA256SUMS" )
msg "pacote de arquivos: $SAIDA/$NOME.tar.gz (${#ARQUIVOS[@]} arquivos, commit $COMMIT)"
cat "$SAIDA/$NOME.SHA256SUMS"
