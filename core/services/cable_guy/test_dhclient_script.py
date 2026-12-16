import os
import subprocess
from pathlib import Path


def test_changed_lease_preserves_other_interface_addresses(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ip = bin_dir / "ip"
    ip.write_text(
        '#!/bin/sh\nif [ "$2" = "-o" ]; then\n'
        '  printf "2: eth0 inet 192.168.2.2/24\\n2: eth0 inet 192.0.2.2/24\\n"\n'
        'else\n  echo "$*" >> "$TEST_STATE/ip.log"\nfi\n',
        encoding="utf-8",
    )
    ip.chmod(0o755)
    stock = tmp_path / "stock"
    stock.write_text('#!/bin/sh\nprintf "%s" "${old_ip_address-unset}" > "$TEST_STATE/old"\n', encoding="utf-8")
    stock.chmod(0o755)
    source = (Path(__file__).parent / "dhclient-script.sh").read_text(encoding="utf-8")
    source = source.replace("/sbin/dhclient-script", str(stock))
    source = source.replace("/usr/blueos/venv/bin/python", "/bin/true")
    script = tmp_path / "dhclient-script"
    script.write_text(source, encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "TEST_STATE": str(tmp_path),
        "interface": "eth0",
        "reason": "RENEW",
        "old_ip_address": "192.0.2.2",
        "new_ip_address": "198.51.100.2",
    }
    subprocess.run(["sh", str(script)], env=env, check=True)
    assert (tmp_path / "ip.log").read_text(encoding="utf-8") == "-4 addr del 192.0.2.2/24 dev eth0\n"
    assert (tmp_path / "old").read_text(encoding="utf-8") == "unset"
