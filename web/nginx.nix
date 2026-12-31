# Nginx locations & security headers for serving Pewter's Cinny web client at `/`
# on `pewter.intentiondense.net` alongside Continuwuity (`nix/pewter.nix`).
#
# Usage inside `nix/pewter.nix`:
#   let
#     pewterWeb = pkgs.callPackage ../web/package.nix { };
#     pewterWebNginx = import ../web/nginx.nix { inherit pewterWeb upstream; };
#   in
#   ...
#   services.nginx.virtualHosts.${host} = {
#     root = pewterWeb;
#     locations = {
#       "/_matrix/" = ...;
#       "~ ^/_matrix/(?:client/v1|media/(?:v[13]|r0))/(?:media/)?(?:download|thumbnail)/" = ...;
#       "^~ /_continuwuity/".return = "404";
#     } // pewterWebNginx.locations;
#   };
{
  pewterWeb,
  upstream,
  transcribeUpstream ? "http://127.0.0.1:6169",
}:
let
  # Zero inline <script>s (build_pewter_web.py moves `window.global ||= window` into
  # /pewter-init.js), same-origin homeserver (`connect-src 'self'`), plus
  # `'wasm-unsafe-eval'` for matrix_sdk_crypto_wasm_bg.wasm.
  webCsp = builtins.concatStringsSep "; " [
    "default-src 'self'"
    "script-src 'self' 'wasm-unsafe-eval'"
    "style-src 'self' 'unsafe-inline'"
    "img-src 'self' blob: data:"
    "font-src 'self' data:"
    "media-src 'self' blob:"
    "connect-src 'self'"
    "worker-src 'self' blob:"
    "manifest-src 'self'"
    "object-src 'none'"
    "base-uri 'self'"
    "form-action 'self'"
    "frame-ancestors 'none'"
  ];

  securityHeaders = ''
    add_header Content-Security-Policy "${webCsp}" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "same-origin" always;
    add_header Permissions-Policy "camera=(), geolocation=(), payment=(), usb=()" always;
  '';
in
{
  inherit webCsp;

  locations = {
    # CRITICAL when SPA routing (`try_files $uri /index.html`) is active at `/`:
    # Without proxying `/.well-known/matrix/`, `GET /.well-known/matrix/client` falls
    # through to `/index.html` (`200 text/html`), causing Cinny's `autoDiscovery` JSON
    # parse to fail with `AutoDiscoveryAction.FAIL_PROMPT` and block login.
    "^~ /.well-known/matrix/" = {
      proxyPass = upstream;
      extraConfig = ''
        add_header X-Content-Type-Options "nosniff" always;
      '';
    };

    # Authenticated Whisper voice-to-text endpoint (`python3 -I -m waker.transcribe`),
    # gated by Continuwuity `/_matrix/client/v3/account/whoami` Bearer verification.
    "^~ /_pewter/transcribe" = {
      proxyPass = transcribeUpstream;
      extraConfig = ''
        client_max_body_size 15m;
        proxy_read_timeout 120s;
        add_header X-Content-Type-Options "nosniff" always;
      '';
    };

    # Authenticated remote/Watch dictation upload + long-poll feed (`docs/dictate.md`).
    "^~ /_pewter/dictate" = {
      proxyPass = transcribeUpstream;
      extraConfig = ''
        client_max_body_size 15m;
        proxy_read_timeout 70s;
        add_header X-Content-Type-Options "nosniff" always;
      '';
    };

    # Authenticated `#jobs` thread-header Pause / Resume / Stop / Finish / Resize VM bridge to local `ligand`,
    # gated by Continuwuity Bearer auth + Room v12 moderator/admin power (330s covers 300s `vm/resize` & 120s `vm_detach`).
    "^~ /_pewter/jobs/" = {
      proxyPass = transcribeUpstream;
      extraConfig = ''
        client_max_body_size 64k;
        proxy_read_timeout 330s;
        add_header X-Content-Type-Options "nosniff" always;
      '';
    };

    # Content-hashed Vite bundles & fonts: cache immutably for 1 year.
    "^~ /assets/" = {
      root = pewterWeb;
      extraConfig = ''
        ${securityHeaders}
        add_header Cache-Control "public, max-age=31536000, immutable" always;
      '';
    };

    # Pinned KaTeX stylesheet, script, and .woff2 math fonts: cache immutably so
    # ShadowRoot `<link rel="stylesheet" href="/katex/katex.min.css">` hits memory cache.
    "^~ /katex/" = {
      root = pewterWeb;
      extraConfig = ''
        ${securityHeaders}
        add_header Cache-Control "public, max-age=31536000, immutable" always;
      '';
    };

    # Top-level mutable shell files (`index.html`, `config.json`, `sw.js`,
    # `pewter-init.js`, `pewter-theme.css`) + SPA client-side routes (`/login`,
    # `/register?token=...`, `/home`, `/direct`): revalidate on every navigation
    # so NixOS rebuilds take effect immediately.
    "/" = {
      root = pewterWeb;
      tryFiles = "$uri /index.html";
      extraConfig = ''
        ${securityHeaders}
        add_header Cache-Control "no-cache" always;
      '';
    };
  };
}
