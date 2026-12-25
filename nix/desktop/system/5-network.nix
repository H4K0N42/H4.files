{ pkgs, ... }:
{
  networking = {
    hostName = "notoast";

    networkmanager.enable = true;
    networkmanager.plugins = with pkgs; [
      networkmanager-openvpn
    ];

    # Global resolved scope: only the local DNS at .150, and it owns ~local (below).
    # The FritzBox (.1) still reaches enp7s0 via DHCP as the general fallback,
    # but must never answer *.local — it returns empty NOERROR for h4k0n.local.
    nameservers = [ "192.168.178.150" ];

    interfaces.enp7s0.wakeOnLan.enable = true;

    firewall.enable = false;
  };

  services.resolved.settings.Resolve = {
    MulticastDNS = false;
    # resolved sends *.local only to mDNS unless a routing domain matches.
    # A matching routing domain also excludes all other scopes, so *.local
    # goes only to the global server (.150), never to the link's .1.
    Domains = [ "~local" ];
  };

  hardware.bluetooth.enable = true;
  hardware.bluetooth.powerOnBoot = true;

  services.blueman.enable = true;

}
