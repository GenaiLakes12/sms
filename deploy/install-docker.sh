#!/usr/bin/env bash
# Install Docker Engine with the Compose and Buildx plugins on Amazon Linux 2023 or Ubuntu.
# Usage on the EC2 instance:  bash deploy/install-docker.sh   (then log out and back in)
set -euo pipefail

. /etc/os-release

case "${ID}" in
  amzn)
    sudo dnf install -y docker git
    sudo systemctl enable --now docker

    arch="$(uname -m)"  # x86_64 or aarch64
    case "${arch}" in
      x86_64) buildx_arch=amd64 ;;
      aarch64) buildx_arch=arm64 ;;
      *) echo "unsupported architecture: ${arch}" >&2; exit 1 ;;
    esac

    plugins=/usr/local/lib/docker/cli-plugins
    tmp="$(mktemp -d)"
    trap 'rm -rf "${tmp}"' EXIT
    sudo mkdir -p "${plugins}"

    # Docker Compose plugin (checksum verified)
    compose_file="docker-compose-linux-${arch}"
    compose_url="https://github.com/docker/compose/releases/latest/download"
    curl -fsSL -o "${tmp}/${compose_file}" "${compose_url}/${compose_file}"
    curl -fsSL -o "${tmp}/${compose_file}.sha256" "${compose_url}/${compose_file}.sha256"
    (cd "${tmp}" && sha256sum -c "${compose_file}.sha256")
    sudo install -m 0755 "${tmp}/${compose_file}" "${plugins}/docker-compose"

    # Buildx plugin, used by "docker compose build" (checksum verified)
    buildx_version="$(curl -fsSL https://api.github.com/repos/docker/buildx/releases/latest \
      | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n 1)"
    buildx_file="buildx-${buildx_version}.linux-${buildx_arch}"
    buildx_url="https://github.com/docker/buildx/releases/download/${buildx_version}"
    curl -fsSL -o "${tmp}/${buildx_file}" "${buildx_url}/${buildx_file}"
    curl -fsSL -o "${tmp}/checksums.txt" "${buildx_url}/checksums.txt"
    (cd "${tmp}" && grep " \*\?${buildx_file}\$" checksums.txt | sha256sum -c -)
    sudo install -m 0755 "${tmp}/${buildx_file}" "${plugins}/docker-buildx"
    ;;
  ubuntu | debian)
    # Docker's official repository: installs docker-ce with the compose and buildx plugins.
    curl -fsSL https://get.docker.com | sudo sh
    sudo systemctl enable --now docker
    ;;
  *)
    echo "unsupported OS '${ID}'; see https://docs.docker.com/engine/install/" >&2
    exit 1
    ;;
esac

sudo usermod -aG docker "${USER}"
sudo docker --version
sudo docker compose version
echo "Done. Log out and back in so ${USER} can run docker without sudo."
