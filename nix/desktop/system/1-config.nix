{
  lib,
  pkgs,
  unstable,
  inputs,
  ...
}:
{
  users = {
    users.hagen = {
      isNormalUser = true;
      description = "Hagen";
      extraGroups = [
        "networkmanager"
        "wheel"
        "davfs2"
        "input"
        "docker"
        "video"
        "gamemode"
        "libvirtd"
        "libvirt"
        "qemu-libvirtd"
        "kvm"
        "lp"
        "dialout"
        "maccel"
        "nextcloud"
        "i2c"
      ];
    };
    groups.nextcloud = {
      gid = 33;
    };
  };

  security.polkit.enable = true;
  security.rtkit.enable = true; # Pipewire
  xdg.portal = {
    enable = true;
    extraPortals = [
      pkgs.xdg-desktop-portal-gtk
      pkgs.xdg-desktop-portal-gnome
    ];
    config = {
      common = {
        default = [
          "gnome"
          "gtk"
        ];
        "org.freedesktop.impl.portal.Access" = [ "gtk" ];
        "org.freedesktop.impl.portal.Notification" = [ "gtk" ];
        "org.freedesktop.impl.portal.Secret" = [ "gnome-keyring" ];
      };
    };
  };

  qt = {
    enable = true;
    style = "adwaita-dark";
  };

  nixpkgs.config = {
    allowUnfree = true;
  };

  nixpkgs.overlays = [
    (final: prev: { linux-firmware = unstable.linux-firmware; })
    # inputs.millennium.overlays.default
  ];

  nix = {
    settings = {
      experimental-features = [
        "nix-command"
        "flakes"
      ];
      trusted-users = [
        "root"
        "hagen"
      ];
      substituters = [
        # "https://cache.garnix.io" RIP garnix
        "https://cache.lantian.pub/lantian"
        "https://vicinae.cachix.org"
      ];
      trusted-public-keys = [
        # "cache.garnix.io:CTFPyKSLcx5RMJKfLo5EEPUObbA78b0YQ2DTCJXqr9g="
        "lantian:WVGO7vsRMSEN+h7Lp7kv6SAmrkEXgUGbbXm7jMDjBuQ="
        "vicinae.cachix.org-1:1kDrfienkGHPYbkpNj1mWTr7Fm1+zcenzgTizIcI3oc="
      ];
    };
  };

  services.clamav = {
    daemon.enable = false;
    updater.enable = false;
    fangfrisch.enable = false;
  };

  systemd.tmpfiles.rules = [
    "L+ /usr/local/bin/bw - - - - ${lib.getExe' pkgs.bitwarden-cli "bw"}"
  ];
}
