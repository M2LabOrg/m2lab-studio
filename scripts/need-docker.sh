#!/usr/bin/env bash
# Used by the Docker targets in the Makefile (make demo, make studio, make start...).
# Checks that Docker is installed and running, and explains what to do in plain words if not.
set -u

# Where Docker Desktop (and Homebrew) put the `docker` command on a Mac
for d in /usr/local/bin /opt/homebrew/bin "$HOME/.docker/bin" /Applications/Docker.app/Contents/Resources/bin; do
  case ":$PATH:" in *":$d:"*) ;; *) [ -x "$d/docker" ] && PATH="$PATH:$d" ;; esac
done
export PATH

no_docker_path() {
  cat <<'EOF'

  You don't need Docker to try M2Lab Studio. Two ways forward:

    1) Run it without Docker (easiest on a new Mac):

         make demo-local

       This sets up Python for you the first time (a few minutes),
       then opens Studio at http://localhost:5001/studio

    2) Or install Docker, then run `make demo` again:
         - Mac:   Docker Desktop, https://www.docker.com/products/docker-desktop/
                  (pick "Apple silicon" on an M-series Mac), or Colima (free, no app):
                  brew install colima docker docker-compose && colima start
         - Linux: Docker Engine with the Compose plugin, https://docs.docker.com/engine/install/

  More help: docs/studio/install.md

EOF
}

if ! command -v docker >/dev/null 2>&1; then
  echo ""
  echo "  Docker isn't installed on this computer (the 'docker' command wasn't found)."
  no_docker_path
  exit 1
fi

# Installed, but this Terminal window can't see it (usual right after installing Docker Desktop)
docker_dir=$(dirname "$(command -v docker)")
user_path=${M2LAB_USER_PATH:-}
if [ -n "$user_path" ]; then
  case ":$user_path:" in
    *":$docker_dir:"*) ;;
    *)
      echo ""
      echo "  Note: Docker is installed in $docker_dir, but this Terminal window can't find it yet,"
      echo "  so typing 'docker' yourself won't work. make found it anyway, so carrying on."
      echo "  To fix it for good, open a new Terminal window. If that doesn't help, run once:"
      echo "      echo 'export PATH=\"\$PATH:$docker_dir\"' >> ~/.zprofile"
      echo "  and open a new Terminal window."
      echo ""
      ;;
  esac
fi

if ! docker compose version >/dev/null 2>&1; then
  echo ""
  echo "  Docker is installed, but 'docker compose' isn't available."
  echo "  Docker Desktop includes it. With Colima or Homebrew, install it with: brew install docker-compose"
  echo "  (Homebrew then prints one line to add to ~/.docker/config.json so 'docker compose' finds it.)"
  no_docker_path
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo ""
  echo "  Docker is installed but isn't running (or you don't have permission to use it)."
  echo "  - Mac: open Docker Desktop and wait until it says \"Engine running\" (bottom left),"
  echo "    or, if you use Colima, run: colima start"
  echo "  - Linux: sudo systemctl start docker (and add yourself to the 'docker' group)"
  echo "  Then run the same command again."
  no_docker_path
  exit 1
fi
