{ lib, pkgs, ... }:
let
  source = ../../../../vibes/netprio/daemon;

  classifier =
    pkgs.runCommand "netprio-bpf"
      {
        nativeBuildInputs = [
          pkgs.rustc
          pkgs.bpf-linker
        ];
      }
      ''
        rustc --target bpfel-unknown-none --edition 2024 --crate-name netprio --crate-type bin \
          -C panic=abort -C opt-level=3 -C target-cpu=v3 -C debuginfo=2 \
          -C linker=bpf-linker -C link-arg=--btf -A non_upper_case_globals \
          -o $out ${source}/bpf/netprio.rs
      '';

  netpriod = pkgs.rustPlatform.buildRustPackage {
    name = "netpriod";
    src = lib.fileset.toSource {
      root = source;
      fileset = lib.fileset.unions [
        (source + "/Cargo.toml")
        (source + "/Cargo.lock")
        (source + "/src")
      ];
    };
    cargoLock.lockFile = source + "/Cargo.lock";
    env.NETPRIO_BPF = "${classifier}";
    meta.mainProgram = "netpriod";
  };
in
{
  boot.kernelModules = [
    "ifb"
    "sch_htb"
  ];

  networking.networkmanager.unmanaged = [ "interface-name:netprio0" ];

  systemd.services.netprio = {
    description = "Bandwidth priorities per program";
    wantedBy = [ "multi-user.target" ];
    after = [ "network.target" ];
    path = [ pkgs.iproute2 ];
    serviceConfig = {
      Type = "notify";
      ExecStart = "${lib.getExe netpriod} --user hagen";
      ExecStopPost = "${lib.getExe netpriod} --cleanup";
      Restart = "on-failure";
      RestartSec = 2;
      # A frozen process ignores every other signal.
      WatchdogSec = 10;
      WatchdogSignal = "SIGKILL";
      StateDirectory = "netprio";
      RuntimeDirectory = "netprio";
      ProtectHome = "read-only";
      ProtectSystem = "strict";
      PrivateTmp = true;
      NoNewPrivileges = true;
      PrivateDevices = true;
      ProtectClock = true;
      ProtectKernelModules = true;
      RestrictAddressFamilies = [
        "AF_INET"
        "AF_NETLINK"
        "AF_UNIX"
      ];
      RestrictNamespaces = true;
      RestrictRealtime = true;
      LockPersonality = true;
      MemoryDenyWriteExecute = true;
      CapabilityBoundingSet = [
        "CAP_BPF"
        "CAP_CHOWN"
        "CAP_DAC_OVERRIDE"
        "CAP_NET_ADMIN"
        "CAP_NET_RAW"
        "CAP_PERFMON"
        "CAP_SYS_PTRACE"
      ];
    };
  };
}
