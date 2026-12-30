{ pkgs, ... }:

{
  home.file.".local/share/clipper/cohere-transcribe-2.0.gguf".source = pkgs.fetchurl {
    name = "cohere-transcribe-2.0-Q6_K.gguf";
    url = "https://huggingface.co/handy-computer/cohere-transcribe-2.0-gguf/resolve/c5ee570b152bafdede71a08da15a10526d889209/cohere-transcribe-2.0-Q6_K.gguf";
    hash = "sha256-kX3OQ7b6dlErsz0b64C2fmJuV4sPt3kWOb894v+wjwk=";
  };
}
