# nix build --impure --expr 'import ./test.nix { pkgs = import <nixpkgs> { }; }'
{ pkgs }:

let
  python = "${pkgs.python3}/bin/python3";
  client = pkgs.writeText "client.py" ''
    import json, socket, sys
    link = socket.socket(socket.AF_UNIX)
    link.connect("/run/netprio/socket")
    lines = link.makefile()
    lines.readline()
    lines.readline()
    for command in sys.argv[1:]:
        link.sendall(command.encode() + b"\n")
        answer = lines.readline()
    print(lines.readline() if len(sys.argv) < 2 else answer)
  '';
  niri = pkgs.writeText "niri.py" ''
    import json, socket, subprocess, time
    server = socket.socket(socket.AF_UNIX)
    server.bind("/run/user/1000/niri.wayland-1.1.sock")
    server.listen()
    link = server.accept()[0]
    link.recv(100)
    steam = subprocess.Popen(["steam", "-s", "-p", "7001"])
    window = {"id": 1, "pid": steam.pid, "app_id": "steam", "is_focused": True}
    link.sendall(b'{"Ok":"Handled"}\n' + json.dumps({"WindowsChanged": {"windows": [window]}}).encode() + b"\n")
    time.sleep(12)
    link.sendall(b'{"WindowFocusChanged":{"id":null}}\n')
    time.sleep(60)
  '';
  # The parent creates the socket and ends, the child uses it.
  heir = pkgs.writeText "heir.py" ''
    import os, socket, time
    link = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    link.sendto(b"x", ("203.0.113.1", 9))
    time.sleep(3)
    if os.fork():
        os._exit(0)
    for _ in range(1500):
        link.sendto(bytes(1000), ("203.0.113.1", 9))
        time.sleep(0.01)
  '';
  # Renews its numbers every three seconds, like the real one.
  fritzbox = pkgs.writeText "fritzbox.py" ''
    import http.server, threading, time
    numbers = [0, 0]

    def count():
        while True:
            for i, device in enumerate(("eth1", "eth2")):
                numbers[i] = int(open(f"/sys/class/net/{device}/statistics/tx_bytes").read())
            time.sleep(3)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            values = {
                "NewX_AVM_DE_TotalBytesReceived64": numbers[0],
                "NewX_AVM_DE_TotalBytesSent64": numbers[1],
                "NewX_AVM_DE_WANAccessType": "DSL",
                "NewX_AVM_DE_Layer1DownstreamMaxBitRate64": 105_000_000,
                "NewX_AVM_DE_Layer1UpstreamMaxBitRate64": 21_000_000,
            }
            body = "".join(f"<{name}>{value}</{name}>\n" for name, value in values.items()).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    threading.Thread(target=count, daemon=True).start()
    http.server.HTTPServer(("", 49000), Handler).serve_forever()
  '';

  nodes.server = {
    virtualisation.vlans = [ 2 ];
    networking.firewall.enable = false;
    networking.interfaces.eth1.ipv4.addresses = [
      {
        address = "203.0.113.1";
        prefixLength = 24;
      }
      {
        address = "1.1.1.1";
        prefixLength = 32;
      }
      {
        address = "1.0.0.1";
        prefixLength = 32;
      }
      {
        address = "9.9.9.9";
        prefixLength = 32;
      }
    ];
    networking.interfaces.eth1.ipv4.routes = [
      {
        address = "198.51.100.0";
        prefixLength = 24;
        via = "203.0.113.254";
      }
    ];
    systemd.services = builtins.listToAttrs (
      map
        (port: {
          name = "iperf${toString port}";
          value = {
            wantedBy = [ "multi-user.target" ];
            serviceConfig.ExecStart = "${pkgs.iperf3}/bin/iperf3 -s -p ${toString port}";
            serviceConfig.Restart = "always";
          };
        })
        [
          5201
          5202
          5203
        ]
    );
  };

  # The slow line with a queue that is far too long, like a home router.
  nodes.router = {
    virtualisation.vlans = [
      1
      2
    ];
    networking.firewall.enable = false;
    boot.kernel.sysctl."net.ipv4.ip_forward" = 1;
    boot.kernelModules = [ "sch_tbf" ];
    networking.interfaces.eth1.ipv4.addresses = [
      {
        address = "198.51.100.254";
        prefixLength = 24;
      }
    ];
    networking.interfaces.eth2.ipv4.addresses = [
      {
        address = "203.0.113.254";
        prefixLength = 24;
      }
    ];
    networking.interfaces.eth2.ipv4.routes =
      map
        (address: {
          inherit address;
          prefixLength = 32;
          via = "203.0.113.1";
        })
        [
          "1.1.1.1"
          "1.0.0.1"
          "9.9.9.9"
        ];
  };

  nodes.neighbour = {
    virtualisation.vlans = [ 1 ];
    networking.firewall.enable = false;
    networking.interfaces.eth1.ipv4.addresses = [
      {
        address = "198.51.100.3";
        prefixLength = 24;
      }
    ];
    networking.interfaces.eth1.ipv4.routes = [
      {
        address = "203.0.113.0";
        prefixLength = 24;
        via = "198.51.100.254";
      }
    ];
    environment.systemPackages = [ pkgs.iperf3 ];
  };

  nodes.pc = {
    imports = [ ../../nix/desktop/system/vibes/netprio.nix ];
    virtualisation.vlans = [ 1 ];
    networking.firewall.enable = false;
    networking.interfaces.eth1.ipv4.addresses = [
      {
        address = "198.51.100.2";
        prefixLength = 24;
      }
    ];
    networking.interfaces.eth1.ipv4.routes = [
      {
        address = "203.0.113.0";
        prefixLength = 24;
        via = "198.51.100.254";
      }
    ]
    ++
      map
        (address: {
          inherit address;
          prefixLength = 32;
          via = "198.51.100.254";
        })
        [
          "1.1.1.1"
          "1.0.0.1"
          "9.9.9.9"
        ];
    users.users.hagen.isNormalUser = true;
    environment.systemPackages = [
      pkgs.iperf3
      pkgs.jq
      (pkgs.runCommand "programs" { } ''
        mkdir -p $out/bin
        for name in steam obs browser; do cp ${pkgs.iperf3}/bin/iperf3 $out/bin/$name; done
      '')
    ];
  };

  setup = ''
    import json

    slowed = {}

    def command(*parts):
        words = " ".join("'" + json.dumps(part) + "'" for part in parts)
        return json.loads(pc.succeed(f"${python} ${client} {words}"))

    def measure(*loads, seconds=20):
        """Runs (program, port, extra arguments) at the same time and returns their speed in Mbit/s."""
        global slowed
        for program, port, extra in loads:
            pc.execute(f"{program} -c 203.0.113.1 -p {port} -t {seconds} -O 4 -J {extra} >/tmp/{program}.json 2>/tmp/{program}.log &")
        pc.sleep(seconds - 2)
        slowed = {app["key"]: app["slowed"] for app in command()["apps"]}
        print("RESULT slowed", {program: slowed[program] for program, _, _ in loads})
        pc.sleep(9)
        found = {}
        for program, _, _ in loads:
            result = json.loads(pc.succeed(f"cat /tmp/{program}.json"))
            found[program] = round(result["end"]["sum_received"]["bits_per_second"] / 1e6, 1)
        print("RESULT", found)
        return found

    def ping():
        return float(pc.succeed("ping -c 20 -i 0.2 1.1.1.1 | tail -1").split("/")[4])

    start_all()
    server.wait_for_unit("multi-user.target")
    router.wait_for_unit("multi-user.target")
    for device, rate in (("eth1", 100), ("eth2", 20)):
        router.succeed(f"tc qdisc add dev {device} root tbf rate {rate}mbit burst 64k limit {rate * 25000}")
    neighbour.wait_until_succeeds("ping -c 1 -W 1 203.0.113.1")
    pc.wait_for_unit("netprio.service")
    pc.wait_for_file("/run/netprio/socket")
    pc.wait_until_succeeds("tc filter show dev eth1 ingress | grep netprio0")
    pc.sleep(17)
    print(pc.succeed("journalctl -u netprio --no-pager; tc qdisc show"))
  '';

  test =
    name: script:
    pkgs.testers.runNixOSTest {
      name = "netprio-${name}";
      inherit nodes;
      testScript = setup + script;
    };
in
# The parts do not depend on each other, so Nix can run them at the same time.
pkgs.linkFarm "netprio" (
  builtins.mapAttrs test {
    speeds = ''
      with subtest("the speed of the line is found and the ping stays low"):
          pc.execute("browser -c 203.0.113.1 -p 5201 -t 60 -R -P 4 >/dev/null 2>&1 &")
          pc.sleep(40)
          delay = ping()
          state = command()
          print("RESULT line", state["line"], "ping", delay)
          assert 80e6 < state["line"]["rates"][0] < 112e6
          assert delay < 25
          pc.sleep(25)

      with subtest("downloads: low makes room for normal"):
          speed = measure(("steam", 5201, "-R -P 8"), ("browser", 5202, "-R"))
          assert speed["browser"] > 5 * speed["steam"], speed
          assert slowed["steam"][0] > 0.7, slowed

      with subtest("normal keeps its share next to a greedy high"):
          command({"cmd": "rule", "app": "steam", "priority": "high"})
          speed = measure(("steam", 5201, "-R -P 8"), ("browser", 5202, "-R"))
          command({"cmd": "rule", "app": "steam", "priority": "low"})
          assert speed["browser"] > 3.5 and speed["steam"] > 5 * speed["browser"], speed

      with subtest("critical takes everything it can use"):
          command({"cmd": "rule", "app": "steam", "priority": "critical"})
          speed = measure(("steam", 5201, "-R -P 8"), ("browser", 5202, "-R"))
          command({"cmd": "rule", "app": "steam", "priority": "low"})
          assert speed["steam"] > 80 and speed["browser"] < 2, speed

      with subtest("low gets everything while nobody else wants it"):
          assert measure(("steam", 5201, "-R -P 8"))["steam"] > 65
          assert slowed["steam"] == [None, None], slowed

      with subtest("uploads: critical, normal and low"):
          measure(("browser", 5201, "-P 4"), seconds=40)
          speed = measure(("steam", 5201, "-P 8"), ("obs", 5202, "-b 8M"), ("browser", 5203, "-P 4"))
          assert speed["obs"] > 7, speed
          assert speed["browser"] > 5 * speed["steam"], speed
          assert slowed["steam"][1] > 0.7 and slowed["obs"] == [None, None], slowed

      with subtest("usage and cleanup"):
          usage = command({"cmd": "usage", "period": "month"})
          print("RESULT", usage)
          down = {app["key"]: app["down"] for app in usage["apps"]}
          assert 5e8 < down["browser"] < 2e9 and down.get("#system", 0) < 0.1 * down["browser"], down
          print("RESULT", pc.succeed("systemctl show netprio -p CPUUsageNSec -p MemoryCurrent"))
          pc.succeed("systemctl stop netprio")
          pc.fail("ip link show netprio0")
          pc.fail("tc qdisc show dev eth1 | grep -E 'htb|clsact'")
          print(pc.succeed("journalctl -u netprio --no-pager | tail -40"))
    '';
    rules = ''
      with subtest("the focused window is high"):
          def priorities():
              return {app["key"]: app["effective"] for app in command()["apps"]}

          assert priorities()["steam"] == "low"
          pc.succeed("mkdir -p /run/user/1000; mount -t tmpfs tmpfs /run/user/1000; chown hagen /run/user/1000")
          pc.execute("${python} ${niri} >/dev/null 2>&1 &")
          pc.sleep(8)
          assert priorities()["steam"] == "high", priorities()
          pc.succeed("tc class show dev netprio0 | grep 'prio 2'")
          pc.sleep(10)
          assert priorities()["steam"] == "low", priorities()

      with subtest("limits"):
          command({"cmd": "rule", "app": "browser", "down": 10_000_000, "up": 3_000_000})
          assert 8 < measure(("browser", 5201, "-R -P 3"), seconds=10)["browser"] < 11
          assert slowed["browser"][0] and not slowed["browser"][1], slowed
          assert 2 < measure(("browser", 5201, ""), seconds=10)["browser"] < 3.6

      with subtest("blocking"):
          command({"cmd": "rule", "app": "browser", "down": None, "up": None, "blocked": True})
          pc.fail("timeout 6 browser -c 203.0.113.1 -p 5201 -t 2")
          assert "busy" not in pc.execute("steam -c 203.0.113.1 -p 5201 -t 2 2>&1")[1]
          command({"cmd": "rule", "app": "browser", "blocked": False})
          pc.succeed("browser -c 203.0.113.1 -p 5201 -t 2")

      with subtest("connections from before the start, and accepted ones"):
          pc.execute("steam -c 203.0.113.1 -p 5203 -t 60 -R >/dev/null 2>&1 &")
          pc.execute("obs -s -p 7000 >/dev/null 2>&1 &")
          pc.sleep(2)
          pc.succeed("systemctl restart netprio")
          pc.wait_for_file("/run/netprio/socket")
          pc.sleep(9)
          rate = {app["key"]: app["rate"][0] for app in command()["apps"]}
          assert rate["steam"] > 2e7, rate
          server.execute("${pkgs.iperf3}/bin/iperf3 -c 198.51.100.2 -p 7000 -t 20 >/dev/null 2>&1 &")
          pc.sleep(15)
          rate = {app["key"]: app["rate"][0] for app in command()["apps"]}
          print("RESULT", rate)
          assert rate["obs"] > 5 * rate["steam"], rate
          pc.sleep(40)

      with subtest("an inherited connection keeps its program, and ended programs are not running"):
          def heir():
              return next(app for app in command()["apps"] if app["key"] == "heir")

          pc.succeed("ln -s ${heir} /tmp/heir.py")
          pc.execute("${python} /tmp/heir.py >/dev/null 2>&1 &")
          pc.sleep(12)
          assert heir()["running"] and heir()["rate"][1] > 300_000, heir()
          pc.sleep(14)
          assert not heir()["running"], heir()
          assert "unknown" not in [app["key"] for app in command()["apps"]]
    '';
    failures = ''
      with subtest("a hanging or crashed service comes back"):
          for signal, patience in (("STOP", 30), ("KILL", 15)):
              before = pc.succeed("systemctl show netprio -p MainPID --value").strip()
              pc.succeed(f"kill -{signal} {before}")
              pc.wait_until_succeeds(
                  f"systemctl is-active netprio && test $(systemctl show netprio -p MainPID --value) != {before}",
                  timeout=patience,
              )
              pc.wait_until_succeeds("tc filter show dev eth1 ingress | grep netprio0", timeout=5)
              assert command()["line"]["device"] == "eth1"

      with subtest("without the service nothing is slowed down"):
          pc.succeed("systemctl kill -s KILL netprio; sleep 1")
          pc.fail("tc qdisc show dev eth1 | grep -E 'htb|clsact'")
          pc.wait_until_succeeds("tc filter show dev eth1 ingress | grep netprio0", timeout=10)

      with subtest("a lost virtual device does not cut off the internet"):
          pc.succeed("ip link del netprio0")
          pc.wait_until_succeeds("tc filter show dev eth1 ingress | grep netprio0 && ping -c 1 -W 1 1.1.1.1", timeout=20)

      with subtest("a tc that fails for a moment does not cut off the internet"):
          pc.succeed("mount --bind ${pkgs.coreutils}/bin/false $(readlink -f $(command -v tc))")
          pc.succeed("ip link add dummy7 type dummy; ip link del dummy7; sleep 4")
          pc.succeed("ping -c 3 -W 1 1.1.1.1")
          pc.succeed("umount $(readlink -f $(command -v tc))")
          pc.wait_until_succeeds("tc filter show dev eth1 ingress | grep netprio0", timeout=20)
          pc.succeed("ping -c 3 -W 1 1.1.1.1")

      with subtest("a VPN becomes the shaped connection"):
          router.succeed("ip link add vpn type wireguard; ip addr add 10.9.0.1/24 dev vpn; ip link set vpn up")
          pc.succeed("ip link add vpn type wireguard; ip addr add 10.9.0.2/24 dev vpn")
          keys = {}
          for name, machine in (("pc", pc), ("router", router)):
              machine.succeed("umask 77; ${pkgs.wireguard-tools}/bin/wg genkey > /root/key")
              keys[name] = machine.succeed("${pkgs.wireguard-tools}/bin/wg pubkey < /root/key").strip()
          router.succeed(f"${pkgs.wireguard-tools}/bin/wg set vpn listen-port 5555 private-key /root/key peer {keys['pc']} allowed-ips 10.9.0.2/32")
          pc.succeed(f"${pkgs.wireguard-tools}/bin/wg set vpn private-key /root/key peer {keys['router']} endpoint 198.51.100.254:5555 allowed-ips 0.0.0.0/0")
          server.succeed("ip route add 10.9.0.0/24 via 203.0.113.254")
          pc.succeed("ip link set vpn up; ip route del 203.0.113.0/24; for t in 203.0.113.0/24 1.1.1.1 1.0.0.1 9.9.9.9; do ip route replace $t dev vpn; done")
          pc.wait_until_succeeds("tc filter show dev vpn ingress | grep netprio0", timeout=20)
          pc.fail("tc qdisc show dev eth1 | grep -E 'htb|clsact'")
          pc.sleep(15)
          speed = measure(("steam", 5201, "-R -P 8"), ("browser", 5202, "-R"), seconds=30)
          print("RESULT", command()["line"], pc.succeed("tc -s class show dev netprio0; tc -s filter show dev vpn ingress; ip -s link show netprio0"))
          assert speed["browser"] > 5 * speed["steam"], speed
          pc.succeed("ip link del vpn; ip route add 203.0.113.0/24 via 198.51.100.254; ip route add 1.1.1.1 via 198.51.100.254")
          pc.wait_until_succeeds("tc filter show dev eth1 ingress | grep netprio0", timeout=20)
    '';
    neighbours = ''
      with subtest("low yields to another device in the home network"):
          router.execute("${python} ${fritzbox} >/dev/null 2>&1 &")
          router.wait_for_open_port(49000)
          pc.succeed("ip route replace default via 198.51.100.254")
          pc.wait_until_succeeds("${python} ${client} | jq -e .line.router", timeout=20)
          pc.sleep(2)
          line = command()["line"]
          assert line["rates"] == [99_750_000, 19_950_000] and line["known"] == [True, True], line
          pc.execute("steam -c 203.0.113.1 -p 5201 -t 110 -R -P 8 >/dev/null 2>&1 &")
          pc.sleep(25)

          def steam():
              state = command()
              print("RESULT", state["line"], pc.succeed("tc class show dev netprio0 classid 4e50:5"))
              return next(app for app in state["apps"] if app["key"] == "steam")

          alone = steam()
          assert alone["rate"][0] > 75e6 and not alone["yielding"], alone
          result = json.loads(neighbour.succeed("iperf3 -c 203.0.113.1 -p 5202 -t 30 -O 15 -R -J"))
          speed = result["end"]["sum_received"]["bits_per_second"] / 1e6
          beside = steam()
          print("RESULT neighbour", speed, "steam", beside["rate"])
          assert speed > 60 and beside["yielding"], beside
          others = command()["line"]["others"]
          assert others and others[0] > 30e6, others
          pc.sleep(22)
          after = steam()
          assert after["rate"][0] > 75e6 and not after["yielding"], after

      with subtest("switched off, it no longer yields"):
          pc.sleep(20)
          command({"cmd": "rule", "app": "steam", "yields": False})
          pc.execute("steam -c 203.0.113.1 -p 5201 -t 40 -R -P 8 >/dev/null 2>&1 &")
          pc.sleep(5)
          result = json.loads(neighbour.succeed("iperf3 -c 203.0.113.1 -p 5202 -t 20 -O 5 -R -J"))
          shared = result["end"]["sum_received"]["bits_per_second"] / 1e6
          print("RESULT shared", shared)
          assert shared < 0.93 * speed and not steam()["yielding"], shared
    '';
  }
)
