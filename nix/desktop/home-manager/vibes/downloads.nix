{ pkgs, inputs, ... }:
let
  src = ../../../../vibes/downloads;
  vicinaeLib = inputs.vicinae.lib.${pkgs.stdenv.hostPlatform.system};

  model = path: url: hash: {
    name = path;
    path = pkgs.fetchurl {
      name = builtins.replaceStrings [ "rapidocr/" "/" ] [ "" "-" ] path;
      inherit url hash;
    };
  };
  siglip = "https://huggingface.co/onnx-community/siglip2-base-patch16-256-ONNX/resolve/d1114256522a37ffa257a0a58017348ab0058db2";
  e5 = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78";
  rapidocr = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx";
in
{
  programs.vicinae.extensions = [
    (vicinaeLib.mkVicinaeExtension {
      name = "download-search";
      version = "1.0.0";
      src = "${src}/vicinae";
    })
  ];

  home.packages = [
    (pkgs.writeShellScriptBin "dl" ''exec ${pkgs.python3}/bin/python3 ${src}/dl.py "$@"'')
  ];

  home.file.".local/share/download-search/models".source = pkgs.linkFarm "download-search-models" [
    (model "siglip2/vision_model.onnx" "${siglip}/onnx/vision_model.onnx"
      "sha256-9csWcopwRwPwVRbe1ig5fhHbyk3i612wSwwLzumIqno="
    )
    (model "siglip2/text_model_quantized.onnx" "${siglip}/onnx/text_model_quantized.onnx"
      "sha256-b1mznYgMQTBCMUt5MCt00N2TsnPK+Pv9sest9hp/79Q="
    )
    (model "siglip2/tokenizer.json" "${siglip}/tokenizer.json"
      "sha256-y5FA+uOsUSLJctN634PhJIRxo4FHrXb4IVyIcsb9gyI="
    )
    (model "e5/model_quantized.onnx" "${e5}/onnx/model_quantized.onnx"
      "sha256-+AEC0/KhIp84fTyBkJmQ2JRVE+NHsOqwSffePG+YwZM="
    )
    (model "e5/tokenizer.json" "${e5}/tokenizer.json"
      "sha256-C0Sp17UcPGJiZkDNoOLC9w/azcJbu9aAODadFOvfTDk="
    )
    (model "rapidocr/ch_ppocr_mobile_v2.0_cls_mobile.onnx"
      "${rapidocr}/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx"
      "sha256-5HrO32YyMPiGP/GrDmTdLYK4OPzrWVcUbasYWonWIVw="
    )
    (model "rapidocr/ch_PP-OCRv5_det_mobile.onnx" "${rapidocr}/PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx"
      "sha256-TZfESiDTCoGq0IfWo5awj3hsRjV0Kvw5H2Yh9caueK4="
    )
    (model "rapidocr/latin_PP-OCRv5_rec_mobile.onnx"
      "${rapidocr}/PP-OCRv5/rec/latin_PP-OCRv5_rec_mobile.onnx"
      "sha256-sgvTfBaKVw9YOvvIzXklYDiQ77zcAApZ4iwmnRYLX1o="
    )
  ];
}
