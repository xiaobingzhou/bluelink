#!/bin/sh
# 生成前端 HTTPS 自签证书（含本机 IP 的 SAN）。
#
# 用法：
#   sh gen_certs.sh                                   # 只含 localhost/127.0.0.1
#   BLUELINK_IPS="192.168.1.14 172.30.128.1" sh gen_certs.sh
#
# 在仓库里运行时输出到 client/web/certs/；在独立前端包里运行时输出到包内 certs/。
# 私钥不入库（见 .gitignore），也不应打进公开压缩包。

set -e
DIR=$(cd "$(dirname "$0")" && pwd)
if [ -d "$DIR/../web" ]; then
    OUT="$DIR/../client/web/certs"
else
    OUT="$DIR/certs"
fi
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
