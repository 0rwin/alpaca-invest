#!/usr/bin/env bash
# Installs the Alpaca CLI version the app is pinned to (see PINNED_CLI_VERSION).
set -euo pipefail
VERSION="v0.0.16"
if command -v go >/dev/null 2>&1; then
  go install "github.com/alpacahq/cli/cmd/alpaca@${VERSION}"
  echo "Installed to $(go env GOPATH)/bin/alpaca"
  "$(go env GOPATH)/bin/alpaca" version
else
  echo "Go is not installed. Install Go (https://go.dev/dl/) and re-run, or use:" >&2
  echo "  brew install alpacahq/tap/cli   (then check 'alpaca version' prints ${VERSION})" >&2
  exit 1
fi
