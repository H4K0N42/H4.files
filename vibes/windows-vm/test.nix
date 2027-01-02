# nix build --impure --expr 'import ./test.nix { pkgs = import <nixpkgs> { }; }'
{ pkgs }:

let
  disk = "disk/by-id/nvme-E15-1TB-PHISON-SSD-B47R_BE80071C1AD900181587";

  nodes.windows = {
    # Like Windows, which does not answer packets of connections from before a restart.
    networking.firewall.allowedTCPPorts = [ 445 ];
    networking.firewall.extraCommands = "iptables -I INPUT -p tcp ! --syn -m conntrack --ctstate NEW -j DROP";
    users.users.Hagen.isNormalUser = true;
    services.samba = {
      enable = true;
      settings = {
        global."map to guest" = "Bad Password";
        ssd = {
          path = "/srv";
          "read only" = "no";
          "force user" = "root";
          "guest ok" = "yes";
        };
      };
    };
    systemd.tmpfiles.rules = [ "f /srv/from-windows 0644 root root" ];
  };

  nodes.pc =
    { lib, nodes, ... }:
    {
      imports = [
        (import ../../nix/desktop/system/vibes/windows-vm.nix {
          inherit lib;
          pkgs = pkgs // {
            libvirt = pkgs.writeShellScriptBin "virsh" ''
              echo " vnet0 52:54:00:77:69:6e ipv4 ${nodes.windows.networking.primaryIPAddress}/24"
            '';
          };
        })
      ];
      systemd.services.windows-vm.enable = lib.mkForce false;
      networking.firewall.enable = false;
      boot.supportedFilesystems = [ "cifs" ];
      virtualisation.emptyDiskImages = [ 256 ];
      services.udev.extraRules = ''KERNEL=="vdb", SYMLINK+="${disk}"'';
      virtualisation.fileSystems."/mnt/ssd" = {
        device = "/dev/vdb";
        fsType = "ext4";
        options = [
          "noauto"
          "x-systemd.automount"
          "nofail"
        ];
      };
    };

  test =
    name: script:
    pkgs.testers.runNixOSTest {
      name = "windows-vm-${name}";
      inherit nodes;
      testScript =
        { nodes, ... }:
        ''
          hook = "${nodes.pc.virtualisation.libvirtd.hooks.qemu.windows-vm} windows"

          start_all()
          pc.wait_for_unit("multi-user.target")
          pc.succeed("mkfs.ext4 -q /dev/vdb", "udevadm settle", "test -b /dev/${disk}", "echo x > /mnt/ssd/from-linux")
        ''
        + script;
    };
in
pkgs.linkFarm "windows-vm" (
  builtins.mapAttrs test {
    exclusive = ''
      with subtest("Linux cannot mount the disk while the VM has it"):
          pc.succeed(f"{hook} prepare begin -")
          pc.fail("findmnt /mnt/ssd")
          pc.fail("systemctl start mnt-ssd.automount")
          pc.fail("systemctl start mnt-ssd.mount")
          pc.fail("test -e /mnt/ssd/from-linux")
          pc.succeed(f"{hook} release end -")
          pc.succeed("test -e /mnt/ssd/from-linux")

      with subtest("another VM is left alone"):
          pc.succeed(f"{hook.removesuffix('windows')} nixos prepare begin -")
          pc.succeed("findmnt -t ext4 /mnt/ssd")
    '';
    busy = ''
      with subtest("an open file stops the start"):
          pc.execute("tail -f /mnt/ssd/from-linux >/dev/null 2>&1 &")
          pc.sleep(1)
          assert "tail" in pc.fail(f"{hook} prepare begin - 2>&1")
          pc.succeed("test -e /mnt/ssd/from-linux", "pkill tail")

      with subtest("a copy of the mount in a sandbox stops the start"):
          pc.execute("unshare -m --propagation private sleep 1000 >/dev/null 2>&1 &")
          pc.sleep(1)
          assert "sleep" in pc.fail(f"{hook} prepare begin - 2>&1")
          pc.succeed("test -e /mnt/ssd/from-linux", "pkill sleep")
          pc.succeed(f"{hook} prepare begin -")
    '';
    share = ''
      windows.wait_for_unit("samba-smbd.service")
      password = "printf 'x\nx\n' | smbpasswd -s -a Hagen"
      windows.succeed(password)

      def start():
          pc.succeed(f"{hook} prepare begin -", f"{hook} started begin -")
          pc.wait_until_succeeds("findmnt -t cifs /mnt/ssd", timeout=20)
          pc.succeed("test -e /mnt/ssd/from-windows")

      def stop():
          seconds = float(pc.succeed(f"s=$(date +%s.%N); {hook} release end - >&2; echo $(date +%s.%N) $s | awk '{{print $1 - $2}}'"))
          print("RESULT seconds", seconds)
          assert seconds < 4, seconds
          assert pc.succeed("systemctl show windows-vm-share -p Result --value").strip() == "success"
          pc.succeed("test -e /mnt/ssd/from-linux", "findmnt -t ext4 /mnt/ssd")

      with subtest("the share is there while the VM runs, and open files are written at the end"):
          start()
          pc.execute("${pkgs.python3Minimal}/bin/python3 -c 'import time; f = open(\"/mnt/ssd/open\", \"w\", 1); print(\"x\" * 9000, file=f); time.sleep(1000)' >/dev/null 2>&1 &")
          pc.sleep(1)
          pc.succeed("systemctl stop windows-vm-share")
          windows.succeed("test $(stat -c %s /srv/open) = 9001")
          pc.execute("pkill python3")
          stop()

      with subtest("the share comes back after a restart of Windows"):
          start()
          windows.crash()
          windows.start()
          windows.wait_for_unit("samba-smbd.service")
          windows.succeed(password)
          pc.succeed("timeout -s KILL 45 stat /mnt/ssd/from-windows", timeout=60)
          stop()

      with subtest("a Windows that is already gone does not block the end"):
          start()
          windows.block()
          stop()
    '';
  }
)
