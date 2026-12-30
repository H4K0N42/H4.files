{ config, ... }:

{
  xdg.desktopEntries.netprio = {
    name = "Netprio";
    comment = "Bandwidth priorities and limits per program";
    exec = "bash ${config.home.homeDirectory}/H4.files/vibes/netprio/run.sh";
    icon = "${../../../../vibes/netprio/icon.svg}";
    terminal = false;
    type = "Application";
    categories = [ "Network" ];
    settings = {
      StartupWMClass = "netprio";
      Keywords = "bandwidth;netlimiter;limit;priority;";
    };
  };
}
