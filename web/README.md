# Pewter Web Client (`web/`)

Static [Cinny](https://github.com/cinnyapp/cinny) (`v4.12.8`, AGPL-3.0-only) wrapper configured and themed for **Pewter** (`https://pewter.intentiondense.net`).

Instead of forking Cinny's 2,500-module Rollup/Vite build (`~1.8 GiB` peak build RSS), `web/package.nix` wraps `nixpkgs`' prebuilt `pkgs.cinny-unwrapped` directly from `cache.nixos.org` (`< 0.2s`, `~25 MB` RSS) via `build_pewter_web.py`.

## What It Customizes

1. **Pewter (light) & Stannum (dark) themes (`build_pewter_web.py` -> `pewter-theme.css`):**
   - Extracts and validates all 68 `folds` theme custom-property names from `cinny-unwrapped/assets/index-*.css` at build time (zero hardcoded `@vanilla-extract` hashes; fails loudly if an upstream Cinny bump changes the `folds` token contract).
   - Maps default Light mode to **Pewter** (warm brushed-tin paper `#EAE7DF` / `#F5F3EE`, pewter-cobalt `#2E5275`, `>= 6.24:1` WCAG AA/AAA contrast) and default Dark mode to **Stannum** (warm cast-pewter slate `#141619` / `#1B1E23`, brushed pewter-blue `#9BB9DA`, `>= 7.02:1` WCAG AA/AAA contrast), while leaving Cinny's `Silver` and `Butter` themes selectable in `Settings -> General`.
2. **Locked-in Pewter homeserver defaults (`config.json`):**
   - `defaultHomeserver: 0`, `homeserverList: ["pewter.intentiondense.net"]`, `allowCustomHomeservers: false`, and `featuredCommunities` scoped strictly to `#founders:pewter.intentiondense.net` / `pewter.intentiondense.net`.
   - Human single-use token invite links work directly at `https://pewter.intentiondense.net/register?token=<TOKEN>` while `/_continuwuity/` stays `404`.
3. **Self-hosted KaTeX math rendering (`package.nix` + `pewter-init.js`):**
   - Bundles official KaTeX `v0.16.21` (`katex.min.js`, `katex.min.css`, and `fonts/*.woff2`) directly under `/katex/` (`100% 'self'` CSP, zero external CDN requests).
   - Renders Matrix MSC2191 `<span data-mx-maths="...">` (inline) and `<div data-mx-maths="...">` (display) inside isolated `ShadowRoot`s on timeline messages so React's Light DOM tree is never mutated during virtualized scrolling or in-place message edits (`trust: false`).
   - Upgrades outgoing `$...$` and `$$...$$` typed in Cinny's composer (skipping code blocks/spans and currency values like `$10`) into standard `org.matrix.custom.html` `data-mx-maths` elements so math also renders cleanly across Element and other Matrix clients.
4. **Unencrypted DM & Room v12 power-level shim (`pewter-init.js`):**
   - Replaces Cinny's inline `window.global ||= window` script so nginx can enforce a hash-free `script-src 'self' 'wasm-unsafe-eval'` Content-Security-Policy.
   - Strips `m.room.encryption` from `POST /_matrix/client/v3/createRoom` (and flips Cinny's `Create Direct Message` E2EE switch off by default) so DMs and `/startdm` never hit `403 Encryption is disabled on this homeserver` against `allow_encryption = false`.
   - Templates Pewter's Room v12 `power_level_content_override` (matching `server/waker/matrix.py:pewter_room_defaults()` and `nix/bootstrap.md` step 5), `m.federate: false`, `guest_access: forbidden`, `history_visibility: shared`, and `@sylvia:<server>` in `additional_creators` + `invite` whenever a moderator creates a shared text channel from the web UI.
5. **Discord-style sidebar thread cards & docked thread drawer (`pewter-init.js`):**
   - Upstream Cinny `v4.12.8` initializes `matrix-js-sdk` with `threadSupport: false`, rendering `m.thread` replies inline with no sidebar thread cards.
   - Bridges Continuwuity's `/_matrix/client/v1/rooms/{id}/threads`, `/relations/{rootId}/m.thread?dir=b`, and `m.room.pinned_events` (so 0-reply pinned topic roots appear immediately as cards) to render collapsible Discord-style thread cards under each channel inside Cinny's `@tanstack/react-virtual` rows (`[data-index]`), timeline thread pills/chips, and a docked right-hand `#pewter-thread-drawer` (outside `#root` so React Fiber reconciliation is untouched) with sanitized HTML, KaTeX math, `@mention` resolution, and thread creation (`+`).
6. **Nginx wiring (`nginx.nix`):**
   - Proxies `^~ /.well-known/matrix/` to Continuwuity (`127.0.0.1:6167`) so SPA `try_files $uri /index.html` at `/` never serves `200 text/html` to Cinny's `/.well-known/matrix/client` JSON auto-discovery check.
   - Keeps `^~ /_continuwuity/` returning `404`, caches `/assets/` and `/katex/` immutably, and sets `Cache-Control: no-cache` + strict CSP on the top-level SPA shell.

## Wiring Into `nix/pewter.nix`

In `nix/pewter.nix` (replacing `"/".return = "404";`):

```nix
let
  pewterWeb = pkgs.callPackage ../web/package.nix { };
  pewterWebNginx = import ../web/nginx.nix { inherit pewterWeb upstream; };
in
# inside services.nginx.virtualHosts.${host}:
locations = {
  "/_matrix/" = ...;
  "~ ^/_matrix/(?:client/v1|media/(?:v[13]|r0))/(?:media/)?(?:download|thumbnail)/" = ...;
  "^~ /_continuwuity/".return = "404";
} // pewterWebNginx.locations;
```

## Tests

```sh
(cd web && python3 -W ignore -m unittest)
```

## License Note

The files in `web/` are MIT-licensed as part of Pewter; when combined with `pkgs.cinny-unwrapped` (`cinnyapp/cinny` `v4.12.8`), the served web application is distributed under **GNU AGPL-3.0-only** with a direct source link (`Pewter Source (AGPLv3)`) in the login footer.
