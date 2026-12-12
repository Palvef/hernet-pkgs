#!/bin/bash
set -euo pipefail
[[ -f /.dockerenv && -d /repo ]] || { echo 'Disposable container required' >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive
. /etc/os-release
: "${NGINX_VERSION:?NGINX_VERSION required}"
export NGINX_VERSION
mkdir -p /work /out
cd /work
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d
chmod 755 /usr/sbin/policy-rc.d
apt-get update
apt-get install -y --no-install-recommends build-essential ca-certificates curl gnupg git python3 libssl-dev libpcre2-dev zlib1g-dev dpkg-dev ffmpeg
. /repo/scripts/prepare_nginx.sh
commit=$(python3 -c 'import json; print(json.load(open("/repo/rtmp-sources.json"))["nginx-rtmp-module"]["commit"])')
git init nginx-rtmp-module
git -C nginx-rtmp-module fetch --depth=1 https://github.com/arut/nginx-rtmp-module.git "$commit"
git -C nginx-rtmp-module checkout --detach FETCH_HEAD
[[ $(git -C nginx-rtmp-module rev-parse HEAD) == "$commit" ]]
export SOURCE_DATE_EPOCH=$(git -C nginx-rtmp-module show -s --format=%ct HEAD)
git -C nginx-rtmp-module archive HEAD | sha256sum > /out/rtmp-source.sha256
cd "/work/nginx-$NGINX_VERSION"
python3 - <<'PY'
import shlex,subprocess
args=shlex.split(subprocess.check_output(['nginx','-V'],stderr=subprocess.STDOUT).decode().split('configure arguments: ',1)[1])
subprocess.run(['./configure',*args,'--add-dynamic-module=/work/nginx-rtmp-module'],check=True)
PY
make -j"$(nproc)" modules
python3 /repo/scripts/package_rtmp.py
apt-get install -y --no-install-recommends /out/*.deb
python3 /repo/tests/rtmp-live.py > /out/rtmp-live.txt 2>&1
(cd /out && sha256sum *.deb > SHA256SUMS)

tar -czf /out/iptv-nginx-config.tar.gz -C /repo/config iptv
