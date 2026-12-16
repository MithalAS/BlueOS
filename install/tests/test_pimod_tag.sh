#!/usr/bin/env bash

set -eu

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEST_DIR=$(mktemp -d)
trap 'rm -f "$TEST_DIR/startup.json" "$TEST_DIR/urls"; rmdir "$TEST_DIR"' EXIT

export TEST_DIR REPO_ROOT
export BASE_IMAGE=test GITHUB_REPOSITORY=MithalAS/BlueOS REMOTE=https://example.invalid

curl()
{
    cp "$REPO_ROOT/bootstrap/startup.json.default" "$2"
    printf '%s\n' "$3" >> "$TEST_DIR/urls"
}
export -f curl

FROM() { :; }
PUMP() { :; }
INSTALL() { :; }
RUN()
{
    case "${3:-}" in
        *'mkdir -p /root/.config/blueos/bootstrap/'*)
            local command="${3//\/root\/.config\/blueos\/bootstrap/$TEST_DIR}"
            bash -c "$command"
            ;;
    esac
}

for VERSION in feature/cable-guy-openresolv master 1.4.5; do
    export VERSION
    # shellcheck source=/dev/null
    source "$REPO_ROOT/deploy/pimod/blueos.Pifile"
    expected="${VERSION##*/}"
    actual=$(jq -r '.core.tag' "$TEST_DIR/startup.json")
    [[ "$actual" == "$expected" ]] || {
        echo "Expected image tag '$expected', got '$actual'" >&2
        exit 1
    }
    grep -qFx "$REMOTE/$VERSION/bootstrap/startup.json.default" "$TEST_DIR/urls"

    export DOCKER_USER=example
    # shellcheck source=/dev/null
    source <(sed -n '/^BLUEOS_IMAGE_TAG=/,/^BLUEOS_FACTORY=/p' "$REPO_ROOT/install/install.sh")
    [[ "$BLUEOS_CORE" == "example/blueos-core:$expected" ]]
    [[ "$BLUEOS_BOOTSTRAP" == "example/blueos-bootstrap:$expected" ]]
done

echo "PASS: Pimod uses the full source ref and a matching Docker image tag."
