{ pkgs, ... }:

{
  # hardware.printers.ensurePrinters = [
  #   {
  #     name = "hp-m283fdw";
  #     deviceUri = "socket://192.168.178.78";
  #     model = "HP/hp-color_laserjet_pro_mfp_m277-ps.ppd.gz";
  #   }
  # ];

  hardware = {
    sane = {
      enable = true;
      extraBackends = [
        pkgs.hplipWithPlugin
        pkgs.sane-airscan
      ];
    };

    maccel = {
      enable = true;
      enableCli = true;
      parameters = {
        sensMultiplier = 0.6;
        inputDpi = 1600.0;
        mode = "no_accel";

        # decayRate = 0.3;
        # offset = 0.5;
        # limit = 1.8;
      };
    };

    i2c.enable = true;
  };

  # OpenRGB scans for devices only once at startup. If USB is slow to come up it
  # finds nothing and the lights stay on their built-in rainbow, so wait for all
  # interfaces of keyboard, mouse, mousepad and mainboard controller (at most 20 s).
  systemd.services.openrgb.preStart = ''
    for _ in $(seq 200); do
      missing=0
      for want in 1E7D:2FEE=4 1E7D:2E2C=2 1532:0C04=2 0B05:19AF=1; do
        set -- /sys/bus/hid/devices/*:''${want%=*}.*/hidraw/hidraw*
        [ -e "$1" ] && [ "$#" -ge "''${want#*=}" ] || missing=1
      done
      [ "$missing" = 0 ] && break
      sleep 0.1
    done
  '';
  systemd.services.openrgb.serviceConfig.InaccessiblePaths = "-/sys/bus/i2c";
  systemd.services.openrgb.restartIfChanged = false;
  services.udev.extraRules = ''
    SUBSYSTEMS=="usb|hidraw", ATTRS{idVendor}=="0d8c", ATTRS{idProduct}=="0135", TAG+="uaccess", TAG+="CMEDIA_Q9_1"
    SUBSYSTEMS=="usb|hidraw", ATTRS{idVendor}=="1532", ATTRS{idProduct}=="0c04", TAG+="uaccess", TAG+="RAZER_Firefly_V2"
    SUBSYSTEMS=="usb|hidraw", ATTRS{idVendor}=="1532", ATTRS{idProduct}=="0528", TAG+="uaccess", TAG+="RAZER_BlackShark_V2_Pro"
    SUBSYSTEMS=="usb|hidraw", ATTRS{idVendor}=="256c", ATTRS{idProduct}=="006d", TAG+="uaccess", TAG+="GAOMON_Tablet"
    SUBSYSTEMS=="usb|hidraw", ATTRS{idVendor}=="1050", ATTRS{idProduct}=="0407", TAG+="uaccess", TAG+="Yubico_YubiKey"
    SUBSYSTEMS=="usb|hidraw", ATTRS{idVendor}=="0b05", ATTRS{idProduct}=="19af", TAG+="uaccess", TAG+="Asus_AURA_LED_Controller"

    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0060", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0063", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="006c", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="006d", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0080", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0084", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0086", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="008f", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0090", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00b3", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="009a", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00a5", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00b8", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00b9", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00ba", MODE="0660", TAG+="uaccess"
    SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00c6", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0060", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0063", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="006c", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="006d", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0080", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0084", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0086", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="008f", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="0090", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00b3", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="009a", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00a5", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00b8", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00b9", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00ba", MODE="0660", TAG+="uaccess"
    KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0fd9", ATTRS{idProduct}=="00c6", MODE="0660", TAG+="uaccess"

    SUBSYSTEM=="i2c-dev", MODE="0666"
    KERNEL=="i2c-[0-9]*", MODE="0666"

  '';

  fileSystems."/mnt/ssd" = {
    device = "/dev/disk/by-uuid/2E447A3E447A093B";
    fsType = "ntfs3";
    options = [
      # "defaults"
      "noauto" # Don't mount at boot
      "x-systemd.automount" # Mount on first access
      "uid=1000"
      "gid=100"
      "dmask=007"
      "fmask=007"
      "nofail"
      "force"
    ];
  };

  fileSystems."/mnt/hdd" = {
    device = "/dev/disk/by-uuid/D29C58169C57F407";
    fsType = "ntfs3";
    options = [
      # "defaults"
      "noauto" # Don't mount at boot
      "x-systemd.automount" # Mount on first access
      "x-systemd.device-timeout=0"
      "uid=1000"
      "gid=100"
      "dmask=007"
      "fmask=007"
      "nofail"
    ];
  };

  fileSystems."/mnt/nfs" = {
    device = "192.168.178.150:/";
    fsType = "nfs";
    options = [
      "rw" # read/write
      "x-systemd.automount"
      "noatime"
      "vers=4"
      "nofail"
      "_netdev"
      "hard"
    ];
  };

}
