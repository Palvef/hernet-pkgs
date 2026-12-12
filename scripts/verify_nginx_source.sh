#!/bin/bash
set -euo pipefail

# Only the pinned release signers belong in the source verification keyring.
GNUPGHOME=$(mktemp -d)
export GNUPGHOME
trap 'rm -rf "$GNUPGHOME"' EXIT

import_signer() {
    local name=$1 expected=$2 key="$GNUPGHOME/$1.key" actual
    curl -fsS --retry 2 "https://nginx.org/keys/$name.key" -o "$key"
    actual=$(gpg --batch --show-keys --with-colons "$key" |
        awk -F: '$1=="pub" {primary=1} primary && $1=="fpr" {print $10; primary=0}')
    if [[ "$actual" != "$expected" ]]; then
        echo "Unexpected Nginx source key fingerprint for $name" >&2
        exit 1
    fi
    gpg --batch --import "$key"
}

import_signer pluknet D6786CE303D9A9022998DC6CC8464D549AF75C0A
import_signer arut 43387825DDB1BB97EC36BA5D007C8D7C15D87369
gpg --batch --no-auto-key-retrieve --verify nginx.tar.gz.asc nginx.tar.gz
