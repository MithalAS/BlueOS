#!/bin/sh

remove_old_address() {
    addresses=$(ip -4 -o addr show dev "${interface:?}" | awk -v address="$old_ip_address" '
        { split($4, parts, "/"); if (parts[1] == address) print $4 }
    ')
    for address in $addresses; do
        ip -4 addr del "$address" dev "$interface"
    done
}

case "${reason:-}" in
    BOUND|RENEW|REBIND|REBOOT|EXPIRE|FAIL|RELEASE|STOP)
        if [ -n "${old_ip_address:-}" ] && [ "$old_ip_address" != "${new_ip_address:-}" ]; then
            remove_old_address
            unset old_ip_address
        fi
        ;;
esac

env -u new_domain_name -u new_domain_search -u new_domain_name_servers /sbin/dhclient-script
status=$?

case "${reason:-}" in
    BOUND|RENEW|REBIND|REBOOT|TIMEOUT|EXPIRE|FAIL|RELEASE|STOP)
        timeout 20 /usr/blueos/venv/bin/python /home/pi/services/cable_guy/dhcp_dns.py
        ;;
esac

exit "$status"
