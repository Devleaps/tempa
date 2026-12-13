#!/bin/sh
# check-node.sh - TEMPA-003 spike helper.
#
# Reports whether this machine can run the Node-based Tempa client:
#   - which `node` is on PATH, its version, and whether it is >= 20
#   - whether Node is still found with a minimal PATH (as when Claude Code
#     is started from an IDE or the desktop app instead of a login shell)
#   - whether `node` comes from a version manager (nvm, fnm, volta, asdf, mise)
#   - how Claude Code itself was installed (native installer, legacy
#     ~/.claude/local, npm global, Homebrew, Linux package manager)
#
# POSIX sh, read-only, no network. Paths under $HOME are printed as ~ so the
# output can be pasted into a team thread without leaking user names.
#
# Usage:
#   sh check-node.sh
#   curl -fsSL <raw-url>/docs/spikes/check-node.sh | sh

MIN_MAJOR=20

tilde() {
  # Replace a leading $HOME with ~ for privacy.
  case "$1" in
    "$HOME"/*) printf '~%s' "${1#"$HOME"}" ;;
    "$HOME") printf '~' ;;
    *) printf '%s' "$1" ;;
  esac
}

resolve() {
  # Follow symlinks without relying on GNU `readlink -f`.
  target=$1
  n=0
  while [ -L "$target" ] && [ $n -lt 20 ]; do
    link=$(readlink "$target")
    case "$link" in
      /*) target=$link ;;
      *) target=$(dirname "$target")/$link ;;
    esac
    n=$((n + 1))
  done
  # Normalise the directory part.
  dir=$(cd "$(dirname "$target")" 2>/dev/null && pwd -P)
  if [ -n "$dir" ]; then
    printf '%s/%s' "$dir" "$(basename "$target")"
  else
    printf '%s' "$target"
  fi
}

node_major() {
  # $1 = version string like v22.9.0 -> 22
  v=${1#v}
  printf '%s' "${v%%.*}"
}

# --- Platform ---------------------------------------------------------------
os=$(uname -s 2>/dev/null || echo unknown)
arch=$(uname -m 2>/dev/null || echo unknown)
osver=""
case "$os" in
  Darwin) osver=$(sw_vers -productVersion 2>/dev/null) ;;
  Linux)
    if [ -r /etc/os-release ]; then
      # shellcheck disable=SC1091
      osver=$(. /etc/os-release 2>/dev/null && printf '%s %s' "${ID:-linux}" "${VERSION_ID:-}")
    fi
    if ldd --version 2>&1 | grep -qi musl; then
      osver="$osver (musl)"
    fi
    if grep -qi microsoft /proc/version 2>/dev/null; then
      osver="$osver (WSL)"
    fi
    ;;
esac

# --- Node on the current PATH ----------------------------------------------
node_path=$(command -v node 2>/dev/null || true)
node_version=""
node_ok="no"
node_source="none"
if [ -n "$node_path" ]; then
  node_version=$(node --version 2>/dev/null || true)
  major=$(node_major "$node_version")
  case "$major" in
    ''|*[!0-9]*) node_ok="unknown" ;;
    *) if [ "$major" -ge "$MIN_MAJOR" ]; then node_ok="yes"; fi ;;
  esac
  real_node=$(resolve "$node_path")
  case "$real_node" in
    */.nvm/*) node_source="nvm" ;;
    */fnm/*|*/.fnm/*) node_source="fnm" ;;
    */.volta/*) node_source="volta" ;;
    */.asdf/*) node_source="asdf" ;;
    */mise/*|*/.local/share/rtx/*) node_source="mise" ;;
    /opt/homebrew/*|/usr/local/Cellar/*|/home/linuxbrew/*) node_source="homebrew" ;;
    /usr/bin/*|/usr/local/bin/*|/bin/*) node_source="system" ;;
    *) node_source="other" ;;
  esac
fi

# --- Node with a minimal PATH (no shell profile) ---------------------------
min_path="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
min_node=$(PATH=$min_path command -v node 2>/dev/null || true)
min_node_version=""
if [ -n "$min_node" ]; then
  min_node_version=$(PATH=$min_path node --version 2>/dev/null || true)
fi

# --- Claude Code -------------------------------------------------------------
native_launcher="$HOME/.local/bin/claude"
native_versions="$HOME/.local/share/claude/versions"
legacy_local="$HOME/.claude/local"

classify() {
  # $1 = resolved path of a claude executable
  case "$1" in
    "$native_versions"/*|"$HOME"/.local/share/claude/*) echo "native" ;;
    "$legacy_local"/*) echo "legacy-local" ;;
    */node_modules/@anthropic-ai/*) echo "npm-global" ;;
    */Caskroom/claude-code*) echo "homebrew-cask" ;;
    /usr/bin/claude|/usr/lib/claude*|/opt/claude*) echo "os-package" ;;
    "") echo "not-found" ;;
    *) echo "other" ;;
  esac
}

claude_path=$(command -v claude 2>/dev/null || true)
claude_version=""
claude_real=""
if [ -n "$claude_path" ]; then
  claude_version=$(claude --version 2>/dev/null | head -n 1)
  claude_real=$(resolve "$claude_path")
fi
install=$(classify "$claude_real")

# The first `claude` on PATH can be a wrapper or shim (IDE terminals, cmux,
# corporate launchers). Walk every PATH entry and use the first one that
# resolves to a recognised install.
all_claude=""
if [ "$install" = "other" ]; then
  old_ifs=$IFS
  IFS=:
  for d in $PATH; do
    [ -n "$d" ] && [ -x "$d/claude" ] || continue
    r=$(resolve "$d/claude")
    c=$(classify "$r")
    entry="$(tilde "$d/claude")=$c"
    case " $all_claude " in *" $entry "*) continue ;; esac
    all_claude="$all_claude $entry"
    if [ "$install" = "other" ] && [ "$c" != "other" ]; then
      install="$c (behind a wrapper)"
      claude_real=$r
    fi
  done
  IFS=$old_ifs
fi

has_native="no"
if [ -e "$native_launcher" ] || [ -d "$native_versions" ]; then has_native="yes"; fi
has_legacy="no"
if [ -d "$legacy_local" ]; then has_legacy="yes"; fi
has_npm="no"
if command -v npm >/dev/null 2>&1; then
  npm_root=$(npm root -g 2>/dev/null || true)
  if [ -n "$npm_root" ] && [ -d "$npm_root/@anthropic-ai/claude-code" ]; then has_npm="yes"; fi
fi

# --- Report ------------------------------------------------------------------
echo "tempa-check-node v1"
echo "summary: node=${node_version:-none} node>=${MIN_MAJOR}=${node_ok} node_source=${node_source} claude_install=$(echo "$install" | cut -d' ' -f1) os=${os}/${arch}"
echo "---"
echo "os:                 ${os} ${osver} ${arch}"
echo "node path:          $(tilde "${node_path:-not found}")"
echo "node version:       ${node_version:-n/a}"
echo "node >= ${MIN_MAJOR}:         ${node_ok}"
echo "node source:        ${node_source}"
echo "node, minimal PATH: $(tilde "${min_node:-not found}") ${min_node_version}"
echo "claude path:        $(tilde "${claude_path:-not found}")"
echo "claude resolves to: $(tilde "${claude_real:-n/a}")"
echo "claude version:     ${claude_version:-n/a}"
echo "claude install:     ${install}"
if [ -n "$all_claude" ]; then
  echo "claude on PATH:    ${all_claude}"
fi
echo "native launcher:    ${has_native} (~/.local/bin/claude, ~/.local/share/claude/versions)"
echo "legacy local:       ${has_legacy} (~/.claude/local)"
echo "npm global package: ${has_npm} (@anthropic-ai/claude-code)"
