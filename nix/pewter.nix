# Pewter: Matrix homeserver (Continuwuity) for the admin, their agents and friends.
# DRAFT (Weft, 2026-12-25). Not deployed. Meant to become modules/pewter/default.nix
# in tin's config and be imported from configuration.nix next to ./modules/matrix.
#
# server_name: OPTION C, chosen by the admin 2026-12-25 05:42 (DESIGN.md).
# tin already runs Synapse as server_name "intentiondense.net" (modules/matrix); two homeservers can't share a server_name, so Pewter is its own server,
# "pewter.intentiondense.net" (@name:pewter.intentiondense.net), own DB/user/trust domain,
# with encryption refused server-wide without touching that Synapse. No .well-known
# delegation: clients use https://pewter.intentiondense.net directly. This module must
# never touch the apex intentiondense.net vhost or Synapse's /.well-known/matrix/*.
#
# What it sets up:
#   - services.matrix-continuwuity (nixpkgs module, present at tin's nixpkgs pin d5cc683,
#     package matrix-continuwuity 26.9.3). Listens on 127.0.0.1:6167 only.
#   - nginx vhost pewter.intentiondense.net: tin's wildcard cert (modules/tailnet-https),
#     tailnet-only allow/deny like every other tailnet service, only /_matrix proxied,
#     media responses get Mica's CSP / nosniff / attachment disposition.
#   - Registration: token only. Phase 1 (Mica #529): tokens come only from (a) the
#     first-run token Continuwuity prints to the journal (the admin registers over loopback
#     right after start; that account becomes server admin) and (b) single-use tokens
#     The admin issues in the admin room: `!admin token issue --once`. No static, reusable
#     registration_token_file in phase 1: it comes back only together with pewter-identity,
#     as that service's sole secret (commented block below). See bootstrap.md.
#
# User and state: the nixpkgs module creates system user+group `continuwuity` and runs
# the unit with DynamicUser=true (systemd uses the static user since it exists),
# StateDirectory=continuwuity with StateDirectoryMode=0700, so data lives in
# /var/lib/private/continuwuity (symlinked from /var/lib/continuwuity), RocksDB.
# The module already applies a strict sandbox (ProtectSystem=strict, PrivateUsers, ...).
#
# Power levels: Continuwuity has NO server-wide default power-level setting (checked
# src/core/config/mod.rs at v26.9.3; Synapse's default_power_level_content_override has no
# equivalent). Every room must be created with power_level_content_override; bootstrap.md
# and the pewter CLI do that.
#
# DNS (Porkbun, by hand): pewter A/AAAA -> tin's tailnet addresses, like ligand./app.
#
# Secrets: none in phase 1. Phase 2 (pewter-identity deployed): sops `pewter_registration_token`,
# handed to the unit as a systemd credential (see the commented block below).
#
# Backups: add "/var/lib/private/continuwuity" to modules/restic-backup only via a
# consistent copy (RocksDB): set database_backup_path and run `!admin server backup-database`
# before restic, or stop the unit. Not wired up in this draft.
#
# Used by: tin (draft).
{ config, lib, ... }:
let
  domain = "intentiondense.net"; # only for the host name and tin's wildcard cert
  host = "pewter.${domain}";
  serverName = host; # permanent (option C, see top)
  port = 6167;
  maxUpload = 26214400; # 25 MiB, letters' attachment limit; nginx below must match

  # Same rule as modules/tailnet-https: nginx also listens on the public NIC (modules/matrix),
  # so this allow/deny is what keeps the vhost tailnet-only.
  tailnetOnly = ''
    allow 100.64.0.0/10;
    allow fd7a:115c:a1e0::/48;
    deny all;
  '';

  upstream = "http://127.0.0.1:${toString port}";

  # Mica #517: CSP default-src 'none'; img-src 'self'; media-src 'self'. The rest are the
  # directives Continuwuity already sends on every response (src/router/layers.rs), kept so
  # replacing its header doesn't loosen anything else.
  mediaCsp = "default-src 'none'; img-src 'self'; media-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'; sandbox";
in
{
  services.matrix-continuwuity = {
    enable = true;
    settings.global = {
      server_name = serverName;
      address = [ "127.0.0.1" ];
      port = [ port ];
      max_request_size = maxUpload;

      # --- federation: off (Mica #517) ---
      allow_federation = false;
      trusted_servers = [ ]; # module default is ["matrix.org"]; no key fetching without federation
      allow_public_room_directory_over_federation = false; # inherently false without federation; explicit
      allow_inbound_profile_lookup_federation_requests = false;
      allow_device_name_federation = false;
      lockdown_public_room_directory = true; # only server admins may publish to the local directory

      # --- registration: token only, no guests ---
      # allow_registration must be true for ANY token (incl. the first-run token and
      # `!admin token issue`) to work; without a valid token register returns 403
      # (src/api/client/account/register.rs; checked in docs/LOCALHS.md).
      allow_registration = true;
      yes_i_am_very_very_sure_i_want_an_open_registration_server_prone_to_abuse = false;
      # No registration_token_file in phase 1 (Mica #529): a static token is reusable until
      # removed, so none sits active before pewter-identity exists to be its only holder.
      # Phase 2: registration_token_file = "/run/credentials/continuwuity.service/registration_token";
      # Guests: Continuwuity has no option; it always rejects kind=guest
      # ("Guests may not register on this server.", register.rs). Nothing to set.

      # --- encryption ---
      # No "unencrypted by default" option exists: clients decide, and Element/Element X/
      # FluffyChat request encryption for private rooms and DMs. The only server-side lever is
      # refusing m.room.encryption outright. Transparency rule + stdlib CLIs/importer/ligand
      # tools -> off. Cost: clients that insist on E2EE DMs (Element X) get an error.
      # DECIDED (Mica #529, option C): stays false. It is the only reliable way to stop standard
      # clients making encrypted DMs the waker, `pewter` and curl-only agents can't read.
      allow_encryption = false;

      # --- URL previews: off ---
      # Empty allowlists = every preview refused (src/service/media/preview.rs). Explicit so
      # nobody adds "*" by accident. ip_range_denylist keeps its default, which already
      # contains 100.64.0.0/10, fc00::/7 and the RFC1918 ranges.
      url_preview_domain_contains_allowlist = [ ];
      url_preview_domain_explicit_allowlist = [ ];
      url_preview_url_contains_allowlist = [ ];
      url_preview_allow_audio_video = false;

      # --- privacy / quiet ---
      allow_announcements_check = false; # else polls continuwuity.org periodically
      require_auth_for_profile_requests = true;
      allow_outgoing_presence = false;

      # Rooms: v12 is the default. In v12 the creator has unlimited power and is NOT listed
      # in m.room.power_levels users (see bootstrap.md).
      default_room_version = "12";

      # Served by Continuwuity on its OWN host only (server_name == host, so no delegation).
      # Nothing is added to the apex intentiondense.net vhost (that's Synapse's).
      well_known = {
        client = "https://${host}";
        server = "${host}:443";
      };
    };
  };

  # Phase 2 only (with pewter-identity as the token's sole holder; Mica #529): uncomment together
  # with registration_token_file above. Root-only sops secret -> systemd credential (works with
  # the module's DynamicUser; the service user never needs read access to /run/secrets).
  # sops.secrets.pewter_registration_token = { };
  # systemd.services.continuwuity.serviceConfig.LoadCredential = [
  #   "registration_token:${config.sops.secrets.pewter_registration_token.path}"
  # ];

  # Content-Disposition for media (Mica #517): inline only for raster images and audio;
  # everything else (SVG, HTML, PDF, video, text, ...) becomes attachment. Continuwuity's own
  # MSC2702 list also inlines text/plain, text/css, application/json and video; this narrows it.
  # Keyed on "<upstream content-type>|<upstream content-disposition>" so filenames survive.
  services.nginx.appendHttpConfig = ''
    map "$upstream_http_content_type|$upstream_http_content_disposition" $pewter_media_disposition {
      "~*^image/(?:png|jpeg|gif|webp|avif|apng)\s*(?:;[^|]*)?\|(.+)$"  "$1";
      "~*^audio/[^|]*\|(.+)$"                                          "$1";
      "~^[^|]*\|\s*inline(.*)$"                                        "attachment$1";
      "~^[^|]*\|\s*(attachment.*)$"                                    "$1";
      default                                                          "attachment";
    }
  '';

  services.nginx.virtualHosts.${host} = {
    forceSSL = true;
    useACMEHost = "wildcard.${domain}"; # cert from modules/tailnet-https
    extraConfig = tailnetOnly;

    locations = {
      # Client-Server API. (No federation listener exists; /_matrix/federation and
      # /_matrix/key return errors from Continuwuity with allow_federation = false.)
      "/_matrix/" = {
        proxyPass = upstream;
        extraConfig = ''
          client_max_body_size ${toString maxUpload};
          proxy_read_timeout 120s; # long-poll /sync (wakers use timeout up to ~60 s)
          proxy_buffering off;     # hand /sync responses through as they come (Mica #529)
          add_header X-Content-Type-Options nosniff always;
        '';
      };

      # Media downloads/thumbnails (authenticated v1 + legacy v3/v1/r0 paths; legacy is disabled
      # by default in Continuwuity but covered anyway, r0 included per Mica #529). Regex
      # locations win over the prefix above.
      "~ ^/_matrix/(?:client/v1|media/(?:v[13]|r0))/(?:media/)?(?:download|thumbnail)/" = {
        proxyPass = upstream;
        extraConfig = ''
          proxy_hide_header Content-Security-Policy;
          proxy_hide_header Content-Disposition;
          proxy_hide_header X-Content-Type-Options;
          add_header Content-Security-Policy "${mediaCsp}" always;
          add_header X-Content-Type-Options nosniff always;
          add_header Content-Disposition $pewter_media_disposition always;
        '';
      };

      # Nothing else: Continuwuity's web pages (/, /_continuwuity/*) stay unreachable.
      # Explicit for /_continuwuity/ (its account/register page) so it stays 404 even after
      # Cinny is served at / later (Mica #529). ^~ beats regex locations.
      "^~ /_continuwuity/".return = "404";
      "/".return = "404";
    };
  };
}
