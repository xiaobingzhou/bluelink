#!/bin/bash
# BlueLink BLE 连接管理：列出连接 / 断开指定设备 / 断开所有非 BlueLink 连接。
# 由 root 运行（sudoers 授权 admin 免密执行），供控制台调用。
set -u
ADAPTER="${BLUELINK_ADAPTER_NAME:-hci0}"
ACTION="${1:-list}"
BLUELINK_UUID="7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f"

# 读取当前 LE 连接，输出 "handle address" 列表
le_conns() {
  hcitool -i "$ADAPTER" con 2>/dev/null | awk '/LE /{print $4, $2}'
}

# 判断某地址是否暴露 BlueLink GATT 服务
is_bluelink() {
  local addr="$1" dev
  dev="/org/bluez/hci0/dev_$(echo "$addr" | tr ':' '_')"
  dbus-send --system --print-reply --dest=org.bluez "$dev" \
    org.freedesktop.DBus.ObjectManager.GetManagedObjects >/dev/null 2>&1 || true
  for s in $(dbus-send --system --print-reply --dest=org.bluez "$dev" \
      org.freedesktop.DBus.Introspectable.Introspect 2>/dev/null \
      | grep -oE 'service[0-9]+'); do
    local u
    u=$(dbus-send --system --print-reply --dest=org.bluez "$dev/$s" \
        org.freedesktop.DBus.Properties.Get string:org.bluez.GattService1 string:UUID 2>/dev/null \
        | grep -o "$BLUELINK_UUID" | head -1)
    [ -n "$u" ] && return 0
  done
  return 1
}

disconn_handle() {
  local handle="$1"
  # HCI Disconnect: OGF 0x02 OCF 0x0006, handle + reason 0x05
  hcitool -i "$ADAPTER" cmd 0x02 0x0006 "$handle" 0x05 >/dev/null 2>&1
}

case "$ACTION" in
  list)
    echo "handle address bluelink"
    while read -r h a; do
      [ -z "$h" ] && continue
      if is_bluelink "$a"; then b=1; else b=0; fi
      echo "$h $a $b"
    done < <(le_conns)
    ;;
  disconnect)
    HANDLE="${2:-}"
    [ -z "$HANDLE" ] && { echo "usage: $0 disconnect <handle>"; exit 1; }
    disconn_handle "$HANDLE"
    ;;
  disconnect-foreign)
    # 断开所有非 BlueLink 的 LE 连接（保留 BlueLink 客户端）
    n=0
    while read -r h a; do
      [ -z "$h" ] && continue
      if ! is_bluelink "$a"; then
        disconn_handle "$h" && n=$((n+1))
      fi
    done < <(le_conns)
    echo "disconnected=$n"
    ;;
  *)
    echo "usage: $0 {list|disconnect <handle>|disconnect-foreign}"
    exit 1
    ;;
esac
