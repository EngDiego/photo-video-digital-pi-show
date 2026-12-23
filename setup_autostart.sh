#!/usr/bin/env bash
set -euo pipefail

# Configura o Raspberry Pi para abrir o main.py automaticamente ao iniciar
# a sessão gráfica (labwc/Wayland ou XDG autostart/X11).
#
# Uso:
#   ./setup_autostart.sh           # ativa o autostart
#   ./setup_autostart.sh --remove  # remove o autostart
#   pgrep -af 'main.py --fullscreen' # localiza a execução atual
#   kill -TERM <PID>                # encerra a execução pelo PID

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="image-slideshow"
LAUNCHER="$HOME/.local/bin/${APP_NAME}-autostart.sh"
DESKTOP_FILE="$HOME/.config/autostart/${APP_NAME}.desktop"
LABWC_AUTOSTART="$HOME/.config/labwc/autostart"
LABWC_MARKER="# ${APP_NAME}-autostart"
LOG_DIR="$HOME/.local/state/${APP_NAME}"
LOG_FILE="$LOG_DIR/autostart.log"

remove_autostart() {
  rm -f "$LAUNCHER" "$DESKTOP_FILE"
  if [[ -f "$LABWC_AUTOSTART" ]]; then
    grep -vF "$LABWC_MARKER" "$LABWC_AUTOSTART" > "${LABWC_AUTOSTART}.tmp" || true
    mv "${LABWC_AUTOSTART}.tmp" "$LABWC_AUTOSTART"
  fi
  echo "Autostart do Photo Video Digital Pi Show removido."
}

if [[ "${1:-}" == "--remove" || "${1:-}" == "--disable" ]]; then
  remove_autostart
  exit 0
fi

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  echo "Uso: $0 [--remove]"
  echo
  echo "Sem opções: prepara o ambiente com uv e configura o Raspberry Pi"
  echo "para executar main.py em tela cheia ao iniciar a sessão gráfica."
  echo "--remove: desativa e remove os arquivos de autostart."
  echo
  echo "Para encerrar a execução atual:"
  echo "  pgrep -af 'main.py --fullscreen'  # localiza o PID"
  echo "  kill -TERM <PID>                  # encerra pelo PID encontrado"
  echo "Para sair diretamente da tela: pressione Esc ou q."
  exit 0
fi

if [[ -n "${1:-}" ]]; then
  echo "Opção desconhecida: $1" >&2
  echo "Use --help para ver as opções disponíveis." >&2
  exit 1
fi

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
    if [[ -x "$candidate" ]]; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

if ! UV_BIN="$(find_uv)"; then
  echo "Erro: 'uv' não encontrado." >&2
  echo "Instale com:" >&2
  echo "  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi

if ! command -v mpv >/dev/null 2>&1 && ! command -v ffplay >/dev/null 2>&1; then
  echo "Aviso: mpv/ffplay não encontrado; fotos funcionarão, mas vídeos serão pulados."
  echo "Para habilitar vídeos: sudo apt install mpv"
fi

if [[ "$(uname -m)" =~ ^arm(v6|v7)l$ ]] &&
  { ! command -v sdl2-config >/dev/null 2>&1 ||
    ! command -v pkg-config >/dev/null 2>&1 ||
    ! pkg-config --exists sdl2 freetype2; }; then
  echo "Erro: faltam dependências de desenvolvimento para compilar pygame neste Raspberry Pi." >&2
  echo "Instale-as e execute este script novamente:" >&2
  echo "  sudo apt install build-essential python3-dev pkg-config libsdl2-dev libsdl2-image-dev libsdl2-mixer-dev libsdl2-ttf-dev libfreetype6-dev libportmidi-dev" >&2
  exit 1
fi

echo "Sincronizando dependências em: $SCRIPT_DIR"
if "$UV_BIN" python find ">=3.11,<3.14" >/dev/null 2>&1; then
  (cd "$SCRIPT_DIR" && "$UV_BIN" sync --python ">=3.11,<3.14")
else
  (cd "$SCRIPT_DIR" && "$UV_BIN" sync)
fi

mkdir -p "$(dirname "$LAUNCHER")" "$LOG_DIR"

# Usa printf %q para lidar com espaços/caracteres especiais nos caminhos.
SCRIPT_DIR_Q="$(printf '%q' "$SCRIPT_DIR")"
UV_BIN_Q="$(printf '%q' "$UV_BIN")"
LOG_FILE_Q="$(printf '%q' "$LOG_FILE")"

cat > "$LAUNCHER" <<EOF
#!/usr/bin/env bash
set -euo pipefail

export PATH="\$HOME/.local/bin:\$HOME/.cargo/bin:\$PATH"

# Aguarda a rede subir após o boot (até 60s) antes de buscar o álbum.
if command -v getent >/dev/null 2>&1; then
  for _ in \$(seq 1 30); do
    if getent hosts photos.app.goo.gl >/dev/null 2>&1; then
      break
    fi
    sleep 2
  done
fi

mkdir -p "\$(dirname $LOG_FILE_Q)"
exec >>$LOG_FILE_Q 2>&1
echo "=== Iniciando Photo Video Digital Pi Show em \$(date -Is) ==="

cd $SCRIPT_DIR_Q
exec $UV_BIN_Q run --no-sync python main.py --fullscreen
EOF
chmod +x "$LAUNCHER"

# Remove registro antigo em outro gerenciador para evitar duas instâncias.
remove_desktop() {
  rm -f "$DESKTOP_FILE"
}
remove_labwc() {
  if [[ -f "$LABWC_AUTOSTART" ]]; then
    grep -vF "$LABWC_MARKER" "$LABWC_AUTOSTART" > "${LABWC_AUTOSTART}.tmp" || true
    mv "${LABWC_AUTOSTART}.tmp" "$LABWC_AUTOSTART"
  fi
}

if command -v labwc >/dev/null 2>&1 || [[ -d "$HOME/.config/labwc" ]] || [[ "${XDG_CURRENT_DESKTOP:-}" == *labwc* ]]; then
  remove_desktop
  mkdir -p "$(dirname "$LABWC_AUTOSTART")"
  touch "$LABWC_AUTOSTART"
  grep -vF "$LABWC_MARKER" "$LABWC_AUTOSTART" > "${LABWC_AUTOSTART}.tmp" || true
  printf '%s & %s\n' "$(printf '%q' "$LAUNCHER")" "$LABWC_MARKER" >> "${LABWC_AUTOSTART}.tmp"
  mv "${LABWC_AUTOSTART}.tmp" "$LABWC_AUTOSTART"
  echo "Autostart configurado no labwc: $LABWC_AUTOSTART"
else
  remove_labwc
  mkdir -p "$(dirname "$DESKTOP_FILE")"
  cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Photo Video Digital Pi Show
Comment=Slideshow do Google Photos em tela cheia
Exec=$LAUNCHER
Terminal=false
StartupNotify=false
X-GNOME-Autostart-enabled=true
EOF
  echo "Autostart configurado via XDG: $DESKTOP_FILE"
fi

echo
echo "Pronto! Na próxima inicialização do Raspberry Pi, o main.py abrirá em tela cheia."
echo "Launcher: $LAUNCHER"
echo "Log:      $LOG_FILE"
echo "Desativar início automático: $SCRIPT_DIR/setup_autostart.sh --remove"
echo "Encerrar execução atual: pressione Esc/q, ou localize com:"
echo "  pgrep -af 'main.py --fullscreen'"
echo "Depois encerre o PID correspondente com: kill -TERM <PID>"
