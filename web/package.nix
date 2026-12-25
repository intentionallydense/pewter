# Pewter web client: wraps nixpkgs' prebuilt `cinny-unwrapped` (v4.12.8 on tin's
# d5cc683 nixpkgs pin, pulled straight from cache.nixos.org with zero npm rebuild)
# with:
#   - Pewter (warm brushed-tin paper light) & Stannum (warm dark cast-pewter) themes
#   - Unencrypted DM + Room v12 Pewter power-level/@admin co-creator shim (pewter-init.js)
#   - Pewter config.json, PWA manifest.json, and ingot favicon.svg
#   - Inline-<script>-free index.html for strict `script-src 'self' 'wasm-unsafe-eval'` CSP.
{
  lib,
  stdenvNoCC,
  cinny-unwrapped,
  python3,
  writeText,
  conf ? { },
  pname ? "pewter-cinny",
}:
let
  defaultConf = builtins.fromJSON (builtins.readFile ./config.json);
  mergedConf = lib.recursiveUpdate defaultConf conf;
  configFile = writeText "${pname}-config.json" (builtins.toJSON mergedConf);
in
stdenvNoCC.mkDerivation {
  inherit pname;
  inherit (cinny-unwrapped) version;

  dontUnpack = true;
  nativeBuildInputs = [ python3 ];

  installPhase = ''
    runHook preInstall

    python3 ${./build_pewter_web.py} \
      --cinny-dist "${cinny-unwrapped}" \
      --config "${configFile}" \
      --manifest "${./manifest.json}" \
      --favicon "${./favicon.svg}" \
      --init-js "${./pewter-init.js}" \
      --out "$out" \
      --symlink

    runHook postInstall
  '';

  meta = (cinny-unwrapped.meta or { }) // {
    description = "Pewter Matrix web client (Cinny with Pewter/Stannum themes & Room v12 shim)";
    homepage = "https://github.com/intentionallydense/pewter/tree/main/web";
  };
}
