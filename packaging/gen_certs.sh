#!/bin/sh
# 生成前端 HTTPS 自签证书（含本机 IP 的 SAN）。
#
# 用法：
#   sh gen_certs.sh                                   # 只含 localhost/127.0.0.1
#   BLUELINK_IPS="192.168.1.14 172.30.128.1" sh gen_certs.sh
#
# 证书输出到 web/certs/（私钥不入库，见 .gitignore）。

set -e
DIR=$(cd "$(dirname "$0")" && pwd)
OUT="$DIR/../web/certs"
mkdir -p "$OUT"

IPS="${BLUELINK_IPS:-}"
SAN="DNS:localhost,IP:127.0.0.1"
for ip in $IPS; do
    SAN="$SAN,IP:$ip"
done

MSYS_NO_PATHCONV=1 openssl req -x509 -newkey rsa:2048 \
    -keyout "$OUT/key.pem" -out "$OUT/cert.pem" \
    -days 3650 -nodes -subj "/CN=BlueLink" \
    -addext "subjectAltName=$SAN" 2>/dev/null

echo "证书已生成: $OUT"
echo "SAN: $SAN"
