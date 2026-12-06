{ pkgs, ... }:
{
  services = {
    ollama = {
      enable = true;
      package = pkgs.ollama-rocm;
      host = "0.0.0.0";
      modelsDir = "/mnt/hdd/AI/linux/ollama/models";
      user = "ollama";
      environmentVariables = {
        OLLAMA_KEEP_ALIVE = "10";
        OLLAMA_MAX_LOADED_MODELS = "1";
      };
    };
  };
}
