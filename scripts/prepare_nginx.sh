# Sourced by both module builds in /work with /etc/os-release loaded.
curl -fsS https://nginx.org/keys/nginx_signing.key -o nginx.key
gpg --show-keys --with-colons nginx.key | grep -F '573BFD6B3D8FBC641079A6ABABF5BD827BD9BF62' > /dev/null
gpg --dearmor < nginx.key > /usr/share/keyrings/nginx-build.gpg
printf 'deb [signed-by=/usr/share/keyrings/nginx-build.gpg] https://nginx.org/packages/mainline/%s %s nginx\n' "$ID" "$VERSION_CODENAME" > /etc/apt/sources.list.d/nginx.list
apt-get update
# Drain the full list so apt-cache cannot receive SIGPIPE under pipefail.
pv=$(apt-cache madison nginx | awk -v v="$NGINX_VERSION-" '!found && /nginx\.org\// && index($3,v)==1 {print $3; found=1}')
if [[ -z "$pv" || "$pv" != "${NGINX_PACKAGE_VERSION:?exact package version required}" ]]; then
 echo 'Official package changed or is unavailable; retry discovery before building' >&2
 exit 1
fi
export pv
printf '{"status":"available","distribution":"%s","nginx_package_version":"%s"}\n' "$VERSION_CODENAME" "$pv" > /out/availability.json
apt-get install -y --no-install-recommends "nginx=$pv"
nginx -V > /out/nginx-build.txt 2>&1
curl -fsS "https://nginx.org/download/nginx-$NGINX_VERSION.tar.gz" -o nginx.tar.gz
curl -fsS "https://nginx.org/download/nginx-$NGINX_VERSION.tar.gz.asc" -o nginx.tar.gz.asc
bash /repo/scripts/verify_nginx_source.sh
sha256sum nginx.tar.gz > /out/nginx-source.sha256
tar -xzf nginx.tar.gz
