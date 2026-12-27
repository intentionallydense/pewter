/* Pewter runtime shim for Cinny v4.12.x (AGPL-3.0-only, source at
 * https://github.com/intentionallydense/pewter/tree/main/web).
 *
 * 1. Replaces index.html's inline `window.global ||= window` so nginx can enforce
 *    `script-src 'self' 'wasm-unsafe-eval'` with zero inline-script exceptions.
 * 2. Keeps Continuwuity (`allow_encryption = false`, Room v12) ergonomic in Cinny:
 *    - Strips `m.room.encryption` from `POST /_matrix/client/v3/createRoom` so DMs
 *      (where upstream Cinny defaults encryption=true) and `/startdm` work immediately.
 *    - Templates Pewter's Room v12 power levels, `m.federate: false`,
 *      `guest_access: forbidden`, `history_visibility: shared`, and `@admin:<server>`
 *      in `additional_creators` on new shared text rooms (matching
 *      `server/waker/matrix.py:pewter_room_defaults()` and `nix/bootstrap.md` step 5).
 * 3. Updates auth-card branding ("Pewter" + ingot mark + AGPL-3.0 source link) and
 *    defaults the Create Direct Message encryption switch visual state to off.
 */
(function () {
  'use strict';

  window.global = window.global || window;

  var activeUserId = null;
  var activeAccessToken = null;
  var mediaBlobCache = new Map();
  var mediaInflight = new Map();
  var MAX_MEDIA_BLOBS = 128;

  function storedAccessToken() {
    if (activeAccessToken) return activeAccessToken;
    try {
      var tok = window.localStorage.getItem('cinny_access_token');
      if (tok) return tok;
    } catch (_e) {
      // ignore storage errors
    }
    return null;
  }

  function storedBaseUrl() {
    try {
      var base = window.localStorage.getItem('cinny_hs_base_url');
      if (base) return base;
    } catch (_e) {
      // ignore storage errors
    }
    return window.location.origin;
  }

  function syncSwSession(explicitToken) {
    try {
      if (
        !('serviceWorker' in navigator) ||
        !navigator.serviceWorker ||
        !navigator.serviceWorker.controller
      ) {
        return;
      }
      var tok = explicitToken || storedAccessToken();
      var base = storedBaseUrl();
      if (tok && base) {
        navigator.serviceWorker.controller.postMessage({
          type: 'setSession',
          accessToken: tok,
          baseUrl: base,
        });
      }
    } catch (_e) {
      // ignore SW postMessage errors
    }
  }

  if ('serviceWorker' in navigator && navigator.serviceWorker) {
    navigator.serviceWorker.addEventListener('controllerchange', function () {
      syncSwSession();
    });
    navigator.serviceWorker.addEventListener('message', function (ev) {
      var data = ev && ev.data;
      if (data && data.type === 'requestSession') {
        syncSwSession();
      }
    });
    if (navigator.serviceWorker.ready && typeof navigator.serviceWorker.ready.then === 'function') {
      navigator.serviceWorker.ready
        .then(function () {
          syncSwSession();
        })
        .catch(function () {});
    }
    syncSwSession();
  }

  function serverFromMxid(mxid) {
    if (typeof mxid !== 'string') return null;
    var idx = mxid.indexOf(':');
    return idx > 0 ? mxid.slice(idx + 1) : null;
  }

  function detectStoredUserId() {
    if (activeUserId) return activeUserId;
    try {
      var directUid = window.localStorage.getItem('cinny_user_id');
      if (directUid && directUid.charAt(0) === '@') {
        activeUserId = directUid;
        return activeUserId;
      }
      var raw = window.localStorage.getItem('cinny_sessions');
      if (raw) {
        var parsed = JSON.parse(raw);
        if (Array.isArray(parsed) && parsed[0] && typeof parsed[0].userId === 'string') {
          activeUserId = parsed[0].userId;
          return activeUserId;
        }
      }
      for (var i = 0; i < window.localStorage.length; i += 1) {
        var k = window.localStorage.key(i);
        var v = k ? window.localStorage.getItem(k) : null;
        if (v && /^@[a-z0-9._=/+-]+:[^/\s]+$/i.test(v)) {
          activeUserId = v;
          return activeUserId;
        }
      }
    } catch (_e) {
      // ignore storage errors
    }
    return null;
  }

  function pewterPowerLevels(serverName) {
    var users = {};
    users['@weft:' + serverName] = 50;
    users['@mica:' + serverName] = 50;
    return {
      users_default: 0,
      events_default: 0,
      state_default: 50,
      invite: 50,
      kick: 50,
      ban: 50,
      redact: 50,
      notifications: { room: 50 },
      users: users,
      events: {
        'm.room.power_levels': 100,
        'm.room.server_acl': 100,
        'm.room.tombstone': 100,
        'm.room.encryption': 100,
        'm.room.history_visibility': 100,
        'm.room.join_rules': 100,
        'm.room.name': 50,
        'm.room.topic': 50,
        'm.room.avatar': 50,
        'm.room.pinned_events': 50,
        'net.intentiondense.pewter.quiet': 50,
        'm.reaction': 0,
        'm.room.redaction': 0,
        'm.poll.response': 0,
        'org.matrix.msc3381.poll.response': 0,
      },
    };
  }

  function hasStateType(list, type) {
    for (var i = 0; i < list.length; i += 1) {
      if (list[i] && list[i].type === type) return true;
    }
    return false;
  }

  function rewriteCreateRoomBody(body) {
    if (!body || typeof body !== 'object') return body;
    var next = Object.assign({}, body);

    if (Array.isArray(next.initial_state)) {
      next.initial_state = next.initial_state.filter(function (ev) {
        return !ev || ev.type !== 'm.room.encryption';
      });
    }

    var isDirect = next.is_direct === true;
    var creationContent =
      next.creation_content && typeof next.creation_content === 'object'
        ? Object.assign({}, next.creation_content)
        : {};
    var roomType = creationContent.type;

    var sender = detectStoredUserId();
    var serverName = serverFromMxid(sender) || window.location.host;
    var adminId = '@sylvia:' + serverName;

    if (!isDirect) {
      if (creationContent['m.federate'] === undefined) {
        creationContent['m.federate'] = false;
      }
      var roomVer = String(next.room_version || '12');
      if (roomVer !== '1' && roomVer !== '2' && roomVer !== '3' && roomVer !== '4' &&
          roomVer !== '5' && roomVer !== '6' && roomVer !== '7' && roomVer !== '8' &&
          roomVer !== '9' && roomVer !== '10' && roomVer !== '11') {
        var existingCreators = Array.isArray(creationContent.additional_creators)
          ? creationContent.additional_creators.slice()
          : [];
        if (sender && sender !== adminId && existingCreators.indexOf(adminId) === -1) {
          existingCreators.push(adminId);
        }
        existingCreators = existingCreators.filter(function (u) {
          return u && u !== sender;
        });
        if (existingCreators.length > 0) {
          creationContent.additional_creators = existingCreators;
        } else {
          delete creationContent.additional_creators;
        }
      }
      next.creation_content = creationContent;
    }

    if (!isDirect && roomType === undefined) {
      var init = Array.isArray(next.initial_state) ? next.initial_state.slice() : [];
      if (!hasStateType(init, 'm.room.guest_access')) {
        init.push({
          type: 'm.room.guest_access',
          state_key: '',
          content: { guest_access: 'forbidden' },
        });
      }
      if (!hasStateType(init, 'm.room.history_visibility')) {
        init.push({
          type: 'm.room.history_visibility',
          state_key: '',
          content: { history_visibility: 'shared' },
        });
      }
      next.initial_state = init;

      if (!next.power_level_content_override) {
        next.power_level_content_override = pewterPowerLevels(serverName);
      }

      if (next.visibility !== 'public' && sender && sender !== adminId) {
        var invites = Array.isArray(next.invite) ? next.invite.slice() : [];
        if (invites.indexOf(adminId) === -1) {
          invites.push(adminId);
        }
        next.invite = invites;
      }
    }

    return next;
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function unescapeHtml(s) {
    return String(s)
      .replace(/&quot;/g, '"')
      .replace(/&#39;|&#x27;/gi, "'")
      .replace(/&lt;/g, '<')
      .replace(/&gt;/g, '>')
      .replace(/&amp;/g, '&');
  }

  function isWordChar(ch) {
    return !!ch && /[A-Za-z0-9_]/.test(ch);
  }

  /* Tokenize plain text (no HTML tags) into [{kind: 'text'|'inline'|'display', value}]
   * using Pandoc/GitHub dollar rules so currency ($10, $10-$20, between $10 and $20)
   * and escaped \$ never convert into math. */
  function scanMathTokens(raw) {
    var out = [];
    var buf = '';
    var i = 0;
    var n = raw.length;

    while (i < n) {
      if (raw[i] === '\\' && i + 1 < n && raw[i + 1] === '$') {
        buf += raw.slice(i, i + 2);
        i += 2;
        continue;
      }

      if (raw[i] === '$' && i + 1 < n && raw[i + 1] === '$') {
        var endDisp = -1;
        var j = i + 2;
        while (j + 1 < n) {
          if (raw[j] === '\\' && raw[j + 1] === '$') {
            j += 2;
            continue;
          }
          if (raw[j] === '$' && raw[j + 1] === '$') {
            endDisp = j;
            break;
          }
          j += 1;
        }
        if (endDisp !== -1) {
          var dispTex = raw.slice(i + 2, endDisp).trim();
          if (dispTex.length > 0) {
            if (buf) {
              out.push({ kind: 'text', value: buf });
              buf = '';
            }
            out.push({ kind: 'display', value: dispTex });
            i = endDisp + 2;
            continue;
          }
        }
      }

      if (
        raw[i] === '$' &&
        (i === 0 || (!isWordChar(raw[i - 1]) && raw[i - 1] !== '$')) &&
        i + 1 < n &&
        raw[i + 1] !== '$' &&
        !/\s/.test(raw[i + 1])
      ) {
        var endInl = -1;
        var k = i + 1;
        while (k < n && raw[k] !== '\n') {
          if (raw[k] === '\\' && k + 1 < n) {
            k += 2;
            continue;
          }
          if (
            raw[k] === '$' &&
            !/\s/.test(raw[k - 1]) &&
            (k + 1 >= n || (!isWordChar(raw[k + 1]) && raw[k + 1] !== '$'))
          ) {
            endInl = k;
            break;
          }
          k += 1;
        }
        if (endInl !== -1) {
          var inlTex = raw.slice(i + 1, endInl);
          /* Reject plain currency spans like "$10 plus $20" where opening $ is followed
           * by a digit and the span contains words/spaces with zero LaTeX operators. */
          var looksLikeCurrencyProse =
            /^\d/.test(inlTex) &&
            /\s/.test(inlTex) &&
            !/[\\^_{}=<>+\-*/]/.test(inlTex);
          if (inlTex.length > 0 && !looksLikeCurrencyProse) {
            if (buf) {
              out.push({ kind: 'text', value: buf });
              buf = '';
            }
            out.push({ kind: 'inline', value: inlTex });
            i = endInl + 1;
            continue;
          }
        }
      }

      buf += raw[i];
      i += 1;
    }

    if (buf) out.push({ kind: 'text', value: buf });
    return out;
  }

  function renderMathTokensToHtml(tokens, nlToBr) {
    var changed = false;
    var parts = [];
    for (var i = 0; i < tokens.length; i += 1) {
      var tok = tokens[i];
      if (tok.kind === 'display') {
        changed = true;
        parts.push(
          '<div data-mx-maths="' +
            escapeHtml(tok.value) +
            '"><code>$$' +
            escapeHtml(tok.value) +
            '$$</code></div>'
        );
      } else if (tok.kind === 'inline') {
        changed = true;
        parts.push(
          '<span data-mx-maths="' +
            escapeHtml(tok.value) +
            '"><code>$' +
            escapeHtml(tok.value) +
            '$</code></span>'
        );
      } else {
        var esc = escapeHtml(tok.value);
        parts.push(nlToBr ? esc.replace(/\n/g, '<br />') : esc);
      }
    }
    return { changed: changed, html: parts.join('') };
  }

  function upgradePlainBodyMath(body) {
    /* Protect fenced ```...``` and inline `...` code spans before scanning for $. */
    var codeRe = /```[\s\S]*?```|`[^`\n]+`/g;
    var out = [];
    var anyMath = false;
    var last = 0;
    var m;
    while ((m = codeRe.exec(body)) !== null) {
      if (m.index > last) {
        var res = renderMathTokensToHtml(scanMathTokens(body.slice(last, m.index)), true);
        if (res.changed) anyMath = true;
        out.push(res.html);
      }
      var rawCode = m[0];
      if (rawCode.slice(0, 3) === '```') {
        var inner = rawCode.slice(3, -3).replace(/^[A-Za-z0-9_+-]*\n/, '');
        out.push('<pre><code>' + escapeHtml(inner) + '</code></pre>');
      } else {
        out.push('<code>' + escapeHtml(rawCode.slice(1, -1)) + '</code>');
      }
      last = m.index + rawCode.length;
    }
    if (last < body.length) {
      var tail = renderMathTokensToHtml(scanMathTokens(body.slice(last)), true);
      if (tail.changed) anyMath = true;
      out.push(tail.html);
    }
    return anyMath ? out.join('') : null;
  }

  function upgradeHtmlMath(html) {
    /* Skip <code>...</code>, <pre>...</pre>, existing data-mx-maths elements, and HTML tags. */
    var skipRe =
      /<pre\b[^>]*>[\s\S]*?<\/pre>|<code\b[^>]*>[\s\S]*?<\/code>|<(span|div)\b[^>]*\bdata-mx-maths\b[^>]*>[\s\S]*?<\/\1>|<[^>]+>/gi;
    var out = [];
    var anyMath = false;
    var last = 0;
    var m;
    while ((m = skipRe.exec(html)) !== null) {
      if (m.index > last) {
        var plainSeg = unescapeHtml(html.slice(last, m.index));
        var res = renderMathTokensToHtml(scanMathTokens(plainSeg), false);
        if (res.changed) {
          anyMath = true;
          out.push(res.html);
        } else {
          out.push(html.slice(last, m.index));
        }
      }
      out.push(m[0]);
      last = m.index + m[0].length;
    }
    if (last < html.length) {
      var tailPlain = unescapeHtml(html.slice(last));
      var tailRes = renderMathTokensToHtml(scanMathTokens(tailPlain), false);
      if (tailRes.changed) {
        anyMath = true;
        out.push(tailRes.html);
      } else {
        out.push(html.slice(last));
      }
    }
    return anyMath ? out.join('') : null;
  }

  function rewriteOutgoingMessageMath(payload) {
    if (!payload || typeof payload !== 'object') return payload;
    var msgtype = payload.msgtype;
    if (msgtype !== 'm.text' && msgtype !== 'm.notice' && msgtype !== 'm.emote') {
      return payload;
    }
    var next = Object.assign({}, payload);
    if (next['m.new_content'] && typeof next['m.new_content'] === 'object') {
      next['m.new_content'] = rewriteOutgoingMessageMath(next['m.new_content']);
    }
    if (typeof next.formatted_body === 'string' && next.format === 'org.matrix.custom.html') {
      if (next.formatted_body.indexOf('$') !== -1) {
        var upHtml = upgradeHtmlMath(next.formatted_body);
        if (upHtml !== null) {
          next.formatted_body = upHtml;
        }
      }
    } else if (typeof next.body === 'string' && next.body.indexOf('$') !== -1) {
      var upPlain = upgradePlainBodyMath(next.body);
      if (upPlain !== null) {
        next.format = 'org.matrix.custom.html';
        next.formatted_body = upPlain;
      }
    }
    return next;
  }

  function hasAuthorizationHeader(headers) {
    if (!headers) return false;
    try {
      if (typeof headers.has === 'function') {
        return !!(headers.has('Authorization') || headers.has('authorization'));
      }
      if (Array.isArray(headers)) {
        for (var i = 0; i < headers.length; i += 1) {
          var pair = headers[i];
          if (pair && String(pair[0] || '').toLowerCase() === 'authorization') return true;
        }
        return false;
      }
      if (typeof headers === 'object') {
        var keys = Object.keys(headers);
        for (var j = 0; j < keys.length; j += 1) {
          if (keys[j].toLowerCase() === 'authorization' && headers[keys[j]]) return true;
        }
      }
    } catch (_e) {}
    return false;
  }

  function withBearerHeader(initHeaders, reqHeaders, token) {
    var bearer = 'Bearer ' + token;
    var src = initHeaders || reqHeaders;
    if (src && typeof src.entries === 'function' && typeof window.Headers === 'function') {
      var h = new window.Headers(src);
      h.set('Authorization', bearer);
      return h;
    }
    if (Array.isArray(src)) {
      return src.concat([['Authorization', bearer]]);
    }
    return Object.assign({}, src || {}, { Authorization: bearer });
  }

  var origFetch = window.fetch;
  if (typeof origFetch === 'function') {
    window.fetch = function (input, init) {
      var url =
        typeof input === 'string'
          ? input
          : input && typeof input.url === 'string'
            ? input.url
            : input && typeof input.href === 'string'
              ? input.href
              : String(input || '');
      var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();

      /* Attach `Authorization: Bearer` directly on same-homeserver Matrix v1.11 media fetches
       * (`/_matrix/client/v1/media/{download,thumbnail}/...`). Upstream Cinny's video/audio/file
       * players (`Dc = async u => (await fetch(u)).blob()`) neither check `res.ok` nor attach
       * `Authorization`, wrapping a 401 JSON error into `blob:...` (`application/json`) whenever
       * `/sw.js` drops its ephemeral session map, updates, or is bypassed on Shift+Reload. */
      if (
        (method === 'GET' || method === 'HEAD') &&
        isSameHomeserverMediaUrl(url) &&
        !hasAuthorizationHeader(init && init.headers) &&
        !hasAuthorizationHeader(input && input.headers)
      ) {
        var mediaTok = storedAccessToken();
        if (mediaTok) {
          syncSwSession(mediaTok);
          init = Object.assign({}, init || {}, {
            headers: withBearerHeader(init && init.headers, input && input.headers, mediaTok),
          });
        }
      }

      if (
        method === 'POST' &&
        url.indexOf('/_matrix/client/v3/createRoom') !== -1 &&
        init &&
        typeof init.body === 'string'
      ) {
        try {
          var parsed = JSON.parse(init.body);
          var rewritten = rewriteCreateRoomBody(parsed);
          init = Object.assign({}, init, { body: JSON.stringify(rewritten) });
        } catch (_e) {
          // pass through untouched on malformed JSON
        }
      } else if (
        method === 'PUT' &&
        url.indexOf('/send/m.room.message/') !== -1 &&
        init &&
        typeof init.body === 'string' &&
        init.body.indexOf('$') !== -1
      ) {
        try {
          var msgParsed = JSON.parse(init.body);
          var msgRewritten = rewriteOutgoingMessageMath(msgParsed);
          init = Object.assign({}, init, { body: JSON.stringify(msgRewritten) });
        } catch (_e) {
          // pass through untouched on malformed JSON
        }
      }

      var p = origFetch.call(this, input, init);
      if (
        url.indexOf('/_matrix/client/v3/login') !== -1 ||
        url.indexOf('/_matrix/client/v3/register') !== -1 ||
        url.indexOf('/_matrix/client/v3/account/whoami') !== -1
      ) {
        p.then(function (res) {
          if (res && res.ok && typeof res.clone === 'function') {
            res
              .clone()
              .json()
              .then(function (data) {
                if (data && typeof data.user_id === 'string') {
                  activeUserId = data.user_id;
                }
                if (data && typeof data.access_token === 'string') {
                  activeAccessToken = data.access_token;
                  syncSwSession(data.access_token);
                  setTimeout(function () {
                    syncSwSession(data.access_token);
                  }, 250);
                }
              })
              .catch(function () {});
          }
        }).catch(function () {});
      } else if (url.indexOf('/_matrix/client/v3/sync') !== -1) {
        p.then(function (res) {
          if (res && res.ok && typeof res.clone === 'function') {
            res
              .clone()
              .json()
              .then(function (data) {
                ingestSyncForThreads(data);
              })
              .catch(function () {});
          }
        }).catch(function () {});
      } else if (
        (method === 'PUT' || method === 'POST') &&
        (url.indexOf('/send/m.room.message/') !== -1 ||
          url.indexOf('/state/m.room.pinned_events') !== -1)
      ) {
        p.then(function (res) {
          if (res && res.ok) {
            var rmMatch = url.match(/\/rooms\/([^/]+)\//);
            if (rmMatch && rmMatch[1]) {
              var rid = decodeURIComponent(rmMatch[1]);
              invalidateRoomThreads(rid, true);
            }
          }
        }).catch(function () {});
      }
      return p;
    };
  }

  /* Authenticated Matrix v1.11 media rescue:
   * Upstream Cinny relies solely on /sw.js to attach `Authorization: Bearer` to `<img>`
   * thumbnails/avatars, and does not post `setSession` on SPA login or survive Shift+Reload /
   * private windows without an active ServiceWorker controller. Because pewter-init.js runs
   * in <head> before React mounts #root, a window capture-phase `error` listener intercepts
   * any unauthenticated 401/403 media failure *before* Cinny's `onError` unmounts the avatar
   * into a permanent fallback silhouette, fetches the authenticated blob once (cached across
   * repeated avatars), and swaps `el.src` seamlessly. */
  function isSameHomeserverMediaUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== 'string' || rawUrl.slice(0, 5) === 'blob:') return false;
    try {
      var parsed = new URL(rawUrl, window.location.origin);
      var base = new URL(storedBaseUrl(), window.location.origin);
      if (parsed.origin !== base.origin) return false;
      return (
        parsed.pathname.indexOf('/_matrix/client/v1/media/thumbnail/') === 0 ||
        parsed.pathname.indexOf('/_matrix/client/v1/media/download/') === 0
      );
    } catch (_e) {
      return false;
    }
  }

  function fetchAuthenticatedBlobUrl(url, token) {
    if (mediaBlobCache.has(url)) {
      var hit = mediaBlobCache.get(url);
      mediaBlobCache.delete(url);
      mediaBlobCache.set(url, hit);
      return Promise.resolve(hit);
    }
    if (mediaInflight.has(url)) {
      return mediaInflight.get(url);
    }
    var fetchFn = origFetch || window.fetch;
    var p = fetchFn
      .call(window, url, { headers: { Authorization: 'Bearer ' + token } })
      .then(function (res) {
        if (!res || !res.ok) throw new Error('media status ' + (res && res.status));
        return res.blob();
      })
      .then(function (blob) {
        var blobUrl = URL.createObjectURL(blob);
        if (mediaBlobCache.size >= MAX_MEDIA_BLOBS) {
          var oldestKey = mediaBlobCache.keys().next().value;
          var oldestBlob = mediaBlobCache.get(oldestKey);
          mediaBlobCache.delete(oldestKey);
          try {
            URL.revokeObjectURL(oldestBlob);
          } catch (_e) {}
        }
        mediaBlobCache.set(url, blobUrl);
        mediaInflight.delete(url);
        return blobUrl;
      })
      .catch(function (err) {
        mediaInflight.delete(url);
        throw err;
      });
    mediaInflight.set(url, p);
    return p;
  }

  window.addEventListener(
    'error',
    function (ev) {
      var el = ev && ev.target;
      if (!el || !el.tagName) return;
      var tag = el.tagName;
      if (tag !== 'IMG' && tag !== 'AUDIO' && tag !== 'VIDEO' && tag !== 'SOURCE') return;
      if (el.dataset && el.dataset.pewterAuthRetried === '1') return;
      var src = el.currentSrc || el.getAttribute('src') || '';
      if (!isSameHomeserverMediaUrl(src)) return;
      var tok = storedAccessToken();
      if (!tok) return;

      if (el.dataset) el.dataset.pewterAuthRetried = '1';
      ev.stopImmediatePropagation();
      ev.stopPropagation();

      syncSwSession(tok);
      fetchAuthenticatedBlobUrl(src, tok)
        .then(function (blobUrl) {
          el.setAttribute('src', blobUrl);
          if (tag === 'SOURCE' && el.parentElement && typeof el.parentElement.load === 'function') {
            el.parentElement.load();
          } else if ((tag === 'VIDEO' || tag === 'AUDIO') && typeof el.load === 'function') {
            el.load();
          }
        })
        .catch(function () {
          try {
            el.dispatchEvent(new Event('error'));
          } catch (_e) {}
        });
    },
    true
  );

  function applyPewterBranding() {
    if (document.title && document.title.indexOf('Cinny') !== -1) {
      document.title = document.title.replace(/\bCinny\b/g, 'Pewter');
    }

    var logos = document.querySelectorAll('img[alt="Cinny Logo"], img[alt="Cinny logo"]');
    for (var i = 0; i < logos.length; i += 1) {
      var img = logos[i];
      if (img.getAttribute('src') !== '/favicon.svg') {
        img.setAttribute('src', '/favicon.svg');
      }
      var next = img.nextElementSibling;
      if (next && next.textContent === 'Cinny') {
        next.textContent = 'Pewter';
      }
    }

    var footerAbout = document.querySelector('a[href="https://cinny.in"]');
    if (footerAbout && !footerAbout.dataset.pewterBound) {
      footerAbout.dataset.pewterBound = '1';
      footerAbout.setAttribute('href', 'https://github.com/intentionallydense/pewter/tree/main/web');
      footerAbout.textContent = 'Pewter Source (AGPLv3)';
    }

    var footerVer = document.querySelector('a[href="https://github.com/ajbura/cinny/releases"]');
    if (footerVer && !footerVer.dataset.pewterBound) {
      footerVer.dataset.pewterBound = '1';
      footerVer.setAttribute('href', 'https://github.com/cinnyapp/cinny/releases/tag/v4.12.8');
      footerVer.textContent = 'Cinny v4.12.8';
    }

    var footerTw = document.querySelector('a[href="https://twitter.com/cinnyapp"]');
    if (footerTw) {
      footerTw.style.display = 'none';
    }

    var switches = document.querySelectorAll('[role="switch"][aria-checked="true"]');
    for (var j = 0; j < switches.length; j += 1) {
      var sw = switches[j];
      if (sw.dataset.pewterChecked) continue;
      var card = sw.parentElement && sw.parentElement.parentElement;
      var text = card ? card.textContent || '' : '';
      if (text.indexOf('End-to-End Encryption') !== -1) {
        sw.dataset.pewterChecked = '1';
        sw.click();
      }
    }
  }

  function renderPewterMath() {
    if (!window.katex || typeof window.katex.renderToString !== 'function') return;
    var nodes = document.querySelectorAll('[data-message-id] [data-mx-maths]');
    for (var i = 0; i < nodes.length; i += 1) {
      var el = nodes[i];
      if (el.closest('[contenteditable="true"], textarea, input')) continue;
      var tex = el.getAttribute('data-mx-maths');
      if (!tex || el.dataset.pewterRenderedTex === tex) continue;
      el.dataset.pewterRenderedTex = tex;
      var isDisplay = el.tagName === 'DIV';
      try {
        var html = window.katex.renderToString(tex, {
          displayMode: isDisplay,
          throwOnError: false,
          trust: false,
          strict: 'ignore',
        });
        var sr = el.shadowRoot || el.attachShadow({ mode: 'open' });
        sr.innerHTML =
          '<link rel="stylesheet" href="/katex/katex.min.css" />' +
          '<style>:host{display:' +
          (isDisplay ? 'block;margin:0.45em 0;overflow-x:auto;' : 'inline;') +
          'color:inherit;}.katex{color:inherit;font-size:1.03em;}.katex-display{margin:0.25em 0;}</style>' +
          html;
      } catch (_e) {
        // leave fallback text untouched
      }
    }
  }

  /* Voice-to-text dictation button in Cinny's RoomInput composer:
   * Records compressed Opus/AAC audio via MediaRecorder, POSTs to `/_pewter/transcribe`
   * with `Authorization: Bearer <cinny_access_token>`, and pastes the Whisper transcript
   * into Slate's editable leaf so Slate's internal React state stays 100% in sync. */
  var voiceState = {
    mode: 'idle', // 'idle' | 'recording' | 'transcribing'
    recorder: null,
    stream: null,
    chunks: [],
    mimeType: '',
    startedAt: 0,
    timerId: null,
    cancelled: false,
    btn: null,
    svgCls: '',
  };

  var MIC_PATHS =
    '<rect x="9" y="3" width="6" height="11" rx="3" stroke="currentColor" stroke-width="1.8" fill="none"/>' +
    '<path d="M5.5 10.5v.5a6.5 6.5 0 0 0 13 0v-.5M12 17.5V21M8.5 21h7" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" fill="none"/>';
  var STOP_PATHS = '<rect x="6" y="6" width="12" height="12" rx="2.5" fill="#E14B42"/>';
  var SPIN_PATHS =
    '<circle cx="12" cy="12" r="8" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-dasharray="34 18" fill="none">' +
    '<animateTransform attributeName="transform" type="rotate" from="0 12 12" to="360 12 12" dur="0.85s" repeatCount="indefinite"/>' +
    '</circle>';

  function pickRecorderMime() {
    if (typeof window.MediaRecorder !== 'function') return '';
    var prefs = [
      'audio/webm;codecs=opus',
      'audio/webm',
      'audio/mp4',
      'audio/ogg;codecs=opus',
      'audio/aac',
    ];
    if (typeof window.MediaRecorder.isTypeSupported === 'function') {
      for (var i = 0; i < prefs.length; i += 1) {
        if (window.MediaRecorder.isTypeSupported(prefs[i])) return prefs[i];
      }
    }
    return '';
  }

  function showVoiceNotice(ed, message) {
    var host = null;
    if (threadUiState && threadUiState.open && threadUiState.mode !== 'list' && threadUiState.drawerEl) {
      host = threadUiState.drawerEl.querySelector('.pt-drawer-foot');
    }
    if (!host) {
      host = ed && ed.parentElement && ed.parentElement.parentElement && ed.parentElement.parentElement.parentElement;
    }
    if (!host) return;
    var existing = host.querySelector('[data-pewter-voice-notice]');
    if (existing) existing.remove();
    var pill = document.createElement('div');
    pill.setAttribute('data-pewter-voice-notice', '1');
    pill.textContent = message;
    pill.style.cssText =
      'font-size:12px;line-height:1.35;padding:4px 10px;margin:0 0 6px 4px;' +
      'border-radius:8px;opacity:0.92;display:inline-block;' +
      'background:rgba(127,127,127,0.16);color:inherit;';
    host.insertBefore(pill, host.firstChild);
    setTimeout(function () {
      if (pill.parentNode) pill.remove();
    }, 3600);
  }

  function formatElapsed(ms) {
    var total = Math.max(0, Math.floor(ms / 1000));
    var m = Math.floor(total / 60);
    var s = total % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function applyVoiceButtonState(btn, svgCls) {
    if (!btn) return;
    var sc = svgCls ? ' class="' + escapeHtml(svgCls) + '"' : '';
    if (voiceState.mode === 'recording') {
      var elapsed = formatElapsed(Date.now() - voiceState.startedAt);
      btn.setAttribute('aria-label', 'Stop voice dictation (' + elapsed + ')');
      btn.setAttribute('title', 'Stop & transcribe (Esc to cancel)');
      btn.disabled = false;
      btn.style.width = 'auto';
      btn.style.paddingLeft = '6px';
      btn.style.paddingRight = '8px';
      btn.style.gap = '4px';
      btn.innerHTML =
        '<svg' + sc + ' focusable="false" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">' +
        STOP_PATHS +
        '</svg>' +
        '<span style="font-size:12px;font-variant-numeric:tabular-nums;color:#E14B42;font-weight:600;">' +
        elapsed +
        '</span>';
    } else if (voiceState.mode === 'transcribing') {
      btn.setAttribute('aria-label', 'Transcribing voice...');
      btn.setAttribute('title', 'Transcribing with Whisper...');
      btn.disabled = true;
      btn.style.width = '';
      btn.style.paddingLeft = '';
      btn.style.paddingRight = '';
      btn.style.gap = '';
      btn.innerHTML =
        '<svg' + sc + ' focusable="false" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">' +
        SPIN_PATHS +
        '</svg>';
    } else {
      btn.setAttribute('aria-label', 'Voice to text');
      btn.setAttribute('title', 'Voice to text (click to dictate)');
      btn.disabled = false;
      btn.style.width = '';
      btn.style.paddingLeft = '';
      btn.style.paddingRight = '';
      btn.style.gap = '';
      btn.innerHTML =
        '<svg' + sc + ' focusable="false" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">' +
        MIC_PATHS +
        '</svg>';
    }
  }

  function updateVoiceButtonUi() {
    applyVoiceButtonState(voiceState.btn, voiceState.svgCls);
    var tDrawer = threadUiState && threadUiState.drawerEl;
    var tMic = tDrawer && tDrawer.querySelector ? tDrawer.querySelector('[data-pt-mic]') : null;
    if (tMic) {
      applyVoiceButtonState(tMic, 'pt-ico');
    }
  }

  function releaseVoiceStream() {
    if (voiceState.timerId) {
      clearInterval(voiceState.timerId);
      voiceState.timerId = null;
    }
    if (voiceState.stream) {
      var tracks = voiceState.stream.getTracks ? voiceState.stream.getTracks() : [];
      for (var i = 0; i < tracks.length; i += 1) {
        try {
          tracks[i].stop();
        } catch (_e) {}
      }
      voiceState.stream = null;
    }
    voiceState.recorder = null;
  }

  function getActiveThreadInput() {
    if (!threadUiState || !threadUiState.open || threadUiState.mode === 'list') return null;
    var drawer = threadUiState.drawerEl || document.getElementById('pewter-thread-drawer');
    if (!drawer) return null;
    return drawer.querySelector('[data-pt-input]');
  }

  function readActiveComposerText() {
    var threadInput = getActiveThreadInput();
    if (threadInput) {
      return String(threadInput.value || '');
    }
    var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
    if (!ed) return '';
    var existingStrings = ed.querySelectorAll('[data-slate-string]');
    var existingText = '';
    for (var i = 0; i < existingStrings.length; i += 1) {
      existingText += existingStrings[i].textContent || '';
    }
    return existingText;
  }

  function activeComposerContainsTail(snippet) {
    var needle = String(snippet || '').trim();
    if (!needle) return false;
    var cur = readActiveComposerText().trim();
    if (!cur) return false;
    return cur.slice(-needle.length) === needle;
  }

  function submitActiveComposer() {
    var threadInput = getActiveThreadInput();
    if (threadInput) {
      if (
        String(threadInput.value || '').trim() ||
        (threadUiState.attachments && threadUiState.attachments.length > 0)
      ) {
        submitThreadComposer();
        return true;
      }
      return false;
    }
    var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
    if (!ed || !readActiveComposerText().trim()) return false;
    var bar = ed.parentElement && ed.parentElement.parentElement;
    var rightCluster =
      bar && bar.children && bar.children.length >= 3 ? bar.children[bar.children.length - 1] : null;
    var sendBtn = rightCluster && rightCluster.lastElementChild;
    if (
      sendBtn &&
      sendBtn.tagName === 'BUTTON' &&
      !sendBtn.hasAttribute('data-pewter-mic') &&
      !sendBtn.disabled &&
      typeof sendBtn.click === 'function'
    ) {
      sendBtn.click();
      return true;
    }
    if (typeof window.KeyboardEvent === 'function') {
      var nl = !!cinnySettings().enterForNewline;
      var kev = new window.KeyboardEvent('keydown', {
        key: 'Enter',
        code: 'Enter',
        keyCode: 13,
        which: 13,
        ctrlKey: nl,
        metaKey: nl,
        bubbles: true,
        cancelable: true,
      });
      ed.dispatchEvent(kev);
      return true;
    }
    return false;
  }

  function insertDictatedText(text, opts) {
    var trimmed = String(text || '').trim();
    if (!trimmed) return false;
    var shouldSubmit = !!(opts && opts.submit);
    recordRecentLocalDictation(trimmed);

    var threadInput = getActiveThreadInput();
    if (threadInput) {
      var curVal = String(threadInput.value || '');
      var start =
        typeof threadInput.selectionStart === 'number' ? threadInput.selectionStart : curVal.length;
      var end =
        typeof threadInput.selectionEnd === 'number' ? threadInput.selectionEnd : curVal.length;
      var before = curVal.slice(0, start);
      var after = curVal.slice(end);
      var padBefore = before.length > 0 && !/\s$/.test(before) ? ' ' : '';
      var padAfter = after.length > 0 && !/^\s/.test(after) ? ' ' : '';
      var piece = padBefore + trimmed + padAfter;
      threadInput.value = before + piece + after;
      var caret = before.length + padBefore.length + trimmed.length;
      try {
        threadInput.focus();
        if (typeof threadInput.setSelectionRange === 'function') {
          threadInput.setSelectionRange(caret, caret);
        }
      } catch (_e) {}
      try {
        threadInput.dispatchEvent(new Event('input', { bubbles: true }));
      } catch (_e2) {}
      if (shouldSubmit) {
        submitThreadComposer();
      }
      return true;
    }

    var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
    if (!ed) return false;

    var existingStrings = ed.querySelectorAll('[data-slate-string]');
    var existingText = '';
    for (var i = 0; i < existingStrings.length; i += 1) {
      existingText += existingStrings[i].textContent || '';
    }
    var needsSpace = existingText.length > 0 && !/\s$/.test(existingText);
    var toInsert = (needsSpace ? ' ' : '') + trimmed;

    ed.focus();
    var leaves = ed.querySelectorAll('[data-slate-string], [data-slate-zero-width]');
    if (leaves.length > 0 && window.getSelection && document.createRange) {
      var leaf = leaves[leaves.length - 1];
      var textNode = leaf.firstChild || leaf;
      var isZero = leaf.hasAttribute('data-slate-zero-width');
      var sel = window.getSelection();
      var range = document.createRange();
      try {
        range.setStart(textNode, isZero ? 0 : (textNode.nodeValue ? textNode.nodeValue.length : 0));
        range.collapse(true);
        sel.removeAllRanges();
        sel.addRange(range);
        document.dispatchEvent(new Event('selectionchange'));
      } catch (_e) {}
    }

    var pasteTimer = setTimeout(function () {
      ed.focus();
      var pasted = false;
      try {
        if (typeof window.DataTransfer === 'function' && typeof window.ClipboardEvent === 'function') {
          var dt = new window.DataTransfer();
          dt.setData('text/plain', toInsert);
          var pasteEv = new window.ClipboardEvent('paste', {
            bubbles: true,
            cancelable: true,
            clipboardData: dt,
          });
          ed.dispatchEvent(pasteEv);
          pasted = true;
        }
      } catch (_e) {
        pasted = false;
      }
      if (!pasted && typeof document.execCommand === 'function') {
        try {
          document.execCommand('insertText', false, toInsert);
        } catch (_e2) {}
      }
      if (shouldSubmit) {
        var sendTimer = setTimeout(function () {
          submitActiveComposer();
        }, 95);
        if (sendTimer && typeof sendTimer.unref === 'function') sendTimer.unref();
      }
    }, 55);
    if (pasteTimer && typeof pasteTimer.unref === 'function') pasteTimer.unref();
    return true;
  }

  function cancelVoiceRecording() {
    if (voiceState.mode !== 'recording') return;
    voiceState.cancelled = true;
    try {
      if (voiceState.recorder && voiceState.recorder.state !== 'inactive') {
        voiceState.recorder.stop();
      }
    } catch (_e) {}
    releaseVoiceStream();
    voiceState.chunks = [];
    voiceState.mode = 'idle';
    updateVoiceButtonUi();
  }

  function startOrStopVoiceDictation(ed) {
    if (voiceState.mode === 'transcribing') return;
    if (voiceState.mode === 'recording') {
      voiceState.cancelled = false;
      try {
        if (voiceState.recorder && voiceState.recorder.state !== 'inactive') {
          voiceState.recorder.stop();
          return;
        }
      } catch (_e) {}
      releaseVoiceStream();
      voiceState.mode = 'idle';
      updateVoiceButtonUi();
      return;
    }

    if (
      !navigator.mediaDevices ||
      typeof navigator.mediaDevices.getUserMedia !== 'function' ||
      typeof window.MediaRecorder !== 'function'
    ) {
      showVoiceNotice(ed, 'Microphone recording is not available in this browser.');
      return;
    }
    var tok = storedAccessToken();
    if (!tok) {
      showVoiceNotice(ed, 'Sign in first to use voice dictation.');
      return;
    }

    navigator.mediaDevices
      .getUserMedia({ audio: true })
      .then(function (stream) {
        var mime = pickRecorderMime();
        var rec = mime ? new window.MediaRecorder(stream, { mimeType: mime }) : new window.MediaRecorder(stream);
        voiceState.stream = stream;
        voiceState.recorder = rec;
        voiceState.chunks = [];
        voiceState.mimeType = rec.mimeType || mime || 'audio/webm';
        voiceState.startedAt = Date.now();
        voiceState.cancelled = false;
        voiceState.mode = 'recording';
        updateVoiceButtonUi();

        voiceState.timerId = setInterval(function () {
          if (voiceState.mode === 'recording') updateVoiceButtonUi();
        }, 500);

        rec.addEventListener('dataavailable', function (e) {
          if (e.data && e.data.size > 0) voiceState.chunks.push(e.data);
        });

        rec.addEventListener('stop', function () {
          var wasCancelled = voiceState.cancelled;
          var parts = voiceState.chunks.slice();
          var ctype = voiceState.mimeType || 'audio/webm';
          voiceState.chunks = [];
          releaseVoiceStream();

          if (wasCancelled || parts.length === 0) {
            voiceState.mode = 'idle';
            updateVoiceButtonUi();
            return;
          }

          var blob = new Blob(parts, { type: ctype });
          if (blob.size < 64) {
            voiceState.mode = 'idle';
            updateVoiceButtonUi();
            return;
          }

          voiceState.mode = 'transcribing';
          updateVoiceButtonUi();

          var fetchFn = origFetch || window.fetch;
          fetchFn
            .call(window, '/_pewter/transcribe', {
              method: 'POST',
              headers: {
                Authorization: 'Bearer ' + (storedAccessToken() || tok),
                'Content-Type': ctype,
              },
              body: blob,
            })
            .then(function (res) {
              return res
                .json()
                .catch(function () {
                  return {};
                })
                .then(function (data) {
                  if (!res.ok) {
                    throw new Error(
                      (data && data.error) ||
                        (res.status === 404 || res.status === 502
                          ? 'Whisper service not active on tin yet'
                          : 'Transcription HTTP ' + res.status)
                    );
                  }
                  return data;
                });
            })
            .then(function (data) {
              voiceState.mode = 'idle';
              updateVoiceButtonUi();
              var curEd = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]') || ed;
              if (data && typeof data.text === 'string' && data.text.trim()) {
                insertDictatedText(data.text, { submit: true });
              } else {
                showVoiceNotice(curEd, 'No speech heard.');
              }
            })
            .catch(function (err) {
              voiceState.mode = 'idle';
              updateVoiceButtonUi();
              var curEd = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]') || ed;
              showVoiceNotice(curEd, (err && err.message) || 'Voice transcription failed.');
            });
        });

        rec.start(250);
      })
      .catch(function (err) {
        releaseVoiceStream();
        voiceState.mode = 'idle';
        updateVoiceButtonUi();
        var msg =
          err && (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError')
            ? 'Microphone permission denied.'
            : 'Could not open microphone.';
        showVoiceNotice(ed, msg);
      });
  }

  window.addEventListener('keydown', function (ev) {
    if (ev && ev.key === 'Escape' && voiceState.mode === 'recording') {
      ev.preventDefault();
      ev.stopPropagation();
      cancelVoiceRecording();
    }
  }, true);

  window.addEventListener('pagehide', function () {
    cancelVoiceRecording();
  });

  function mountPewterVoiceButton() {
    var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
    if (!ed) return;
    var bar = ed.parentElement && ed.parentElement.parentElement;
    if (!bar || !bar.children || bar.children.length < 3) return;
    var rightCluster = bar.children[bar.children.length - 1];
    if (!rightCluster || rightCluster.querySelector('[data-pewter-mic]')) return;

    var sampleBtn = rightCluster.querySelector('button') || bar.querySelector('button');
    var sampleSvg = sampleBtn ? sampleBtn.querySelector('svg') : null;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.setAttribute('data-pewter-mic', '1');
    if (sampleBtn && sampleBtn.className) {
      btn.className = sampleBtn.className;
    }
    voiceState.svgCls = (sampleSvg && sampleSvg.getAttribute('class')) || '';
    voiceState.btn = btn;
    updateVoiceButtonUi();

    btn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      startOrStopVoiceDictation(ed);
    });

    var sendBtn = rightCluster.lastElementChild;
    if (sendBtn) {
      rightCluster.insertBefore(btn, sendBtn);
    } else {
      rightCluster.appendChild(btn);
    }
  }

  /* Remote / Apple Watch whisper dictation feed (`GET /_pewter/dictate/events`):
   * Syncs to current head on startup (omitting `after` so history never replays), then
   * long-polls while a composer is mounted and the tab is visible.
   * - On iOS/touch devices (Stannum Pewter tile on iPhone) or when auto-insert is toggled on,
   *   waits 380 ms to verify `germanium-paster` didn't already `⌘V` the exact phrase into
   *   this composer, then inserts directly.
   * - On desktop with auto-insert off, silently skips if `germanium-paster` already pasted
   *   into the focused composer, or shows a 1-click `⌚ Insert` chip above the composer. */
  var DICTATE_AUTO_KEY = 'pewter_dictate_auto';
  var DICTATE_MAX_AGE_SEC = 35;
  var DICTATE_RECENT_LOCAL_MS = 12000;
  var dictateFeedState = {
    running: false,
    inFlight: false,
    abortCtrl: null,
    timerId: null,
    epoch: null,
    after: null,
    seenIds: [],
    seenSet: new Set(),
    recentLocal: [],
    backoffMs: 1200,
    disabled: false,
  };

  function recordRecentLocalDictation(raw) {
    var s = String(raw || '').trim();
    if (!s) return;
    var now = Date.now();
    var keep = [];
    for (var i = 0; i < dictateFeedState.recentLocal.length; i += 1) {
      var entry = dictateFeedState.recentLocal[i];
      if (now - entry.ts <= DICTATE_RECENT_LOCAL_MS && entry.text !== s) {
        keep.push(entry);
      }
    }
    keep.push({ text: s, ts: now });
    if (keep.length > 16) keep = keep.slice(keep.length - 16);
    dictateFeedState.recentLocal = keep;
  }

  // Capture local `⌘V` pastes and pre-Return composer inputs so when `germanium-paster`
  // pastes at +0 ms and presses Return at +150 ms (clearing the composer before +380 ms),
  // Pewter web recognizes the whisper was already sent and suppresses duplicate banners/sends.
  document.addEventListener(
    'paste',
    function (ev) {
      try {
        var clip = ev && ev.clipboardData && ev.clipboardData.getData && ev.clipboardData.getData('text/plain');
        if (clip) recordRecentLocalDictation(clip);
      } catch (_e) {}
      recordRecentLocalDictation(readActiveComposerText());
    },
    true
  );

  document.addEventListener(
    'input',
    function () {
      recordRecentLocalDictation(readActiveComposerText());
    },
    true
  );

  document.addEventListener(
    'keydown',
    function (ev) {
      if (ev && ev.key === 'Enter') {
        recordRecentLocalDictation(readActiveComposerText());
      }
    },
    true
  );

  function timelineRecentlyContainsText(snippet) {
    var needle = String(snippet || '').replace(/\s+/g, ' ').trim();
    if (!needle) return false;
    var scope =
      threadUiState && threadUiState.open && threadUiState.mode !== 'list' && threadUiState.drawerEl
        ? threadUiState.drawerEl
        : document.body;
    if (!scope || typeof scope.querySelectorAll !== 'function') return false;
    var nodes = scope.querySelectorAll('.pt-msg-body, [dir="auto"]');
    var start = Math.max(0, nodes.length - 8);
    for (var i = nodes.length - 1; i >= start; i -= 1) {
      var txt = String((nodes[i] && nodes[i].textContent) || '').replace(/\s+/g, ' ').trim();
      if (txt && txt === needle) return true;
    }
    return false;
  }

  function wasDictationAlreadyHandled(snippet) {
    var needle = String(snippet || '').trim();
    if (!needle) return false;
    if (activeComposerContainsTail(needle)) return true;
    var now = Date.now();
    for (var i = dictateFeedState.recentLocal.length - 1; i >= 0; i -= 1) {
      var entry = dictateFeedState.recentLocal[i];
      if (now - entry.ts <= DICTATE_RECENT_LOCAL_MS && entry.text.slice(-needle.length) === needle) {
        return true;
      }
    }
    return timelineRecentlyContainsText(needle);
  }

  function isDictateAutoEnabled() {
    try {
      var pref = window.localStorage && window.localStorage.getItem(DICTATE_AUTO_KEY);
      if (pref === '1') return true;
      if (pref === '0') return false;
    } catch (_e) {}
    var ua = (window.navigator && window.navigator.userAgent) || '';
    var touchPts = Number((window.navigator && window.navigator.maxTouchPoints) || 0);
    return /iPhone|iPad|iPod|Android/i.test(ua) || (touchPts > 1 && /Macintosh/i.test(ua));
  }

  function setDictateAutoEnabled(on) {
    try {
      if (window.localStorage) {
        window.localStorage.setItem(DICTATE_AUTO_KEY, on ? '1' : '0');
      }
    } catch (_e) {}
  }

  function findDictateBannerHost() {
    var threadInput = getActiveThreadInput();
    if (threadInput) {
      var drawer = threadUiState.drawerEl || document.getElementById('pewter-thread-drawer');
      var foot = drawer && drawer.querySelector('.pt-drawer-foot');
      if (foot) return foot;
    }
    var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
    return (
      ed &&
      ed.parentElement &&
      ed.parentElement.parentElement &&
      ed.parentElement.parentElement.parentElement
    );
  }

  function dismissDictateBanners() {
    var old = document.querySelectorAll('[data-pewter-dictate-bar]');
    for (var i = 0; i < old.length; i += 1) {
      old[i].remove();
    }
  }

  function showDictateChip(item) {
    var host = findDictateBannerHost();
    if (!host) return;
    dismissDictateBanners();

    var text = String((item && item.text) || '').trim();
    if (!text) return;
    var preview = text.length > 84 ? text.slice(0, 82) + '…' : text;
    var srcLabel = item && item.source ? String(item.source) : 'watch';

    var bar = document.createElement('div');
    bar.setAttribute('data-pewter-ui', '1');
    bar.setAttribute('data-pewter-dictate-bar', '1');
    bar.style.cssText =
      'display:flex;align-items:center;gap:8px;padding:6px 10px;margin:0 0 6px 0;' +
      'border-radius:8px;font-size:12.5px;line-height:1.35;' +
      'background:var(--pt-sv,rgba(127,127,127,0.16));color:var(--pt-on-sv,inherit);' +
      'box-shadow:inset 0 0 0 1px var(--pt-sv-line,rgba(127,127,127,0.24));';

    var badge = document.createElement('span');
    badge.textContent = '⌚ ' + srcLabel + ':';
    badge.style.cssText = 'font-weight:600;opacity:0.8;flex:none;';

    var snippet = document.createElement('span');
    snippet.textContent = '“' + preview + '”';
    snippet.title = text;
    snippet.style.cssText =
      'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';

    var mkChipBtn = function (label, primary) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = label;
      b.style.cssText =
        'flex:none;cursor:pointer;border:0;border-radius:6px;padding:3px 9px;' +
        'font:inherit;font-size:12px;font-weight:600;' +
        (primary
          ? 'background:var(--pt-primary,#2E5275);color:var(--pt-on-primary,#FFFFFF);'
          : 'background:rgba(127,127,127,0.18);color:inherit;');
      return b;
    };

    var sendChipBtn = mkChipBtn('Send', true);
    sendChipBtn.setAttribute('data-pewter-dictate-send', '1');
    sendChipBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      dismissDictateBanners();
      if (!wasDictationAlreadyHandled(text)) {
        insertDictatedText(text, { submit: true });
      }
    });

    var insertBtn = mkChipBtn('Insert', false);
    insertBtn.setAttribute('data-pewter-dictate-insert', '1');
    insertBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      dismissDictateBanners();
      if (!activeComposerContainsTail(text)) {
        insertDictatedText(text, { submit: false });
      }
    });

    var autoBtn = mkChipBtn('Auto', false);
    autoBtn.title = 'Auto-send incoming Watch whispers in this browser';
    autoBtn.setAttribute('data-pewter-dictate-auto', '1');
    autoBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      setDictateAutoEnabled(true);
      dismissDictateBanners();
      if (!wasDictationAlreadyHandled(text)) {
        insertDictatedText(text, { submit: true });
      }
    });

    var closeBtn = mkChipBtn('×', false);
    closeBtn.title = 'Dismiss';
    closeBtn.setAttribute('aria-label', 'Dismiss dictated text');
    closeBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      dismissDictateBanners();
    });

    bar.appendChild(badge);
    bar.appendChild(snippet);
    bar.appendChild(sendChipBtn);
    bar.appendChild(insertBtn);
    bar.appendChild(autoBtn);
    bar.appendChild(closeBtn);
    host.insertBefore(bar, host.firstChild);
  }

  function deliverDictateItem(item) {
    if (!item || typeof item !== 'object') return;
    var itemId = String(item.id || item.seq || '');
    if (itemId && dictateFeedState.seenSet.has(itemId)) return;
    if (itemId) {
      dictateFeedState.seenSet.add(itemId);
      dictateFeedState.seenIds.push(itemId);
      if (dictateFeedState.seenIds.length > 128) {
        var oldest = dictateFeedState.seenIds.shift();
        dictateFeedState.seenSet.delete(oldest);
      }
    }
    var text = String(item.text || '').trim();
    if (!text) return;
    var ts = Number(item.ts || 0);
    if (ts > 0 && Date.now() / 1000 - ts > DICTATE_MAX_AGE_SEC) return;

    // Wait briefly so macOS `germanium-paster` (if active on this machine and focused on this tab)
    // finishes its CGEvent ⌘V (+0 ms) and Return (+150 ms) first; if already pasted/sent, skip!
    var delayMs = isDictateAutoEnabled() ? 420 : 380;
    var h = setTimeout(function () {
      if (wasDictationAlreadyHandled(text)) {
        dismissDictateBanners();
        return;
      }
      if (isDictateAutoEnabled()) {
        insertDictatedText(text, { submit: true });
      } else {
        showDictateChip(item);
      }
    }, delayMs);
    if (h && typeof h.unref === 'function') h.unref();
  }

  function hasMountedComposer() {
    if (getActiveThreadInput()) return true;
    return !!document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
  }

  function stopDictateFeed() {
    dictateFeedState.running = false;
    if (dictateFeedState.timerId) {
      clearTimeout(dictateFeedState.timerId);
      dictateFeedState.timerId = null;
    }
    if (dictateFeedState.abortCtrl) {
      try {
        dictateFeedState.abortCtrl.abort();
      } catch (_e) {}
      dictateFeedState.abortCtrl = null;
    }
  }

  function scheduleNextDictatePoll(ms) {
    if (!dictateFeedState.running || dictateFeedState.disabled) return;
    if (dictateFeedState.timerId) clearTimeout(dictateFeedState.timerId);
    var h = setTimeout(function () {
      dictateFeedState.timerId = null;
      stepDictatePoll();
    }, Math.max(40, ms));
    if (h && typeof h.unref === 'function') h.unref();
    dictateFeedState.timerId = h;
  }

  function stepDictatePoll() {
    if (!dictateFeedState.running || dictateFeedState.inFlight || dictateFeedState.disabled) return;
    if (document.visibilityState && document.visibilityState !== 'visible') {
      stopDictateFeed();
      return;
    }
    var tok = storedAccessToken();
    if (!tok || !hasMountedComposer()) {
      stopDictateFeed();
      return;
    }

    var qs = dictateFeedState.after === null
      ? '?wait=0'
      : '?after=' + encodeURIComponent(String(dictateFeedState.after)) + '&wait=25';
    var ctrl = typeof window.AbortController === 'function' ? new window.AbortController() : null;
    dictateFeedState.abortCtrl = ctrl;
    dictateFeedState.inFlight = true;

    var fetchFn = origFetch || window.fetch;
    var reqOpts = {
      method: 'GET',
      headers: { Authorization: 'Bearer ' + tok },
    };
    if (ctrl) reqOpts.signal = ctrl.signal;

    fetchFn
      .call(window, '/_pewter/dictate/events' + qs, reqOpts)
      .then(function (res) {
        if (res.status === 401 || res.status === 403 || res.status === 404) {
          var statusErr = new Error('dictate HTTP ' + res.status);
          statusErr.status = res.status;
          throw statusErr;
        }
        return res
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!res.ok) {
              var e2 = new Error('dictate HTTP ' + res.status);
              e2.status = res.status;
              throw e2;
            }
            return data;
          });
      })
      .then(function (data) {
        dictateFeedState.inFlight = false;
        dictateFeedState.abortCtrl = null;
        if (!data || typeof data.next !== 'number') {
          scheduleNextDictatePoll(10000);
          return;
        }
        dictateFeedState.backoffMs = 1200;
        var epoch = String(data.epoch || '');
        if (dictateFeedState.epoch !== null && epoch && epoch !== dictateFeedState.epoch) {
          dictateFeedState.epoch = epoch;
          dictateFeedState.after = data.next;
          scheduleNextDictatePoll(80);
          return;
        }
        var wasInitialSync = dictateFeedState.after === null;
        if (epoch) dictateFeedState.epoch = epoch;
        dictateFeedState.after = data.next;
        if (!wasInitialSync && Array.isArray(data.items)) {
          for (var i = 0; i < data.items.length; i += 1) {
            deliverDictateItem(data.items[i]);
          }
        }
        scheduleNextDictatePoll(60);
      })
      .catch(function (err) {
        dictateFeedState.inFlight = false;
        dictateFeedState.abortCtrl = null;
        if (!dictateFeedState.running) return;
        if (err && err.name === 'AbortError') return;
        if (err && (err.status === 401 || err.status === 403)) {
          stopDictateFeed();
          return;
        }
        var waitMs = err && err.status === 404 ? 30000 : dictateFeedState.backoffMs;
        dictateFeedState.backoffMs = Math.min(20000, Math.round(dictateFeedState.backoffMs * 1.7));
        scheduleNextDictatePoll(waitMs);
      });
  }

  function ensurePewterDictatePoller() {
    if (dictateFeedState.disabled) return;
    if (document.visibilityState && document.visibilityState !== 'visible') {
      if (dictateFeedState.running) stopDictateFeed();
      return;
    }
    if (!storedAccessToken() || !hasMountedComposer()) {
      if (dictateFeedState.running) stopDictateFeed();
      return;
    }
    if (!dictateFeedState.running) {
      dictateFeedState.running = true;
      stepDictatePoll();
    }
  }

  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') {
      ensurePewterDictatePoller();
    } else {
      stopDictateFeed();
    }
  });

  window.addEventListener('pagehide', function () {
    stopDictateFeed();
  });

  /* ==========================================================================
   * Sidebar Thread Tree & Full-Column Channel Thread View (MSC3440 + Pins)
   *
   * Upstream Cinny v4.12.8 initializes matrix-js-sdk with `threadSupport: false`,
   * rendering `m.thread` replies flat in the room timeline with no sidebar cards
   * or dedicated thread view. Pewter bridges Continuwuity's live `/threads` and
   * `/relations/{rootId}/m.thread` endpoints (plus `m.room.pinned_events` so
   * 0-reply topic roots in `#research` appear immediately as cards):
   *   1. Appends collapsible thread rows inside each sidebar virtual row (`[data-index]`),
   *      where `@tanstack/react-virtual`'s `ResizeObserver` (`measureElement`)
   *      automatically shifts subsequent channels without overlap.
   *   2. Mounts `#pewter-thread-drawer` on `document.body` (outside `#root` so
   *      React Fiber reconciliation is untouched) and aligns its bounding rect
   *      1-for-1 over Cinny's main room column so an open thread reads at full
   *      comfortable width just like switching into a sub-channel.
   *   3. Renders timeline thread pills on root messages and hooks Cinny's native
   *      `Thread ↳` reply rows, plus a `+` button to start new threads.
   * ========================================================================== */

  var aliasToRoomId = new Map();
  var roomIdToMeta = new Map(); // roomId -> { alias: '#...', name: '...' }
  var roomMembersCache = new Map(); // roomId -> Map<userId, displayName>
  var roomMembersInflight = new Map();
  var aliasResolveInflight = new Map();
  var eventByIdCache = new Map(); // roomId + '|' + eventId -> event
  var roomThreadsCache = new Map(); // roomId -> { items: [...], pinnedSet: Set, replyToRoot: Map, fetchedAt: number }
  var roomThreadsInflight = new Map();
  var THREAD_CACHE_TTL_MS = 45000;

  var threadUiState = {
    open: false,
    mode: 'thread', // 'thread' | 'list' | 'create'
    fromList: false,
    roomId: null,
    rootId: null,
    loading: false,
    sending: false,
    error: '',
    rootEvent: null,
    replies: [],
    attachments: [], // [{ id, file, name, size, mime, previewUrl, isImage }]
    editingEventId: null,
    editingOrigBody: '',
    mentionItems: [],
    mentionIndex: 0,
    mentionRange: null, // { start, end }
    lightboxOpen: false,
    lightboxEl: null,
    drawerEl: null,
    backdropEl: null,
    colResizeObs: null,
    observedCol: null,
    lastColRectSig: '',
    lastUrl: '',
    listSig: '',
    syncScheduled: false,
  };

  /* Thread UI tokens: every colour resolves to Cinny's live `folds` theme variable
   * (so Stannum Dark / Pewter Light / Silver / Butter all track automatically), with a
   * light + dark literal fallback in case a Cinny bump renames the hashed `--oq6d07*` names.
   * [alias, folds suffix, light fallback, dark fallback] */
  var PT_TOKENS = [
    ['bg', '0', '#EAE7DF', '#141619'], // Background.Container (sidebar)
    ['bg-hover', '1', '#E1DDD3', '#1C1F24'],
    ['bg-active', '2', '#D6D1C6', '#252930'],
    ['bg-line', '3', '#C7C2B5', '#30353E'],
    ['on-bg', '4', '#191918', '#ECEAE4'],
    ['surface', '5', '#F5F3EE', '#1B1E23'], // Surface.Container (timeline)
    ['surface-hover', '6', '#ECEAE3', '#242830'],
    ['surface-active', '7', '#E2DFD6', '#2D323C'],
    ['surface-line', '8', '#D3CFC4', '#393F4B'],
    ['on-surface', '9', '#191918', '#ECEAE4'],
    ['sv', 'a', '#E2DFD6', '#252930'], // SurfaceVariant.Container (composer, chips, code)
    ['sv-hover', 'b', '#D8D4CA', '#2E333C'],
    ['sv-active', 'c', '#CDC9BD', '#383E49'],
    ['sv-line', 'd', '#BEB9AC', '#454C59'],
    ['on-sv', 'e', '#191918', '#ECEAE4'],
    ['primary', 'f', '#2E5275', '#9BB9DA'],
    ['primary-hover', 'g', '#284867', '#8CAED4'],
    ['on-primary', 'j', '#FFFFFF', '#152333'],
    ['secondary', 'p', '#222426', '#E6E4DC'],
    ['on-secondary', 't', '#F5F3EE', '#141619'],
    ['critical', '1j', '#A12720', '#E69A94'],
    ['focus', '1t', 'rgba(46,82,117,0.5)', 'rgba(155,185,218,0.5)'],
    ['shadow', '1u', 'rgba(20,22,24,0.16)', 'rgba(0,0,0,0.85)'],
    ['overlay', '1v', 'rgba(20,22,24,0.5)', 'rgba(10,12,15,0.78)'],
  ];

  function ptTokenBlock(fallbackIdx) {
    return PT_TOKENS.map(function (t) {
      return '--pt-' + t[0] + ':var(--oq6d07' + t[1] + ',' + t[fallbackIdx] + ');';
    }).join('');
  }

  function ensureThreadStyles() {
    if (document.getElementById('pewter-threads-style')) return;
    var st = document.createElement('style');
    st.id = 'pewter-threads-style';
    // Metrics below are Cinny v4.12.8 / folds values read from the shipped stylesheet, in rem so
    // they follow Cinny's page-zoom setting: T400 15/22, T300 14/20, T200 12/18, L400 12/16 600,
    // H5 16/22 600, Header 600 = 3.375rem, Avatar 300 = 2.25rem, IconButton 400 = .5rem pad + 1.5rem
    // icon, Badge 400 = 1rem, NavItem = 2.25rem, radii R300 .25rem / R400 .5rem.
    var BTN =
      '.pewter-thread-toggle,.pewter-thread-add,.pewter-thread-card,.pewter-timeline-pill,' +
      '.pewter-timeline-chip,.pewter-header-threads-btn,.pt-icon-btn,.pt-comp-btn,.pt-send-btn,' +
      '.pt-trow,.pt-text-btn,.pt-file-btn,.pt-chip-rm,.pt-mention-item,.pt-react-pill,.pt-lb-btn';
    st.textContent = [
      'body#appBody{' + ptTokenBlock(2) + '--pt-link:var(--tc-link,#244F7A);}',
      'body#appBody.dark-theme,body#appBody.butter-theme{' + ptTokenBlock(3) + '--pt-link:var(--tc-link,#A3C2E3);}',

      /* --- shared primitives ------------------------------------------------ */
      BTN +
        '{-webkit-appearance:none;appearance:none;box-sizing:border-box;margin:0;padding:0;border:0;' +
        'background:transparent;color:inherit;font:inherit;letter-spacing:inherit;text-align:left;' +
        'cursor:pointer;-webkit-tap-highlight-color:transparent;}',
      BTN.split(',').join(':focus-visible,') +
        ':focus-visible{outline:.1875rem solid var(--pt-focus);outline-offset:-.1875rem;}',
      '.pt-ico{display:block;flex:none;width:1.5rem;height:1.5rem;}',
      '.pt-ico-50{width:1rem;height:1rem;}',
      '.pt-ico-100{width:1.125rem;height:1.125rem;}',
      '.pt-ico-200{width:1.25rem;height:1.25rem;}',
      '.pt-badge{position:absolute;left:.1875rem;top:.1875rem;display:inline-flex;align-items:center;' +
        'justify-content:center;box-sizing:border-box;height:1rem;min-width:1rem;padding:0 .25rem;' +
        'border-radius:9999px;background:var(--pt-secondary);color:var(--pt-on-secondary);' +
        'font-size:.75rem;line-height:1rem;font-weight:600;pointer-events:none;}',
      '.pt-avatar{position:relative;display:inline-flex;align-items:center;justify-content:center;' +
        'flex:none;width:2.25rem;height:2.25rem;border-radius:.5rem;overflow:hidden;' +
        'color:var(--pt-surface);user-select:none;}',
      '.pt-avatar[data-loaded="1"]{background-color:transparent !important;}',
      '.pt-avatar[data-loaded="1"] .pt-ico{visibility:hidden;}',
      '.pt-avatar-img{position:absolute;top:0;left:0;width:100%;height:100%;object-fit:cover;border-radius:inherit;}',
      '[data-message-id][data-pewter-thread-reply="1"]{display:none !important;}',

      /* --- sidebar thread tree (Background container, NavItem idiom) -------- */
      '.pewter-thread-tree{margin:.125rem 0 .375rem;padding:0;user-select:none;color:var(--pt-on-bg);}',
      '.pewter-thread-tree-head{display:flex;align-items:center;gap:.25rem;height:1.5rem;padding-right:.25rem;}',
      '.pewter-thread-toggle{flex:1;min-width:0;display:flex;align-items:center;gap:.75rem;height:1.5rem;' +
        'padding:0 .5rem 0 .75rem;border-radius:.5rem;font-size:.75rem;line-height:1rem;font-weight:500;}',
      '.pewter-thread-toggle>*{opacity:.75;}',
      '.pewter-thread-toggle:hover>*,.pewter-thread-toggle:focus-visible>*{opacity:1;}',
      '.pewter-thread-toggle-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pewter-thread-add{flex:none;display:inline-flex;align-items:center;justify-content:center;' +
        'width:1.5rem;height:1.5rem;border-radius:.25rem;}',
      '.pewter-thread-add .pt-ico{opacity:.75;}',
      '.pewter-thread-add:hover,.pewter-thread-add:focus-visible{background:var(--pt-bg-hover);}',
      '.pewter-thread-add:hover .pt-ico,.pewter-thread-add:focus-visible .pt-ico{opacity:1;}',
      '.pewter-thread-add:active{background:var(--pt-bg-active);}',
      // Rows start 1.75rem in, text lands at 2.5rem = exactly under the room name; the single
      // guide line sits at 1.25rem = the centre of the room's `#` icon and of the chevron above.
      '.pewter-thread-cards{position:relative;display:flex;flex-direction:column;padding-left:1.75rem;}',
      '.pewter-thread-cards::before{content:"";position:absolute;left:calc(1.25rem - .5px);top:.125rem;' +
        'bottom:.375rem;width:1px;background:var(--pt-bg-line);}',
      '.pewter-thread-card{display:flex;align-items:center;gap:.5rem;width:100%;min-height:2rem;' +
        'padding:0 .75rem;border-radius:.5rem;font-size:.875rem;line-height:1.25rem;font-weight:500;}',
      '.pewter-thread-card:hover,.pewter-thread-card:focus-visible{background:var(--pt-bg-hover);}',
      '.pewter-thread-card:active,.pewter-thread-card[data-active="1"]{background:var(--pt-bg-active);}',
      '.pewter-thread-card-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;opacity:.75;}',
      '.pewter-thread-card:hover .pewter-thread-card-title,' +
        '.pewter-thread-card[data-active="1"] .pewter-thread-card-title,' +
        '.pewter-thread-card[data-unread="1"] .pewter-thread-card-title{opacity:1;}',
      '.pewter-thread-card[data-unread="1"]{font-weight:600;}',
      '.pewter-thread-dot{flex:none;width:.5rem;height:.5rem;border-radius:9999px;background:var(--pt-secondary);}',
      '.pewter-thread-count{flex:none;min-width:1rem;text-align:center;font-size:.75rem;line-height:1rem;' +
        'font-weight:500;font-variant-numeric:tabular-nums;opacity:.65;}',
      // When a thread inside this room is active as the main channel view, de-highlight the parent
      // `#room` row so only the active thread row carries the selected BackgroundActive fill.
      'div[aria-selected="true"][data-pewter-thread-active="1"]{background-color:transparent !important;}',
      'div[aria-selected="true"][data-pewter-thread-active="1"]:hover{background-color:var(--pt-bg-hover) !important;}',

      /* --- room header button (folds IconButton 400, fill None + pin-style badge) */
      '.pewter-header-threads-btn{position:relative;display:inline-flex;align-items:center;' +
        'justify-content:center;flex:none;padding:.5rem;border-radius:.5rem;line-height:1;}',
      '.pewter-header-threads-btn:hover,.pewter-header-threads-btn:focus-visible{background:var(--pt-surface-hover);}',
      '.pewter-header-threads-btn:active,.pewter-header-threads-btn[aria-pressed="true"]{background:var(--pt-surface-active);}',

      /* --- timeline: thread summary under roots, hooked Cinny indicator ------ */
      '.pewter-timeline-pill{display:inline-flex;align-items:center;align-self:flex-start;gap:.375rem;' +
        'max-width:100%;height:1.625rem;margin:.25rem 0 0;padding:0 .5rem 0 .375rem;border-radius:.25rem;' +
        'background:var(--pt-sv);color:var(--pt-on-sv);box-shadow:inset 0 0 0 1px var(--pt-sv-line);' +
        'font-size:.75rem;line-height:1rem;white-space:nowrap;}',
      '.pewter-timeline-pill:hover,.pewter-timeline-pill:focus-visible{background:var(--pt-sv-hover);}',
      '.pewter-timeline-pill:active{background:var(--pt-sv-active);}',
      '.pewter-timeline-pill .pt-ico,.pewter-tl-count{color:var(--pt-primary);}',
      '.pewter-tl-count{font-weight:600;}',
      '.pewter-tl-meta{min-width:0;overflow:hidden;text-overflow:ellipsis;opacity:.75;}',
      '.pewter-timeline-chip{display:inline-flex;align-items:center;align-self:flex-start;gap:.25rem;' +
        'max-width:100%;margin:.125rem 0 0;font-size:.75rem;line-height:1rem;font-weight:600;opacity:.75;}',
      '.pewter-timeline-chip:hover,.pewter-timeline-chip:focus-visible{opacity:1;color:var(--pt-primary);}',
      '.pewter-timeline-chip>span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pewter-tl-outdent{margin-left:3rem;}',
      'button[data-pewter-thread-hook]{border-radius:.25rem;}',
      'button[data-pewter-thread-hook]:hover,button[data-pewter-thread-hook]:focus-visible{color:var(--pt-primary);}',

      /* --- thread pane shell (full-width channel view over Cinny's main room column) --- */
      '#pewter-thread-backdrop{display:none !important;}',
      '#pewter-thread-drawer{position:fixed;top:var(--pt-col-top,0px);left:var(--pt-col-left,0px);' +
        'width:var(--pt-col-width,100vw);height:var(--pt-col-height,100vh);z-index:89;' +
        'display:none;flex-direction:column;box-sizing:border-box;background:var(--pt-surface);' +
        'color:var(--pt-on-surface);font-size:.9375rem;line-height:1.375rem;font-weight:400;}',
      'body.pewter-thread-drawer-open #pewter-thread-drawer{display:flex;}',
      '.pt-drawer-head{flex:none;display:flex;align-items:center;gap:.5rem;box-sizing:border-box;' +
        'height:3.375rem;padding:0 .5rem 0 1rem;border-bottom:1px solid var(--pt-surface-line);}',
      '#pewter-thread-drawer[data-pt-mode="thread"] .pt-drawer-head,' +
        '#pewter-thread-drawer[data-pt-mode="create"] .pt-drawer-head{padding-left:.5rem;}',
      '.pt-head-avatar{width:2rem;height:2rem;border-radius:.5rem;background:var(--pt-sv);color:var(--pt-on-sv);}',
      '.pt-drawer-titles{flex:1;min-width:0;display:flex;flex-direction:column;}',
      '.pt-drawer-title{font-size:1rem;line-height:1.375rem;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-drawer-sub{display:flex;align-items:center;gap:.375rem;font-size:.75rem;line-height:1.125rem;opacity:.75;' +
        'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-drawer-sub:empty{display:none;}',
      '.pt-sub-room{color:inherit;font-weight:500;cursor:pointer;border:0;padding:0;margin:0;background:transparent;}',
      '.pt-sub-room:hover,.pt-sub-room:focus-visible{color:var(--pt-primary);text-decoration:underline;}',
      '.pt-drawer-actions{flex:none;display:flex;align-items:center;}',
      '.pt-icon-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;padding:.5rem;border-radius:.5rem;line-height:1;}',
      '.pt-icon-btn:hover,.pt-icon-btn:focus-visible{background:var(--pt-surface-hover);}',
      '.pt-icon-btn:active,.pt-icon-btn[aria-pressed="true"]{background:var(--pt-surface-active);}',
      '#pewter-thread-drawer[data-pt-mode="list"] [data-pt-list-btn],' +
        '#pewter-thread-drawer[data-pt-mode="list"] [data-pt-pin],' +
        '#pewter-thread-drawer[data-pt-mode="list"] .pt-drawer-foot,' +
        '#pewter-thread-drawer[data-pt-mode="thread"] [data-pt-new],' +
        '#pewter-thread-drawer[data-pt-mode="create"] [data-pt-new],' +
        '#pewter-thread-drawer[data-pt-mode="create"] [data-pt-pin]{display:none;}',
      '.pt-drawer-list{flex:1;min-height:0;overflow-x:hidden;overflow-y:auto;padding:0 0 1rem;' +
        'scrollbar-width:thin;scrollbar-color:var(--pt-surface-line) transparent;}',
      '.pt-note{padding:1rem 1rem 0;font-size:.875rem;line-height:1.25rem;opacity:.75;}',

      /* --- drawer messages (Cinny Modern layout: flat rows, no cards) -------- */
      '.pt-msg{display:flex;gap:.75rem;margin-top:1rem;padding:.25rem .5rem .25rem 1rem;}',
      '.pt-msg[data-collapsed="1"]{margin-top:0;}',
      '.pt-msg-gutter{flex:none;width:2.25rem;padding-top:.25rem;}',
      '.pt-msg-main{flex:1;min-width:0;display:flex;flex-direction:column;}',
      '.pt-msg-meta{display:flex;align-items:baseline;justify-content:space-between;gap:.75rem;}',
      '.pt-msg-sender{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:550;}',
      '.pt-msg-time{flex:none;font-size:.75rem;line-height:1.125rem;opacity:.75;}',
      '.pt-msg-body{word-break:break-word;overflow-wrap:anywhere;}',
      '.pt-msg-body p{margin:.5rem 0;}',
      '.pt-msg-body h1,.pt-msg-body h2,.pt-msg-body h3,.pt-msg-body h4,.pt-msg-body h5,.pt-msg-body h6' +
        '{margin:1rem 0 0;font-size:1rem;line-height:1.375rem;font-weight:600;}',
      '.pt-msg-body h1{font-size:1.25rem;line-height:1.625rem;}',
      '.pt-msg-body h2{font-size:1.125rem;line-height:1.5rem;}',
      '.pt-msg-body>div>:first-child{margin-top:0;}',
      '.pt-msg-body>div>:last-child{margin-bottom:0;}',
      '.pt-msg-body b,.pt-msg-body strong{font-weight:500;}',
      '.pt-msg-body code,.pt-msg-body pre{font-family:monospace;color:var(--pt-on-sv);background:var(--pt-sv);' +
        'border:1px solid var(--pt-sv-line);border-radius:.25rem;}',
      '.pt-msg-body code{padding:0 .25rem;}',
      '.pt-msg-body pre{margin:.5rem 0;padding:.5rem .75rem;overflow-x:auto;white-space:pre;' +
        'scrollbar-width:thin;scrollbar-color:var(--pt-sv-line) transparent;}',
      '.pt-msg-body pre code{padding:0;border:0;background:transparent;}',
      '.pt-msg-body blockquote{margin:.5rem 0;padding-left:.5rem;border-left:4px solid var(--pt-sv-line);font-style:italic;}',
      '.pt-msg-body a{color:var(--pt-link);}',
      '.pt-msg-body ul,.pt-msg-body ol{margin:.5rem 0;padding:0 .25rem 0 1.5rem;}',
      '.pt-msg-body img,.pt-msg-body video{display:block;width:auto;height:auto;max-width:min(100%,34rem);' +
        'max-height:22rem;object-fit:contain;margin-top:.25rem;border-radius:.375rem;}',
      '.pt-msg-body audio{display:block;width:min(100%,26rem);margin-top:.25rem;}',
      '.pt-msg-edited{margin-left:.375rem;font-size:.75rem;opacity:.6;font-weight:400;}',
      '.pt-media-stack{display:flex;flex-direction:column;align-items:flex-start;gap:.375rem;}',
      '.pt-media-caption{width:100%;}',
      '.pt-img-btn{position:relative;display:inline-block;max-width:min(100%,34rem);padding:0;margin:.125rem 0 0;' +
        'border:1px solid var(--pt-surface-line);border-radius:.375rem;overflow:hidden;background:var(--pt-sv);' +
        'cursor:zoom-in;line-height:0;}',
      '.pt-img-btn img{margin:0;border-radius:0;max-width:min(100%,34rem);max-height:22rem;display:block;}',
      '.pt-img-bar{display:flex;align-items:center;justify-content:space-between;gap:.5rem;max-width:min(100%,34rem);' +
        'font-size:.75rem;line-height:1.125rem;opacity:.75;}',
      '.pt-file-card{display:inline-flex;align-items:center;gap:.625rem;max-width:min(100%,30rem);margin-top:.25rem;' +
        'padding:.5rem .75rem;border-radius:.5rem;background:var(--pt-sv);color:var(--pt-on-sv);' +
        'box-shadow:inset 0 0 0 1px var(--pt-sv-line);}',
      '.pt-file-ico{flex:none;display:inline-flex;align-items:center;justify-content:center;width:2rem;height:2rem;' +
        'border-radius:.375rem;background:var(--pt-surface);color:var(--pt-primary);}',
      '.pt-file-meta{flex:1;min-width:0;display:flex;flex-direction:column;}',
      '.pt-file-name{font-size:.875rem;line-height:1.25rem;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-file-sub{font-size:.75rem;line-height:1rem;opacity:.7;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-file-actions{flex:none;display:flex;align-items:center;gap:.25rem;}',
      '.pt-file-btn{display:inline-flex;align-items:center;justify-content:center;gap:.25rem;height:1.75rem;' +
        'padding:0 .5rem;border-radius:.375rem;font-size:.75rem;font-weight:600;background:var(--pt-surface);' +
        'color:var(--pt-on-surface);box-shadow:inset 0 0 0 1px var(--pt-sv-line);}',
      '.pt-file-btn:hover,.pt-file-btn:focus-visible{background:var(--pt-surface-hover);color:var(--pt-primary);}',
      '.pt-reactions{display:flex;flex-wrap:wrap;gap:.25rem;margin-top:.375rem;}',
      '.pt-react-pill{display:inline-flex;align-items:center;gap:.25rem;height:1.5rem;padding:0 .5rem;' +
        'border-radius:9999px;font-size:.75rem;line-height:1rem;background:var(--pt-sv);color:var(--pt-on-sv);' +
        'box-shadow:inset 0 0 0 1px var(--pt-sv-line);}',
      '.pt-react-pill:hover,.pt-react-pill:focus-visible{background:var(--pt-sv-hover);}',
      '.pt-msg-body hr{margin:.5rem 0;border:0;border-top:1px solid var(--pt-surface-line);}',
      '.pt-msg-body table{border-collapse:collapse;}',
      '.pt-msg-body th,.pt-msg-body td{padding:.25rem .5rem;border:1px solid var(--pt-surface-line);}',
      // Twin of Cinny's day divider: rule, L400 label in Secondary, rule.
      '.pt-divider{display:flex;align-items:center;gap:.75rem;margin-top:1rem;padding:.25rem .5rem .25rem 1rem;' +
        'font-size:.75rem;line-height:1.25rem;font-weight:600;color:var(--pt-secondary);}',
      '.pt-divider::before,.pt-divider::after{content:"";flex:1;border-bottom:1px solid var(--pt-surface-line);}',

      /* --- drawer thread list + empty states -------------------------------- */
      '.pt-trow{display:flex;align-items:center;gap:.75rem;width:calc(100% - 1rem);margin:0 .5rem;' +
        'padding:.5rem;border-radius:.5rem;}',
      '.pt-trow:first-child{margin-top:.5rem;}',
      '.pt-trow:hover,.pt-trow:focus-visible{background:var(--pt-surface-hover);}',
      '.pt-trow:active{background:var(--pt-surface-active);}',
      '.pt-trow-main{flex:1;min-width:0;display:flex;flex-direction:column;}',
      '.pt-trow-title{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-trow[data-unread="1"] .pt-trow-title{font-weight:600;}',
      '.pt-trow-meta{font-size:.75rem;line-height:1.125rem;opacity:.75;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-empty{display:flex;flex-direction:column;gap:.5rem;margin:1rem;padding:1rem;border-radius:.5rem;' +
        'background:var(--pt-sv);color:var(--pt-on-sv);font-size:.875rem;line-height:1.25rem;}',
      '.pt-empty-title{font-size:.9375rem;line-height:1.375rem;font-weight:600;}',
      '.pt-text-btn{align-self:flex-start;display:inline-flex;align-items:center;height:2rem;margin-top:.25rem;' +
        'padding:0 .75rem;border-radius:.5rem;background:var(--pt-primary);color:var(--pt-on-primary);' +
        'font-size:.875rem;line-height:1.125rem;font-weight:500;}',
      '.pt-text-btn:hover,.pt-text-btn:focus-visible{background:var(--pt-primary-hover);}',

      /* --- drawer composer (Cinny RoomInput parity: [+] [editor] [mic] [send]) -- */
      '.pt-drawer-foot{position:relative;flex:none;padding:0 1rem;}',
      '.pt-drawer-err{padding:.25rem 0;font-size:.75rem;line-height:1.125rem;color:var(--pt-critical);}',
      '.pt-edit-bar{display:flex;align-items:center;justify-content:space-between;gap:.5rem;margin-bottom:.375rem;' +
        'padding:.3125rem .625rem;border-radius:.375rem;font-size:.75rem;line-height:1.125rem;' +
        'background:var(--pt-sv);color:var(--pt-on-sv);box-shadow:inset 0 0 0 1px var(--pt-sv-line);}',
      '.pt-edit-label{font-weight:600;color:var(--pt-primary);}',
      '.pt-attach-strip{display:flex;flex-wrap:wrap;gap:.5rem;margin-bottom:.5rem;}',
      '.pt-attach-chip{display:inline-flex;align-items:center;gap:.5rem;max-width:16rem;padding:.375rem .5rem;' +
        'border-radius:.5rem;background:var(--pt-sv);color:var(--pt-on-sv);box-shadow:inset 0 0 0 1px var(--pt-sv-line);}',
      '.pt-attach-thumb{flex:none;width:2.25rem;height:2.25rem;border-radius:.25rem;object-fit:cover;background:var(--pt-surface);}',
      '.pt-attach-meta{flex:1;min-width:0;display:flex;flex-direction:column;}',
      '.pt-attach-name{font-size:.75rem;line-height:1.125rem;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-attach-size{font-size:.6875rem;line-height:1rem;opacity:.7;}',
      '.pt-chip-rm{flex:none;display:inline-flex;align-items:center;justify-content:center;width:1.375rem;height:1.375rem;' +
        'border-radius:.25rem;opacity:.75;}',
      '.pt-chip-rm:hover,.pt-chip-rm:focus-visible{opacity:1;background:var(--pt-sv-hover);}',
      '.pt-mention-menu{position:absolute;left:1rem;right:1rem;bottom:calc(100% + .375rem);max-height:14rem;' +
        'overflow-y:auto;padding:.25rem;border-radius:.5rem;background:var(--pt-surface);color:var(--pt-on-surface);' +
        'box-shadow:0 .375rem 1.25rem var(--pt-shadow),inset 0 0 0 1px var(--pt-surface-line);z-index:95;}',
      '.pt-mention-item{display:flex;align-items:center;gap:.5rem;width:100%;padding:.375rem .5rem;border-radius:.375rem;' +
        'font-size:.875rem;line-height:1.25rem;}',
      '.pt-mention-item:hover,.pt-mention-item[data-active="1"]{background:var(--pt-surface-hover);}',
      '.pt-mention-item .pt-avatar{width:1.5rem;height:1.5rem;border-radius:.375rem;}',
      '.pt-mention-disp{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-mention-uid{font-size:.75rem;opacity:.65;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-composer-row{display:flex;align-items:flex-end;min-height:3rem;padding:0 .375rem;border-radius:.5rem;' +
        'background:var(--pt-sv);color:var(--pt-on-sv);box-shadow:inset 0 0 0 1px var(--pt-sv-line);' +
        'transition:box-shadow .12s ease;}',
      '.pt-composer-row:focus-within{box-shadow:inset 0 0 0 1.5px var(--pt-primary);}',
      '#pewter-thread-drawer[data-drop-active="1"] .pt-composer-row{box-shadow:inset 0 0 0 2px var(--pt-primary);}',
      '.pt-composer-before,.pt-composer-after{flex:none;display:flex;align-items:center;height:3rem;gap:.125rem;}',
      '.pt-comp-btn,.pt-send-btn{display:inline-flex;align-items:center;justify-content:center;min-width:2.125rem;' +
        'height:2.125rem;padding:.3125rem;border-radius:.375rem;line-height:1;}',
      '.pt-comp-btn:hover,.pt-comp-btn:focus-visible,.pt-send-btn:hover,.pt-send-btn:focus-visible{background:var(--pt-sv-hover);}',
      '.pt-comp-btn:active,.pt-send-btn:active{background:var(--pt-sv-active);}',
      '.pt-comp-btn:disabled,.pt-send-btn:disabled{opacity:.38;cursor:default;background:transparent;}',
      '.pt-composer-input{flex:1;min-width:0;display:block;box-sizing:border-box;height:3rem;min-height:3rem;' +
        'max-height:12.5rem;margin:0;padding:.8125rem .375rem;border:0;outline:none;resize:none;' +
        'background:transparent;color:inherit;font:inherit;font-size:.9375rem;line-height:1.375rem;' +
        'letter-spacing:inherit;overflow-y:auto;scrollbar-width:thin;scrollbar-color:var(--pt-sv-line) transparent;}',
      '.pt-composer-input::placeholder{color:inherit;opacity:.5;}',
      '.pt-composer-hint{display:flex;align-items:center;justify-content:space-between;gap:.75rem;height:1.75rem;' +
        'font-size:.75rem;line-height:1.125rem;opacity:.65;white-space:nowrap;overflow:hidden;}',

      /* --- lightbox / file preview modal ------------------------------------ */
      '#pewter-lightbox{position:fixed;inset:0;z-index:160;display:none;flex-direction:column;' +
        'background:var(--pt-overlay);color:#ECEAE4;backdrop-filter:blur(4px);}',
      '#pewter-lightbox[data-open="1"]{display:flex;}',
      '.pt-lb-head{flex:none;display:flex;align-items:center;justify-content:space-between;gap:.75rem;' +
        'height:3.25rem;padding:0 1rem;background:rgba(16,18,22,0.88);border-bottom:1px solid rgba(255,255,255,0.12);}',
      '.pt-lb-title{min-width:0;display:flex;align-items:baseline;gap:.625rem;overflow:hidden;}',
      '.pt-lb-name{font-weight:600;font-size:.9375rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-lb-sub{font-size:.75rem;opacity:.72;white-space:nowrap;}',
      '.pt-lb-actions{flex:none;display:flex;align-items:center;gap:.375rem;}',
      '.pt-lb-btn{display:inline-flex;align-items:center;justify-content:center;gap:.375rem;height:2rem;' +
        'padding:0 .75rem;border-radius:.375rem;font-size:.8125rem;font-weight:600;' +
        'background:rgba(255,255,255,0.12);color:#ECEAE4;}',
      '.pt-lb-btn:hover,.pt-lb-btn:focus-visible{background:rgba(255,255,255,0.22);}',
      '.pt-lb-body{flex:1;min-height:0;display:flex;align-items:center;justify-content:center;padding:1.25rem;overflow:auto;}',
      '.pt-lb-img{max-width:94vw;max-height:calc(92vh - 4rem);width:auto;height:auto;object-fit:contain;' +
        'border-radius:.375rem;box-shadow:0 .75rem 2.5rem rgba(0,0,0,0.65);}',
      '.pt-lb-doc{align-self:flex-start;width:min(92vw,54rem);max-height:calc(90vh - 4.5rem);overflow:auto;' +
        'padding:1.25rem 1.5rem;border-radius:.5rem;background:var(--pt-surface);color:var(--pt-on-surface);' +
        'box-shadow:0 .75rem 2.5rem rgba(0,0,0,0.55),inset 0 0 0 1px var(--pt-surface-line);}',
    ].join('');
    (document.head || document.documentElement).appendChild(st);
  }

  function mxFetchJson(path, opts) {
    var tok = storedAccessToken();
    if (!tok) return Promise.reject(new Error('Not signed in'));
    var base = storedBaseUrl().replace(/\/+$/, '');
    var fetchFn = origFetch || window.fetch;
    var headers = Object.assign(
      { Authorization: 'Bearer ' + tok },
      (opts && opts.headers) || {}
    );
    var reqOpts = Object.assign({}, opts || {}, { headers: headers });
    return fetchFn.call(window, base + path, reqOpts).then(function (res) {
      return res
        .json()
        .catch(function () {
          return {};
        })
        .then(function (data) {
          if (!res.ok) {
            var err = new Error((data && data.error) || 'Matrix HTTP ' + res.status);
            err.status = res.status;
            throw err;
          }
          return data;
        });
    });
  }

  function rememberRoomAlias(roomId, alias, name) {
    if (!roomId) return;
    var cur = roomIdToMeta.get(roomId) || { alias: '', name: '' };
    if (alias && typeof alias === 'string') {
      cur.alias = alias;
      aliasToRoomId.set(alias, roomId);
    }
    if (name && typeof name === 'string') {
      cur.name = name;
    }
    roomIdToMeta.set(roomId, cur);
  }

  var roomMemberAvatars = new Map(); // roomId -> Map<userId, mxc://…>
  var roomMembersLoaded = new Set(); // rooms whose /joined_members has been fetched once
  var avatarBlobByUrl = new Map(); // thumbnail http url -> blob: url (sync hit = no flicker on re-render)
  var userNameColorCache = new Map(); // body.className|roomId|userId -> css colour sampled from Cinny

  // avatarUrl: undefined = unknown (leave as is), 'mxc://…' = set, anything else = clear.
  function rememberMember(roomId, userId, displayName, avatarUrl) {
    if (!roomId || !userId) return;
    var m = roomMembersCache.get(roomId);
    if (!m) {
      m = new Map();
      roomMembersCache.set(roomId, m);
    }
    if (displayName && typeof displayName === 'string') {
      m.set(userId, displayName);
    } else if (!m.has(userId)) {
      m.set(userId, userId.split(':')[0].replace(/^@/, ''));
    }
    if (avatarUrl !== undefined) {
      var a = roomMemberAvatars.get(roomId);
      if (!a) {
        a = new Map();
        roomMemberAvatars.set(roomId, a);
      }
      if (typeof avatarUrl === 'string' && avatarUrl.indexOf('mxc://') === 0) {
        a.set(userId, avatarUrl);
      } else {
        a.delete(userId);
      }
    }
  }

  function ensureRoomMembers(roomId) {
    if (!roomId) return Promise.resolve(new Map());
    // /sync only delivers lazy-loaded members, so fetch the full list (names + avatars) once.
    if (roomMembersLoaded.has(roomId)) {
      return Promise.resolve(roomMembersCache.get(roomId) || new Map());
    }
    if (roomMembersInflight.has(roomId)) return roomMembersInflight.get(roomId);
    var p = mxFetchJson(
      '/_matrix/client/v3/rooms/' + encodeURIComponent(roomId) + '/joined_members'
    )
      .then(function (data) {
        var joined = (data && data.joined) || {};
        var keys = Object.keys(joined);
        for (var i = 0; i < keys.length; i += 1) {
          var uid = keys[i];
          var info = joined[uid] || {};
          rememberMember(roomId, uid, info.display_name || '', info.avatar_url || null);
        }
        roomMembersLoaded.add(roomId);
        roomMembersInflight.delete(roomId);
        return roomMembersCache.get(roomId) || new Map();
      })
      .catch(function () {
        roomMembersInflight.delete(roomId);
        return roomMembersCache.get(roomId) || new Map();
      });
    roomMembersInflight.set(roomId, p);
    return p;
  }

  function senderLabel(roomId, sender) {
    if (!sender) return 'unknown';
    var m = roomMembersCache.get(roomId);
    if (m && m.has(sender)) return m.get(sender);
    return sender.split(':')[0].replace(/^@/, '');
  }

  function memberAvatarMxc(roomId, userId) {
    var a = roomMemberAvatars.get(roomId);
    return (a && a.get(userId)) || null;
  }

  // Cinny's colorMXID(): the avatar-fallback colour, and the name colour only when the
  // "legacy username colour" setting is on (otherwise names take their power-level tag colour).
  function mxUserColorVar(uid) {
    var s = String(uid || '');
    var h = 0;
    for (var i = 0; i < s.length; i += 1) {
      h = (h << 5) - h + s.charCodeAt(i);
      h |= 0;
    }
    return 'var(--mx-uc-' + ((Math.abs(h) % 8) + 1) + ')';
  }

  // Cinny persists its settings atom as JSON under localStorage "settings".
  function cinnySettings() {
    try {
      var raw = window.localStorage.getItem('settings');
      var parsed = raw ? JSON.parse(raw) : null;
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (_e) {
      return {};
    }
  }

  function isViewingRoom(roomId) {
    var curKey = currentActiveRoomKey();
    if (!curKey || !roomId) return false;
    var meta = roomIdToMeta.get(roomId);
    return curKey === roomId || !!(meta && meta.alias && curKey === meta.alias);
  }

  // Cinny renders each timeline name as <button data-user-id style="color:…">; copying that inline
  // colour reproduces whichever scheme is active (power-tag, legacy hash, DM) with no guessing.
  function sampleTimelineNameColors(roomId) {
    var out = new Map();
    if (!isViewingRoom(roomId)) return out;
    var nodes;
    try {
      nodes = document.querySelectorAll('button[data-user-id]');
    } catch (_e) {
      return out;
    }
    for (var i = 0; i < nodes.length; i += 1) {
      var el = nodes[i];
      var uid = el.getAttribute('data-user-id');
      if (!uid || out.has(uid) || !el.style || !el.style.color) continue;
      if (el.closest && el.closest('[data-pewter-ui]')) continue;
      out.set(uid, el.style.color);
    }
    return out;
  }

  function resolveUserNameColor(roomId, userId, sampled, legacy) {
    if (!userId) return '';
    if (legacy) return mxUserColorVar(userId);
    var key = (document.body.className || '') + '|' + roomId + '|' + userId;
    var hit = sampled && sampled.get(userId);
    if (hit) {
      userNameColorCache.set(key, hit);
      return hit;
    }
    return userNameColorCache.get(key) || '';
  }

  function mxcToThumbUrl(mxcUrl, px) {
    if (!mxcUrl || typeof mxcUrl !== 'string' || mxcUrl.indexOf('mxc://') !== 0) return null;
    var rest = mxcUrl.slice(6);
    var slash = rest.indexOf('/');
    if (slash <= 0) return null;
    var size = Number(px) || 96;
    return (
      storedBaseUrl().replace(/\/+$/, '') +
      '/_matrix/client/v1/media/thumbnail/' +
      encodeURIComponent(rest.slice(0, slash)) +
      '/' +
      encodeURIComponent(rest.slice(slash + 1)) +
      '?width=' + size + '&height=' + size + '&method=crop'
    );
  }

  // Cinny's UserAvatar: rounded 36px tile; fallback = filled user glyph on colorMXID(userId).
  // The image is fetched with the Bearer token (works with or without the service worker).
  function buildUserAvatarDom(roomId, userId) {
    var box = document.createElement('span');
    box.className = 'pt-avatar';
    box.setAttribute('aria-hidden', 'true');
    box.style.backgroundColor = mxUserColorVar(userId);
    box.innerHTML = ptIcon(ICON_USER_FILLED, 'pt-ico-200');
    var httpUrl = mxcToThumbUrl(memberAvatarMxc(roomId, userId), 96);
    var tok = storedAccessToken();
    if (!httpUrl || !tok) return box;

    var img = document.createElement('img');
    img.className = 'pt-avatar-img';
    img.setAttribute('alt', '');
    img.setAttribute('draggable', 'false');
    img.addEventListener('load', function () {
      box.setAttribute('data-loaded', '1');
    });
    img.addEventListener('error', function () {
      avatarBlobByUrl.delete(httpUrl); // stale (revoked) blob or failed fetch: keep the fallback tile
      box.removeAttribute('data-loaded');
      if (img.parentNode) img.parentNode.removeChild(img);
    });
    var known = avatarBlobByUrl.get(httpUrl);
    if (known) {
      img.setAttribute('src', known);
    } else {
      fetchAuthenticatedBlobUrl(httpUrl, tok)
        .then(function (blobUrl) {
          avatarBlobByUrl.set(httpUrl, blobUrl);
          img.setAttribute('src', blobUrl);
        })
        .catch(function () {});
    }
    box.appendChild(img);
    return box;
  }

  var PT_MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
    'August', 'September', 'October', 'November', 'December'];
  var PT_WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

  function pad2(n) {
    return (n < 10 ? '0' : '') + n;
  }

  // The dayjs tokens Cinny's "date format" setting offers (default "D MMM YYYY").
  function formatCinnyDate(d, fmt) {
    return String(fmt || 'D MMM YYYY').replace(
      /\[([^\]]*)\]|YYYY|YY|MMMM|MMM|MM|M|DD|D|dddd|ddd/g,
      function (tok, literal) {
        if (tok.charAt(0) === '[') return literal;
        switch (tok) {
          case 'YYYY': return String(d.getFullYear());
          case 'YY': return String(d.getFullYear()).slice(-2);
          case 'MMMM': return PT_MONTHS[d.getMonth()];
          case 'MMM': return PT_MONTHS[d.getMonth()].slice(0, 3);
          case 'MM': return pad2(d.getMonth() + 1);
          case 'M': return String(d.getMonth() + 1);
          case 'DD': return pad2(d.getDate());
          case 'D': return String(d.getDate());
          case 'dddd': return PT_WEEKDAYS[d.getDay()];
          default: return PT_WEEKDAYS[d.getDay()].slice(0, 3);
        }
      }
    );
  }

  // Same output as Cinny's <Time>: local "01:33 PM" (or "13:33" with the 24-hour setting) today,
  // "Yesterday 01:33 PM", otherwise "<date format setting> 01:33 PM".
  function formatLocalTime(ts, settings) {
    if (!ts) return '';
    var d = new Date(Number(ts));
    if (isNaN(d.getTime())) return '';
    var s = settings || cinnySettings();
    var h = d.getHours();
    var time = s.hour24Clock
      ? pad2(h) + ':' + pad2(d.getMinutes())
      : pad2(h % 12 === 0 ? 12 : h % 12) + ':' + pad2(d.getMinutes()) + (h < 12 ? ' AM' : ' PM');
    var now = new Date();
    var dayStart = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    if (dayStart === new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()) return time;
    if (dayStart === new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1).getTime()) {
      return 'Yesterday ' + time;
    }
    return formatCinnyDate(d, s.dateFormatString) + ' ' + time;
  }

  function parseSidebarRoomKey(href) {
    if (!href || typeof href !== 'string') return null;
    var clean = href.split('?')[0].split('#')[0];
    var parts = clean.split('/').filter(Boolean);
    if (parts.length < 2) return null;
    var first = parts[0];
    if (
      first === 'direct' ||
      first === 'explore' ||
      first === 'inbox' ||
      first === 'create' ||
      first === 'login' ||
      first === 'register'
    ) {
      return null;
    }
    var seg = decodeURIComponent(parts[1] || '');
    if (!seg || seg === 'search' || (seg.charAt(0) !== '!' && seg.charAt(0) !== '#')) {
      return null;
    }
    return seg;
  }

  function currentActiveRoomKey() {
    return parseSidebarRoomKey(window.location.pathname || '');
  }

  function resolveRoomKeyToId(roomKey) {
    if (!roomKey) return Promise.resolve(null);
    if (roomKey.charAt(0) === '!') return Promise.resolve(roomKey);
    if (aliasToRoomId.has(roomKey)) return Promise.resolve(aliasToRoomId.get(roomKey));
    if (aliasResolveInflight.has(roomKey)) return aliasResolveInflight.get(roomKey);
    var p = mxFetchJson(
      '/_matrix/client/v3/directory/room/' + encodeURIComponent(roomKey)
    )
      .then(function (data) {
        aliasResolveInflight.delete(roomKey);
        var rid = data && typeof data.room_id === 'string' ? data.room_id : null;
        if (rid) rememberRoomAlias(rid, roomKey, '');
        return rid;
      })
      .catch(function () {
        aliasResolveInflight.delete(roomKey);
        return null;
      });
    aliasResolveInflight.set(roomKey, p);
    return p;
  }

  function stripFallbackQuotePlain(body) {
    var s = String(body || '');
    if (s.indexOf('> ') !== 0) return s;
    var lines = s.split('\n');
    var i = 0;
    while (i < lines.length && lines[i].indexOf('>') === 0) i += 1;
    while (i < lines.length && lines[i].trim() === '') i += 1;
    return lines.slice(i).join('\n');
  }

  function effectiveEventRecord(ev) {
    var c = (ev && ev.content) || {};
    var repl =
      ev &&
      ev.unsigned &&
      ev.unsigned['m.relations'] &&
      ev.unsigned['m.relations']['m.replace'];
    if (repl && repl.content && typeof repl.content === 'object') {
      var rc = repl.content;
      var inner = rc['m.new_content'] && typeof rc['m.new_content'] === 'object' ? rc['m.new_content'] : rc;
      return { content: inner, edited: true };
    }
    if (c['m.new_content'] && typeof c['m.new_content'] === 'object') {
      return { content: c['m.new_content'], edited: true };
    }
    return { content: c, edited: false };
  }

  function extractThreadTitle(ev) {
    var eff = effectiveEventRecord(ev).content;
    var body = stripFallbackQuotePlain(eff.body || '').trim();
    if (!body) return 'Thread';
    var firstLine = body.split('\n')[0].trim();
    firstLine = firstLine.replace(/^#{1,6}\s+/, '');
    var boldLead = firstLine.match(/^([^\w*`<]{0,10})\*\*([^*]{2,56})\*\*/);
    if (boldLead) {
      return ((boldLead[1] || '') + boldLead[2]).replace(/\s+/g, ' ').trim();
    }
    var plain = firstLine
      .replace(/\*\*([^*]+)\*\*/g, '$1')
      .replace(/__([^_]+)__/g, '$1')
      .replace(/`([^`]+)`/g, '$1')
      .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
      .replace(/\s+/g, ' ')
      .trim();
    if (plain.length > 42) {
      return plain.slice(0, 41).trimEnd() + '…';
    }
    return plain || 'Thread';
  }

  function seenStorageKey() {
    return 'pewter_thread_seen_v1:' + (detectStoredUserId() || 'anon');
  }

  function loadSeenMap() {
    try {
      var raw = window.localStorage.getItem(seenStorageKey());
      return raw ? JSON.parse(raw) || {} : {};
    } catch (_e) {
      return {};
    }
  }

  function markThreadSeen(rootId, ts) {
    if (!rootId) return;
    try {
      var map = loadSeenMap();
      var prev = Number(map[rootId] || 0);
      var nextTs = Math.max(prev, Number(ts || Date.now()));
      map[rootId] = nextTs;
      window.localStorage.setItem(seenStorageKey(), JSON.stringify(map));
    } catch (_e) {}
  }

  function isRoomThreadsCollapsed(roomId) {
    try {
      return window.localStorage.getItem('pewter_threads_collapsed:' + roomId) === '1';
    } catch (_e) {
      return false;
    }
  }

  function setRoomThreadsCollapsed(roomId, collapsed) {
    try {
      if (collapsed) {
        window.localStorage.setItem('pewter_threads_collapsed:' + roomId, '1');
      } else {
        window.localStorage.removeItem('pewter_threads_collapsed:' + roomId);
      }
    } catch (_e) {}
  }

  function fetchSingleEventCached(roomId, eventId) {
    var key = roomId + '|' + eventId;
    if (eventByIdCache.has(key)) return Promise.resolve(eventByIdCache.get(key));
    return mxFetchJson(
      '/_matrix/client/v3/rooms/' +
        encodeURIComponent(roomId) +
        '/event/' +
        encodeURIComponent(eventId)
    )
      .then(function (ev) {
        if (ev && ev.event_id) eventByIdCache.set(key, ev);
        return ev;
      })
      .catch(function () {
        return null;
      });
  }

  function fetchRoomThreads(roomId, force) {
    if (!roomId || !storedAccessToken()) return Promise.resolve(null);
    var cached = roomThreadsCache.get(roomId);
    if (!force && cached && Date.now() - cached.fetchedAt < THREAD_CACHE_TTL_MS) {
      return Promise.resolve(cached);
    }
    if (!force && roomThreadsInflight.has(roomId)) {
      return roomThreadsInflight.get(roomId);
    }

    var threadsP = mxFetchJson(
      '/_matrix/client/v1/rooms/' + encodeURIComponent(roomId) + '/threads?limit=50'
    ).catch(function () {
      return { chunk: [] };
    });

    var pinsP = mxFetchJson(
      '/_matrix/client/v3/rooms/' +
        encodeURIComponent(roomId) +
        '/state/m.room.pinned_events/'
    ).catch(function () {
      return { pinned: [] };
    });

    var p = Promise.all([threadsP, pinsP])
      .then(function (pair) {
        var chunk = Array.isArray(pair[0] && pair[0].chunk) ? pair[0].chunk : [];
        var pinnedIds = Array.isArray(pair[1] && pair[1].pinned)
          ? pair[1].pinned.filter(function (x) {
              return typeof x === 'string' && x.charAt(0) === '$';
            })
          : [];
        var pinnedSet = new Set(pinnedIds);
        var byId = new Map();

        for (var i = 0; i < chunk.length; i += 1) {
          var ev = chunk[i];
          if (!ev || !ev.event_id) continue;
          if (ev.unsigned && ev.unsigned.redacted_because) continue;
          eventByIdCache.set(roomId + '|' + ev.event_id, ev);
          byId.set(ev.event_id, ev);
        }

        var missingPins = pinnedIds.filter(function (eid) {
          return !byId.has(eid);
        });

        return Promise.all(
          missingPins.map(function (eid) {
            return fetchSingleEventCached(roomId, eid);
          })
        ).then(function (pinEvents) {
          for (var j = 0; j < pinEvents.length; j += 1) {
            var pev = pinEvents[j];
            if (!pev || !pev.event_id) continue;
            if (pev.type !== 'm.room.message') continue;
            if (pev.unsigned && pev.unsigned.redacted_because) continue;
            byId.set(pev.event_id, pev);
          }

          var seenMap = loadSeenMap();
          var seedInitialSeen = Object.keys(seenMap).length === 0;
          var items = [];
          var prevReplyMap = cached ? cached.replyToRoot : new Map();
          var replyToRoot = new Map(prevReplyMap);

          byId.forEach(function (rootEv, eid) {
            var rel =
              (rootEv.unsigned &&
                rootEv.unsigned['m.relations'] &&
                rootEv.unsigned['m.relations']['m.thread']) ||
              {};
            var count = Number(rel.count || 0);
            var latestEv = rel.latest_event || null;
            if (latestEv && latestEv.event_id) {
              replyToRoot.set(latestEv.event_id, eid);
            }
            var latestTs = Number(
              (latestEv && latestEv.origin_server_ts) || rootEv.origin_server_ts || 0
            );
            var latestSender = (latestEv && latestEv.sender) || rootEv.sender || '';
            if (seedInitialSeen && latestTs > 0) {
              seenMap[eid] = latestTs;
            }
            items.push({
              rootId: eid,
              roomId: roomId,
              title: extractThreadTitle(rootEv),
              count: count,
              pinned: pinnedSet.has(eid),
              pinOrder: pinnedIds.indexOf(eid),
              rootTs: Number(rootEv.origin_server_ts || 0),
              latestTs: latestTs,
              latestSender: latestSender,
              rootEvent: rootEv,
            });
          });

          if (seedInitialSeen && items.length > 0) {
            try {
              window.localStorage.setItem(seenStorageKey(), JSON.stringify(seenMap));
            } catch (_e) {}
          }

          items.sort(function (a, b) {
            if (a.count > 0 !== b.count > 0) return a.count > 0 ? -1 : 1;
            if (b.latestTs !== a.latestTs) return b.latestTs - a.latestTs;
            if (a.pinned && b.pinned && a.pinOrder !== b.pinOrder) {
              return a.pinOrder - b.pinOrder;
            }
            return a.rootTs - b.rootTs;
          });

          var record = {
            items: items,
            pinnedSet: pinnedSet,
            pinnedIds: pinnedIds,
            replyToRoot: replyToRoot,
            fetchedAt: Date.now(),
          };
          roomThreadsCache.set(roomId, record);
          roomThreadsInflight.delete(roomId);
          return record;
        });
      })
      .catch(function () {
        roomThreadsInflight.delete(roomId);
        return cached || null;
      });

    roomThreadsInflight.set(roomId, p);
    return p;
  }

  function invalidateRoomThreads(roomId, refreshNow) {
    if (!roomId) return;
    var existing = roomThreadsCache.get(roomId);
    if (existing) existing.fetchedAt = 0;
    roomThreadsInflight.delete(roomId);
    if (refreshNow) {
      fetchRoomThreads(roomId, true).then(function () {
        scheduleThreadsUiSync();
        if (threadUiState.open && threadUiState.roomId === roomId && threadUiState.rootId) {
          loadActiveThreadMessages(false);
        }
      });
    }
  }

  function ingestSyncForThreads(data) {
    if (!data || !data.rooms || !data.rooms.join) return;
    var join = data.rooms.join;
    var roomIds = Object.keys(join);
    var dirtyRooms = [];

    for (var i = 0; i < roomIds.length; i += 1) {
      var rid = roomIds[i];
      var rdata = join[rid] || {};
      var stateEvs =
        (rdata.state && Array.isArray(rdata.state.events) ? rdata.state.events : []).concat(
          rdata.timeline && Array.isArray(rdata.timeline.events) ? rdata.timeline.events : []
        );
      var roomDirty = false;

      for (var j = 0; j < stateEvs.length; j += 1) {
        var ev = stateEvs[j];
        if (!ev || !ev.type) continue;
        if (ev.type === 'm.room.canonical_alias' && ev.content && ev.content.alias) {
          rememberRoomAlias(rid, ev.content.alias, '');
        } else if (ev.type === 'm.room.name' && ev.content && ev.content.name) {
          rememberRoomAlias(rid, '', ev.content.name);
        } else if (
          ev.type === 'm.room.member' &&
          ev.state_key &&
          ev.content &&
          ev.content.membership === 'join'
        ) {
          rememberMember(rid, ev.state_key, ev.content.displayname || '', ev.content.avatar_url || null);
        } else if (ev.type === 'm.room.pinned_events') {
          roomDirty = true;
        } else if (ev.type === 'm.room.message' && ev.content) {
          var rel = ev.content['m.relates_to'];
          if (rel && rel.rel_type === 'm.thread' && rel.event_id) {
            roomDirty = true;
            var cached = roomThreadsCache.get(rid);
            if (cached && ev.event_id) {
              cached.replyToRoot.set(ev.event_id, rel.event_id);
            }
          } else if (rel && rel.rel_type === 'm.replace' && rel.event_id) {
            eventByIdCache.delete(rid + '|' + rel.event_id);
            if (
              (threadUiState.open && threadUiState.roomId === rid) ||
              (roomThreadsCache.get(rid) && roomThreadsCache.get(rid).replyToRoot.has(rel.event_id))
            ) {
              roomDirty = true;
            }
          }
        } else if (ev.type === 'm.reaction' && threadUiState.open && threadUiState.roomId === rid) {
          roomDirty = true;
        }
      }

      if (roomDirty) dirtyRooms.push(rid);
    }

    for (var k = 0; k < dirtyRooms.length; k += 1) {
      invalidateRoomThreads(dirtyRooms[k], true);
    }
    if (dirtyRooms.length === 0) {
      scheduleThreadsUiSync();
    }
  }

  function roomDisplayLabel(roomId) {
    var meta = roomIdToMeta.get(roomId);
    if (meta && meta.name) return '#' + meta.name.replace(/^#/, '');
    if (meta && meta.alias) return meta.alias.split(':')[0];
    return roomId;
  }

  function mxcToHttpUrl(mxcUrl) {
    if (!mxcUrl || typeof mxcUrl !== 'string' || mxcUrl.indexOf('mxc://') !== 0) {
      return null;
    }
    var rest = mxcUrl.slice(6);
    var slash = rest.indexOf('/');
    if (slash <= 0) return null;
    var server = rest.slice(0, slash);
    var mediaId = rest.slice(slash + 1);
    var base = storedBaseUrl().replace(/\/+$/, '');
    return (
      base +
      '/_matrix/client/v1/media/download/' +
      encodeURIComponent(server) +
      '/' +
      encodeURIComponent(mediaId)
    );
  }

  var ALLOWED_HTML_TAGS = new Set([
    'P', 'BR', 'STRONG', 'B', 'EM', 'I', 'CODE', 'PRE', 'BLOCKQUOTE',
    'UL', 'OL', 'LI', 'A', 'SPAN', 'DIV', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6',
    'HR', 'DEL', 'S', 'SUP', 'SUB', 'TABLE', 'THEAD', 'TBODY', 'TR', 'TH', 'TD', 'IMG',
  ]);

  function sanitizeMatrixHtml(rawHtml) {
    var cleaned = String(rawHtml || '').replace(/<mx-reply>[\s\S]*?<\/mx-reply>/gi, '');
    var doc = new DOMParser().parseFromString('<div>' + cleaned + '</div>', 'text/html');
    var root = doc.body.firstElementChild || doc.body;

    function cleanNode(node) {
      if (node.nodeType === 3) {
        return document.createTextNode(node.nodeValue || '');
      }
      if (node.nodeType !== 1) {
        return document.createDocumentFragment();
      }
      var tag = node.tagName.toUpperCase();
      if (tag === 'MX-REPLY' || tag === 'SCRIPT' || tag === 'STYLE' || tag === 'IFRAME' || tag === 'OBJECT') {
        return document.createDocumentFragment();
      }
      if (!ALLOWED_HTML_TAGS.has(tag)) {
        var frag = document.createDocumentFragment();
        for (var c = 0; c < node.childNodes.length; c += 1) {
          frag.appendChild(cleanNode(node.childNodes[c]));
        }
        return frag;
      }
      var out = document.createElement(tag.toLowerCase());
      if (node.hasAttribute('data-mx-maths')) {
        out.setAttribute('data-mx-maths', node.getAttribute('data-mx-maths') || '');
      }
      if (tag === 'A' && node.hasAttribute('href')) {
        var href = (node.getAttribute('href') || '').trim();
        if (/^(?:https?:|mailto:|\/)/i.test(href)) {
          out.setAttribute('href', href);
          out.setAttribute('target', '_blank');
          out.setAttribute('rel', 'noopener noreferrer');
        }
      }
      if (tag === 'IMG' && node.hasAttribute('src')) {
        var src = (node.getAttribute('src') || '').trim();
        if (src.indexOf('mxc://') === 0) {
          src = mxcToHttpUrl(src) || '';
        }
        if (/^(?:https?:|blob:|\/_matrix\/)/i.test(src)) {
          out.setAttribute('src', src);
          if (node.hasAttribute('alt')) {
            out.setAttribute('alt', node.getAttribute('alt') || '');
          }
        } else {
          return document.createDocumentFragment();
        }
      }
      for (var k = 0; k < node.childNodes.length; k += 1) {
        out.appendChild(cleanNode(node.childNodes[k]));
      }
      return out;
    }

    var container = document.createElement('div');
    for (var i = 0; i < root.childNodes.length; i += 1) {
      container.appendChild(cleanNode(root.childNodes[i]));
    }
    return container;
  }

  function formatInlineMarkdownAndMath(seg) {
    var tokens = scanMathTokens(seg);
    var parts = [];
    for (var i = 0; i < tokens.length; i += 1) {
      var tok = tokens[i];
      if (tok.kind === 'display') {
        parts.push(
          '<div data-mx-maths="' +
            escapeHtml(tok.value) +
            '"><code>$$' +
            escapeHtml(tok.value) +
            '$$</code></div>'
        );
      } else if (tok.kind === 'inline') {
        parts.push(
          '<span data-mx-maths="' +
            escapeHtml(tok.value) +
            '"><code>$' +
            escapeHtml(tok.value) +
            '$</code></span>'
        );
      } else {
        var heldLinks = [];
        var rawText = tok.value.replace(
          /\[([^\]\n]+)\]\((https?:\/\/[^\s()<>]+)\)/g,
          function (_all, label, href) {
            var idx = heldLinks.length;
            heldLinks.push(
              '<a href="' +
                escapeHtml(href) +
                '" target="_blank" rel="noopener noreferrer">' +
                escapeHtml(label) +
                '</a>'
            );
            return '\x00L' + idx + '\x00';
          }
        );
        rawText = rawText.replace(/https?:\/\/[^\s<>\x00]+/g, function (url) {
          var cleanUrl = url;
          var trail = '';
          while (/[.,;:!?]$/.test(cleanUrl)) {
            trail = cleanUrl.slice(-1) + trail;
            cleanUrl = cleanUrl.slice(0, -1);
          }
          while (cleanUrl.slice(-1) === ')') {
            var opens = (cleanUrl.match(/\(/g) || []).length;
            var closes = (cleanUrl.match(/\)/g) || []).length;
            if (closes <= opens) break;
            trail = ')' + trail;
            cleanUrl = cleanUrl.slice(0, -1);
          }
          var idx = heldLinks.length;
          heldLinks.push(
            '<a href="' +
              escapeHtml(cleanUrl) +
              '" target="_blank" rel="noopener noreferrer">' +
              escapeHtml(cleanUrl) +
              '</a>'
          );
          return '\x00L' + idx + '\x00' + trail;
        });
        var s = escapeHtml(rawText);
        s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
        s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
        s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
        s = s.replace(/\x00L(\d+)\x00/g, function (_m, idStr) {
          return heldLinks[Number(idStr)] || '';
        });
        s = s.replace(/\n/g, '<br />');
        parts.push(s);
      }
    }
    return parts.join('');
  }

  function renderInlineWithCode(line) {
    var codeSpanRe = /(`+)([^`\n]+?)\1/g;
    var out = [];
    var last = 0;
    var m;
    while ((m = codeSpanRe.exec(line)) !== null) {
      if (m.index > last) {
        out.push(formatInlineMarkdownAndMath(line.slice(last, m.index)));
      }
      out.push('<code>' + escapeHtml(m[2]) + '</code>');
      last = m.index + m[0].length;
    }
    if (last < line.length) {
      out.push(formatInlineMarkdownAndMath(line.slice(last)));
    }
    return out.join('');
  }

  function markdownBlocksToHtml(text) {
    var lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
    var out = [];
    var para = [];
    var i = 0;

    function flushPara() {
      if (para.length > 0) {
        out.push('<p>' + para.map(renderInlineWithCode).join('<br />') + '</p>');
        para = [];
      }
    }

    while (i < lines.length) {
      var line = lines[i];
      var trimmed = line.trim();
      if (!trimmed) {
        flushPara();
        i += 1;
        continue;
      }
      if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
        flushPara();
        out.push('<hr />');
        i += 1;
        continue;
      }
      var hm = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/);
      if (hm) {
        flushPara();
        var hn = hm[1].length;
        out.push('<h' + hn + '>' + renderInlineWithCode(hm[2]) + '</h' + hn + '>');
        i += 1;
        continue;
      }
      if (/^\s*>\s?/.test(line)) {
        flushPara();
        var qLines = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          qLines.push(lines[i].replace(/^\s*>\s?/, ''));
          i += 1;
        }
        out.push('<blockquote>' + markdownBlocksToHtml(qLines.join('\n')) + '</blockquote>');
        continue;
      }
      var ulm = line.match(/^\s*[-*+]\s+(.*)$/);
      var olm = !ulm ? line.match(/^\s*(\d{1,9})[.)]\s+(.*)$/) : null;
      if (ulm || olm) {
        flushPara();
        var isOl = !!olm;
        var itemRe = isOl ? /^\s*(\d{1,9})[.)]\s+(.*)$/ : /^\s*[-*+]\s+(.*)$/;
        var startAttr = isOl && Number(olm[1]) !== 1 ? ' start="' + Number(olm[1]) + '"' : '';
        var liHtml = [];
        while (i < lines.length) {
          var im = lines[i].match(itemRe);
          if (!im) break;
          liHtml.push('<li>' + renderInlineWithCode(isOl ? im[2] : im[1]) + '</li>');
          i += 1;
        }
        var listTag = isOl ? 'ol' : 'ul';
        out.push('<' + listTag + startAttr + '>' + liHtml.join('') + '</' + listTag + '>');
        continue;
      }
      para.push(line);
      i += 1;
    }
    flushPara();
    return out.join('');
  }

  function markdownToMatrixHtml(body) {
    var fenceRe = /```([A-Za-z0-9_+-]*)\n?([\s\S]*?)```/g;
    var out = [];
    var last = 0;
    var m;
    var src = String(body || '');
    while ((m = fenceRe.exec(src)) !== null) {
      if (m.index > last) {
        out.push(markdownBlocksToHtml(src.slice(last, m.index)));
      }
      out.push('<pre><code>' + escapeHtml(m[2].replace(/\n$/, '')) + '</code></pre>');
      last = m.index + m[0].length;
    }
    if (last < src.length) {
      out.push(markdownBlocksToHtml(src.slice(last)));
    }
    return out.join('');
  }

  function renderMathInContainer(container) {
    if (!container || !window.katex || typeof window.katex.renderToString !== 'function') return;
    var nodes = container.querySelectorAll('[data-mx-maths]');
    for (var i = 0; i < nodes.length; i += 1) {
      var el = nodes[i];
      var tex = el.getAttribute('data-mx-maths');
      if (!tex || el.dataset.pewterRenderedTex === tex) continue;
      el.dataset.pewterRenderedTex = tex;
      var isDisplay = el.tagName === 'DIV';
      try {
        var html = window.katex.renderToString(tex, {
          displayMode: isDisplay,
          throwOnError: false,
          trust: false,
          strict: 'ignore',
        });
        var sr = el.shadowRoot || el.attachShadow({ mode: 'open' });
        sr.innerHTML =
          '<link rel="stylesheet" href="/katex/katex.min.css" />' +
          '<style>:host{display:' +
          (isDisplay ? 'block;margin:0.45em 0;overflow-x:auto;' : 'inline;') +
          'color:inherit;}.katex{color:inherit;font-size:1.02em;}.katex-display{margin:0.25em 0;}</style>' +
          html;
      } catch (_e) {}
    }
  }

  function formatHumanBytes(n) {
    var num = Number(n);
    if (!isFinite(num) || num < 0) return '';
    if (num < 1024) return Math.round(num) + ' B';
    if (num < 1024 * 1024) return Math.round(num / 1024) + ' KB';
    return (num / (1024 * 1024)).toFixed(1) + ' MB';
  }

  function mxcToScaledThumbUrl(mxcUrl, maxW, maxH) {
    if (!mxcUrl || typeof mxcUrl !== 'string' || mxcUrl.indexOf('mxc://') !== 0) return null;
    var rest = mxcUrl.slice(6);
    var slash = rest.indexOf('/');
    if (slash <= 0) return null;
    var w = Number(maxW) || 960;
    var h = Number(maxH) || 720;
    return (
      storedBaseUrl().replace(/\/+$/, '') +
      '/_matrix/client/v1/media/thumbnail/' +
      encodeURIComponent(rest.slice(0, slash)) +
      '/' +
      encodeURIComponent(rest.slice(slash + 1)) +
      '?width=' +
      w +
      '&height=' +
      h +
      '&method=scale'
    );
  }

  function shortFileTypeLabel(filename, mimetype) {
    var extMatch = String(filename || '').match(/\.([A-Za-z0-9]{1,10})$/);
    if (extMatch) return extMatch[1].toUpperCase();
    if (typeof mimetype === 'string' && mimetype.indexOf('/') !== -1) {
      return mimetype.split('/')[1].split(';')[0].toUpperCase();
    }
    return 'FILE';
  }

  function isPreviewableTextFile(filename, mimetype, size) {
    if (typeof size === 'number' && size > 1024 * 1024) return false;
    if (
      /\.(?:md|markdown|txt|log|json|jsonl|csv|tsv|py|js|ts|tsx|jsx|nix|sh|yaml|yml|toml|html|css|diff|patch|tex|sql|rs|go|c|h|cpp)$/i.test(
        String(filename || '')
      )
    ) {
      return true;
    }
    var mt = String(mimetype || '').toLowerCase();
    return mt.indexOf('text/') === 0 || mt === 'application/json' || mt === 'application/x-ndjson';
  }

  function triggerAuthenticatedDownload(mediaUrl, filename) {
    if (!mediaUrl) return;
    var safeName = String(filename || 'download').replace(/[/\\]/g, '_') || 'download';
    var tok = storedAccessToken();
    var clickSave = function (hrefUrl) {
      var a = document.createElement('a');
      a.setAttribute('href', hrefUrl);
      a.setAttribute('download', safeName);
      a.setAttribute('rel', 'noopener noreferrer');
      a.style.display = 'none';
      document.body.appendChild(a);
      if (typeof a.click === 'function') a.click();
      setTimeout(function () {
        if (a.parentNode) a.parentNode.removeChild(a);
      }, 250);
    };
    if (tok && isSameHomeserverMediaUrl(mediaUrl)) {
      fetchAuthenticatedBlobUrl(mediaUrl, tok)
        .then(clickSave)
        .catch(function () {
          clickSave(mediaUrl);
        });
    } else {
      clickSave(mediaUrl);
    }
  }

  function closePewterLightbox() {
    threadUiState.lightboxOpen = false;
    if (threadUiState.lightboxEl) {
      threadUiState.lightboxEl.setAttribute('data-open', '0');
      var body = threadUiState.lightboxEl.querySelector('[data-pt-lb-body]');
      if (body) body.innerHTML = '';
    }
  }

  function ensurePewterLightboxDom() {
    ensureThreadStyles();
    if (threadUiState.lightboxEl && document.body.contains(threadUiState.lightboxEl)) {
      return threadUiState.lightboxEl;
    }
    var lb = document.createElement('div');
    lb.id = 'pewter-lightbox';
    lb.setAttribute('data-pewter-ui', '1');
    lb.setAttribute('data-open', '0');
    lb.setAttribute('role', 'dialog');
    lb.setAttribute('aria-modal', 'true');
    lb.innerHTML =
      '<div class="pt-lb-head">' +
      '<div class="pt-lb-title">' +
      '<span class="pt-lb-name" data-pt-lb-name></span>' +
      '<span class="pt-lb-sub" data-pt-lb-sub></span>' +
      '</div>' +
      '<div class="pt-lb-actions" data-pt-lb-actions></div>' +
      '</div>' +
      '<div class="pt-lb-body" data-pt-lb-body></div>';
    lb.querySelector('[data-pt-lb-body]').addEventListener('click', function (ev) {
      if (ev.target === ev.currentTarget) {
        closePewterLightbox();
      }
    });
    document.body.appendChild(lb);
    threadUiState.lightboxEl = lb;
    return lb;
  }

  function openPewterImageLightbox(opts) {
    var lb = ensurePewterLightboxDom();
    var nameEl = lb.querySelector('[data-pt-lb-name]');
    var subEl = lb.querySelector('[data-pt-lb-sub]');
    var actEl = lb.querySelector('[data-pt-lb-actions]');
    var bodyEl = lb.querySelector('[data-pt-lb-body]');
    nameEl.textContent = opts.filename || 'Image';
    var metaParts = [];
    if (opts.w && opts.h) metaParts.push(opts.w + '×' + opts.h);
    var sz = formatHumanBytes(opts.size);
    if (sz) metaParts.push(sz);
    subEl.textContent = metaParts.join(' · ');
    actEl.innerHTML = '';

    var dlBtn = document.createElement('button');
    dlBtn.type = 'button';
    dlBtn.className = 'pt-lb-btn';
    dlBtn.textContent = 'Download';
    dlBtn.addEventListener('click', function () {
      triggerAuthenticatedDownload(opts.fullUrl, opts.filename || 'image.png');
    });
    var closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'pt-lb-btn';
    closeBtn.setAttribute('aria-label', 'Close preview');
    closeBtn.innerHTML = ptIcon(ICON_CROSS, 'pt-ico-100');
    closeBtn.addEventListener('click', function () {
      closePewterLightbox();
    });
    actEl.appendChild(dlBtn);
    actEl.appendChild(closeBtn);

    bodyEl.innerHTML = '';
    var img = document.createElement('img');
    img.className = 'pt-lb-img';
    img.setAttribute('alt', opts.filename || 'image');
    var tok = storedAccessToken();
    if (tok && isSameHomeserverMediaUrl(opts.fullUrl)) {
      if (opts.previewSrc) img.setAttribute('src', opts.previewSrc);
      fetchAuthenticatedBlobUrl(opts.fullUrl, tok)
        .then(function (blobUrl) {
          img.setAttribute('src', blobUrl);
        })
        .catch(function () {
          img.setAttribute('src', opts.fullUrl);
        });
    } else {
      img.setAttribute('src', opts.fullUrl);
    }
    bodyEl.appendChild(img);
    threadUiState.lightboxOpen = true;
    lb.setAttribute('data-open', '1');
  }

  function openPewterTextFilePreview(opts) {
    var lb = ensurePewterLightboxDom();
    var nameEl = lb.querySelector('[data-pt-lb-name]');
    var subEl = lb.querySelector('[data-pt-lb-sub]');
    var actEl = lb.querySelector('[data-pt-lb-actions]');
    var bodyEl = lb.querySelector('[data-pt-lb-body]');
    var filename = opts.filename || 'document.txt';
    var isMarkdown = /\.(?:md|markdown)$/i.test(filename);
    var showRaw = !isMarkdown;

    nameEl.textContent = filename;
    subEl.textContent = formatHumanBytes(opts.size) || shortFileTypeLabel(filename, opts.mimetype);
    actEl.innerHTML = '';

    var docBox = document.createElement('div');
    docBox.className = 'pt-lb-doc pt-msg-body';
    docBox.textContent = 'Loading…';
    bodyEl.innerHTML = '';
    bodyEl.appendChild(docBox);

    var rawTextCache = null;
    function renderDoc() {
      if (rawTextCache === null) return;
      docBox.innerHTML = '';
      if (isMarkdown && !showRaw) {
        var dom = sanitizeMatrixHtml(markdownToMatrixHtml(rawTextCache));
        renderMathInContainer(dom);
        docBox.appendChild(dom);
      } else {
        var pre = document.createElement('pre');
        var code = document.createElement('code');
        code.textContent = rawTextCache;
        pre.appendChild(code);
        docBox.appendChild(pre);
      }
    }

    if (isMarkdown) {
      var toggleBtn = document.createElement('button');
      toggleBtn.type = 'button';
      toggleBtn.className = 'pt-lb-btn';
      toggleBtn.textContent = 'Raw';
      toggleBtn.addEventListener('click', function () {
        showRaw = !showRaw;
        toggleBtn.textContent = showRaw ? 'Rendered' : 'Raw';
        renderDoc();
      });
      actEl.appendChild(toggleBtn);
    }

    var dlBtn = document.createElement('button');
    dlBtn.type = 'button';
    dlBtn.className = 'pt-lb-btn';
    dlBtn.textContent = 'Download';
    dlBtn.addEventListener('click', function () {
      triggerAuthenticatedDownload(opts.fullUrl, filename);
    });
    var closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'pt-lb-btn';
    closeBtn.setAttribute('aria-label', 'Close preview');
    closeBtn.innerHTML = ptIcon(ICON_CROSS, 'pt-ico-100');
    closeBtn.addEventListener('click', function () {
      closePewterLightbox();
    });
    actEl.appendChild(dlBtn);
    actEl.appendChild(closeBtn);

    threadUiState.lightboxOpen = true;
    lb.setAttribute('data-open', '1');

    var tok = storedAccessToken();
    var fetchFn = origFetch || window.fetch;
    var reqInit = tok && isSameHomeserverMediaUrl(opts.fullUrl)
      ? { headers: { Authorization: 'Bearer ' + tok } }
      : {};
    fetchFn
      .call(window, opts.fullUrl, reqInit)
      .then(function (res) {
        if (!res || !res.ok) throw new Error('HTTP ' + (res && res.status));
        return res.text();
      })
      .then(function (txt) {
        rawTextCache = txt;
        renderDoc();
      })
      .catch(function (err) {
        docBox.textContent = 'Could not preview file: ' + ((err && err.message) || 'fetch failed');
      });
  }

  function buildFormattedTextDom(plainBody, formattedHtml) {
    if (typeof formattedHtml === 'string' && formattedHtml.trim().length > 0) {
      var htmlStr = formattedHtml;
      if (htmlStr.indexOf('$') !== -1 && htmlStr.indexOf('data-mx-maths') === -1) {
        var up = upgradeHtmlMath(htmlStr);
        if (up !== null) htmlStr = up;
      }
      var dom = sanitizeMatrixHtml(htmlStr);
      renderMathInContainer(dom);
      return dom;
    }
    var plain = stripFallbackQuotePlain(plainBody || '');
    var genHtml = markdownToMatrixHtml(plain);
    var plainDom = sanitizeMatrixHtml(genHtml);
    renderMathInContainer(plainDom);
    return plainDom;
  }

  function extractMediaCaptionAndName(eff) {
    var hasExplicitFilename = typeof eff.filename === 'string' && eff.filename.trim().length > 0;
    var rawBody = typeof eff.body === 'string' ? eff.body : '';
    var filename = hasExplicitFilename
      ? eff.filename.trim()
      : rawBody.trim() || 'attachment';
    var hasCaption =
      hasExplicitFilename &&
      rawBody.trim().length > 0 &&
      rawBody.trim() !== filename;
    var captionHtml =
      hasCaption && eff.format === 'org.matrix.custom.html' && typeof eff.formatted_body === 'string'
        ? eff.formatted_body
        : null;
    return {
      filename: filename,
      hasCaption: hasCaption,
      captionBody: hasCaption ? rawBody : '',
      captionHtml: captionHtml,
    };
  }

  function buildMessageBodyDom(ev) {
    var rec = effectiveEventRecord(ev);
    var eff = rec.content;
    var info = eff && eff.info && typeof eff.info === 'object' ? eff.info : {};

    if (
      (eff.msgtype === 'm.image' ||
        eff.msgtype === 'm.video' ||
        eff.msgtype === 'm.audio' ||
        eff.msgtype === 'm.file') &&
      eff.url
    ) {
      var stack = document.createElement('div');
      stack.className = 'pt-media-stack';
      var meta = extractMediaCaptionAndName(eff);

      // Matrix v1.10 / MSC2530 media captions: render prose caption cleanly above the attachment
      // card/thumbnail so neither the explanation nor the file/image is ever dropped.
      if (meta.hasCaption) {
        var capWrap = document.createElement('div');
        capWrap.className = 'pt-media-caption';
        capWrap.appendChild(buildFormattedTextDom(meta.captionBody, meta.captionHtml));
        stack.appendChild(capWrap);
      }

      var fullMediaUrl = eff.url.indexOf('mxc://') === 0 ? mxcToHttpUrl(eff.url) : eff.url;
      var tok = storedAccessToken();

      if (eff.msgtype === 'm.image' && fullMediaUrl) {
        var imgBtn = document.createElement('button');
        imgBtn.type = 'button';
        imgBtn.className = 'pt-img-btn';
        var sizeStr = formatHumanBytes(info.size);
        imgBtn.title =
          meta.filename +
          (info.w && info.h ? ' (' + info.w + '×' + info.h + ')' : '') +
          (sizeStr ? ' · ' + sizeStr : '') +
          ' — click to zoom';
        imgBtn.setAttribute('aria-label', 'Zoom image ' + meta.filename);

        var imgEl = document.createElement('img');
        imgEl.setAttribute('alt', meta.filename);
        var wNum = Number(info.w || 0);
        var hNum = Number(info.h || 0);
        if (wNum > 0 && hNum > 0) {
          var scale = Math.min(1, 544 / wNum, 352 / hNum);
          var dispW = Math.max(64, Math.round(wNum * scale));
          imgEl.style.aspectRatio = wNum + ' / ' + hNum;
          imgEl.style.width = dispW + 'px';
          imgEl.style.maxWidth = '100%';
          imgEl.style.height = 'auto';
        }

        var mime = String(info.mimetype || '').toLowerCase();
        var useThumb =
          eff.url.indexOf('mxc://') === 0 &&
          mime !== 'image/svg+xml' &&
          mime !== 'image/gif' &&
          (Number(info.size || 0) > 250000 || wNum > 1200 || hNum > 900);
        var thumbUrl = useThumb ? mxcToScaledThumbUrl(eff.url, 1100, 800) : null;

        if (tok && isSameHomeserverMediaUrl(fullMediaUrl)) {
          var primaryUrl = thumbUrl || fullMediaUrl;
          fetchAuthenticatedBlobUrl(primaryUrl, tok)
            .catch(function () {
              return primaryUrl !== fullMediaUrl
                ? fetchAuthenticatedBlobUrl(fullMediaUrl, tok)
                : Promise.reject(new Error('media failed'));
            })
            .then(function (blobUrl) {
              imgEl.setAttribute('src', blobUrl);
            })
            .catch(function () {
              imgEl.setAttribute('src', fullMediaUrl);
            });
        } else {
          imgEl.setAttribute('src', fullMediaUrl);
        }

        imgBtn.addEventListener('click', function () {
          openPewterImageLightbox({
            fullUrl: fullMediaUrl,
            previewSrc: imgEl.getAttribute('src') || '',
            filename: meta.filename,
            size: info.size,
            w: wNum,
            h: hNum,
            mimetype: info.mimetype,
          });
        });

        imgBtn.appendChild(imgEl);
        stack.appendChild(imgBtn);
        return stack;
      }

      if ((eff.msgtype === 'm.video' || eff.msgtype === 'm.audio') && fullMediaUrl) {
        var mediaTag = eff.msgtype === 'm.video' ? 'video' : 'audio';
        var mediaEl = document.createElement(mediaTag);
        mediaEl.setAttribute('controls', 'controls');
        mediaEl.setAttribute('preload', 'metadata');
        if (tok && isSameHomeserverMediaUrl(fullMediaUrl)) {
          fetchAuthenticatedBlobUrl(fullMediaUrl, tok)
            .then(function (blobUrl) {
              mediaEl.setAttribute('src', blobUrl);
            })
            .catch(function () {
              mediaEl.setAttribute('src', fullMediaUrl);
            });
        } else {
          mediaEl.setAttribute('src', fullMediaUrl);
        }
        stack.appendChild(mediaEl);
        return stack;
      }

      if (eff.msgtype === 'm.file' && fullMediaUrl) {
        var card = document.createElement('div');
        card.className = 'pt-file-card';
        card.setAttribute('data-pt-file-card', meta.filename);

        var ico = document.createElement('span');
        ico.className = 'pt-file-ico';
        ico.setAttribute('aria-hidden', 'true');
        ico.innerHTML = ptIcon(ICON_FILE_DOC, 'pt-ico-100');

        var fmeta = document.createElement('div');
        fmeta.className = 'pt-file-meta';
        var fname = document.createElement('span');
        fname.className = 'pt-file-name';
        fname.textContent = meta.filename;
        fname.title = meta.filename;
        var fsub = document.createElement('span');
        fsub.className = 'pt-file-sub';
        var subParts = [
          formatHumanBytes(info.size),
          shortFileTypeLabel(meta.filename, info.mimetype),
        ].filter(Boolean);
        fsub.textContent = subParts.join(' · ');
        fmeta.appendChild(fname);
        fmeta.appendChild(fsub);

        var actions = document.createElement('div');
        actions.className = 'pt-file-actions';
        if (isPreviewableTextFile(meta.filename, info.mimetype, info.size)) {
          var viewBtn = document.createElement('button');
          viewBtn.type = 'button';
          viewBtn.className = 'pt-file-btn';
          viewBtn.setAttribute('data-pt-file-view', '1');
          viewBtn.textContent = 'View';
          viewBtn.title = 'Preview ' + meta.filename;
          viewBtn.addEventListener('click', function () {
            openPewterTextFilePreview({
              fullUrl: fullMediaUrl,
              filename: meta.filename,
              size: info.size,
              mimetype: info.mimetype,
            });
          });
          actions.appendChild(viewBtn);
        }

        var dlFileBtn = document.createElement('button');
        dlFileBtn.type = 'button';
        dlFileBtn.className = 'pt-file-btn';
        dlFileBtn.setAttribute('data-pt-file-dl', '1');
        dlFileBtn.title = 'Download ' + meta.filename;
        dlFileBtn.setAttribute('aria-label', 'Download ' + meta.filename);
        dlFileBtn.innerHTML = ptIcon(ICON_DOWNLOAD, 'pt-ico-50') + '<span>Save</span>';
        dlFileBtn.addEventListener('click', function () {
          triggerAuthenticatedDownload(fullMediaUrl, meta.filename);
        });
        actions.appendChild(dlFileBtn);

        card.appendChild(ico);
        card.appendChild(fmeta);
        card.appendChild(actions);
        stack.appendChild(card);
        return stack;
      }
    }

    return buildFormattedTextDom(
      eff.body || '',
      eff.format === 'org.matrix.custom.html' && typeof eff.formatted_body === 'string'
        ? eff.formatted_body
        : null
    );
  }

  function fetchAllThreadRelations(roomId, rootId) {
    var collected = [];
    function page(fromToken) {
      var qs = '?dir=b&limit=100' + (fromToken ? '&from=' + encodeURIComponent(fromToken) : '');
      return mxFetchJson(
        '/_matrix/client/v1/rooms/' +
          encodeURIComponent(roomId) +
          '/relations/' +
          encodeURIComponent(rootId) +
          '/m.thread' +
          qs
      ).then(function (data) {
        var chunk = Array.isArray(data && data.chunk) ? data.chunk : [];
        for (var i = 0; i < chunk.length; i += 1) {
          collected.push(chunk[i]);
        }
        if (data && data.next_batch && chunk.length > 0 && collected.length < 500) {
          return page(data.next_batch);
        }
        return collected;
      });
    }
    return page(null);
  }

  /* Glyphs are the `folds` icon set Cinny itself ships (24px grid, filled paths), so the
   * thread UI uses the very same Thread / Pin / Send / Cross shapes as the rest of the client. */
  var ICON_THREAD_FRAME =
    '<path fill-rule="evenodd" clip-rule="evenodd" d="M16 20H8C5.23858 20 3 17.7614 3 15V7C3 4.23858 5.23858 2 8 2H16C18.7614 2 21 4.23858 21 7V22L16 20ZM19.5 19.7845L16.2889 18.5H8C6.067 18.5 4.5 16.933 4.5 15V7C4.5 5.067 6.067 3.5 8 3.5H16C17.933 3.5 19.5 5.067 19.5 7V19.7845Z" fill="currentColor"/>';
  var ICON_THREAD =
    ICON_THREAD_FRAME +
    '<rect x="8" y="8" width="8" height="2" fill="currentColor"/><rect x="8" y="12" width="8" height="2" fill="currentColor"/>';
  var ICON_THREAD_FILLED =
    '<path fill-rule="evenodd" clip-rule="evenodd" d="M16 2C18.7614 2 21 4.23858 21 7V22L16 20H8C5.23858 20 3 17.7614 3 15V7C3 4.23858 5.23858 2 8 2H16ZM8 12V14H16V12H8ZM8 10H16V8H8V10Z" fill="currentColor"/>';
  var ICON_THREAD_PLUS =
    ICON_THREAD_FRAME +
    '<rect x="11" y="7" width="2" height="8" fill="currentColor"/><rect x="8" y="10" width="8" height="2" fill="currentColor"/>';
  var ICON_PIN =
    '<path fill-rule="evenodd" clip-rule="evenodd" d="M12.9686 15.6758L14.2607 11.1536L17.7175 7.69678L16.3033 6.28257L12.8465 9.73939L8.32428 11.0315L12.9686 15.6758ZM20.8995 8.75744L19.8389 9.8181L18.7782 8.75744L15.5962 11.9394L14.182 16.8892L14.8891 17.5963L13.8284 18.6569L10.1161 14.9446L4.45928 20.6015L3.39862 19.5408L9.05547 13.884L5.34316 10.1717L6.40382 9.11099L7.11093 9.8181L12.0607 8.40389L15.2427 5.22191L14.182 4.16125L15.2427 3.10059L20.8995 8.75744Z" fill="currentColor"/>';
  var ICON_PIN_FILLED =
    '<path d="M9.05547 13.884L5.34316 10.1717L6.40382 9.11099L7.11093 9.8181L12.0607 8.40389L15.2427 5.22191L14.182 4.16125L15.2427 3.10059L20.8995 8.75744L19.8389 9.8181L18.7782 8.75744L15.5962 11.9394L14.182 16.8892L14.8891 17.5963L13.8284 18.6569L10.1161 14.9446L4.45928 20.6015L3.39862 19.5408L9.05547 13.884Z" fill="currentColor"/>';
  var ICON_SEND =
    '<path fill-rule="evenodd" clip-rule="evenodd" d="M23 12L3 2V22L23 12ZM19.6459 12L4.5 4.42705V19.5729L19.6459 12Z" fill="currentColor"/>' +
    '<rect x="3" y="11" width="8" height="2" fill="currentColor"/>';
  var ICON_CROSS =
    '<path d="M7.58056 6.51993L6.5199 7.58059L10.9393 12L6.5199 16.4194L7.58056 17.4801L12 13.0607L16.4194 17.4801L17.4801 16.4194L13.0606 12L17.4801 7.58059L16.4194 6.51993L12 10.9393L7.58056 6.51993Z" fill="currentColor"/>';
  var ICON_PLUS = '<path d="M13 5H11V11H5V13H11V19H13V13H19V11H13V5Z" fill="currentColor"/>';
  var ICON_ARROW_LEFT =
    '<path d="M5.8787 11.244L21.0027 11.244L21.0027 12.744L5.864 12.744L11.0027 17.8827L9.94203 18.9434L3.00003 12.0014L9.94203 5.05943L11.0027 6.12009L5.8787 11.244Z" fill="currentColor"/>';
  var ICON_CHEVRON_BOTTOM =
    '<path d="M12 17.1421L19.0711 10.0711L18.0104 9.01041L12 15.0208L5.98959 9.01041L4.92893 10.0711L12 17.1421Z" fill="currentColor"/>';
  var ICON_CHEVRON_RIGHT =
    '<path d="M16.1421 12L9.07107 4.92893L8.01041 5.98959L14.0208 12L8.01041 18.0104L9.07107 19.0711L16.1421 12Z" fill="currentColor"/>';
  var ICON_USER_FILLED =
    '<circle cx="12" cy="7" r="4" fill="currentColor"/>' +
    '<path d="M4 18C4 15.2386 6.23858 13 9 13H15C17.7614 13 20 15.2386 20 18V21H4V18Z" fill="currentColor"/>';
  var ICON_PLUS_CIRCLE =
    '<path fill-rule="evenodd" clip-rule="evenodd" d="M12 2C6.47715 2 2 6.47715 2 12C2 17.5228 6.47715 22 12 22C17.5228 22 22 17.5228 22 12C22 6.47715 17.5228 2 12 2ZM3.5 12C3.5 7.30558 7.30558 3.5 12 3.5C16.6944 3.5 20.5 7.30558 20.5 12C20.5 16.6944 16.6944 20.5 12 20.5C7.30558 20.5 3.5 16.6944 3.5 12ZM12.75 7.5H11.25V11.25H7.5V12.75H11.25V16.5H12.75V12.75H16.5V11.25H12.75V7.5Z" fill="currentColor"/>';
  var ICON_FILE_DOC =
    '<path fill-rule="evenodd" clip-rule="evenodd" d="M6 2C4.89543 2 4 2.89543 4 4V20C4 21.1046 4.89543 22 6 22H18C19.1046 22 20 21.1046 20 20V8.41421L13.5858 2H6ZM13 3.5V9H18.5V20C18.5 20.2761 18.2761 20.5 18 20.5H6C5.72386 20.5 5.5 20.2761 5.5 20V4C5.5 3.72386 5.72386 3.5 6 3.5H13ZM8 12.5H16V14H8V12.5ZM8 16H14V17.5H8V16Z" fill="currentColor"/>';
  var ICON_DOWNLOAD =
    '<path d="M12.75 3H11.25V13.6893L7.28033 9.71967L6.21967 10.7803L12 16.5607L17.7803 10.7803L16.7197 9.71967L12.75 13.6893V3ZM4.5 19.5H19.5V21H4.5V19.5Z" fill="currentColor"/>';

  // sizeClass: '' = 1.5rem (folds 400), 'pt-ico-200' = 1.25rem, 'pt-ico-100' = 1.125rem, 'pt-ico-50' = 1rem
  function ptIcon(paths, sizeClass) {
    return (
      '<svg class="pt-ico' +
      (sizeClass ? ' ' + sizeClass : '') +
      '" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">' +
      paths +
      '</svg>'
    );
  }

  var THREAD_ICON_SVG = ptIcon(ICON_THREAD, 'pt-ico-50');
  var PIN_ICON_SVG = ptIcon(ICON_PIN, '');
  var MAX_THREAD_UPLOAD_BYTES = 25 * 1024 * 1024;

  function autosizeThreadComposer(inputEl) {
    if (!inputEl || !inputEl.style) return;
    inputEl.style.height = '0px';
    var sc = Number(inputEl.scrollHeight || 0);
    var next = Math.max(48, Math.min(200, sc || 48));
    inputEl.style.height = next + 'px';
  }

  function clearThreadAttachments() {
    var list = threadUiState.attachments || [];
    for (var i = 0; i < list.length; i += 1) {
      if (list[i].previewUrl) {
        try {
          URL.revokeObjectURL(list[i].previewUrl);
        } catch (_e) {}
      }
    }
    threadUiState.attachments = [];
  }

  function cancelThreadEditMode(restoreEmpty) {
    threadUiState.editingEventId = null;
    threadUiState.editingOrigBody = '';
    var drawer = threadUiState.drawerEl;
    if (drawer) {
      var inputEl = drawer.querySelector('[data-pt-input]');
      if (restoreEmpty && inputEl) {
        inputEl.value = '';
        autosizeThreadComposer(inputEl);
      }
      renderThreadComposerAux(drawer);
    }
  }

  function closeThreadMentionMenu() {
    threadUiState.mentionItems = [];
    threadUiState.mentionIndex = 0;
    threadUiState.mentionRange = null;
    var drawer = threadUiState.drawerEl;
    var menu = drawer && drawer.querySelector ? drawer.querySelector('[data-pt-mention-menu]') : null;
    if (menu) {
      menu.style.display = 'none';
      menu.innerHTML = '';
    }
  }

  function resetThreadComposerTransientState() {
    clearThreadAttachments();
    threadUiState.editingEventId = null;
    threadUiState.editingOrigBody = '';
    closeThreadMentionMenu();
  }

  function queueThreadFiles(fileList, fromPaste) {
    if (!fileList || !fileList.length) return;
    var added = 0;
    for (var i = 0; i < fileList.length; i += 1) {
      var f = fileList[i];
      if (!f) continue;
      var fSize = Number(f.size || 0);
      var fName = f.name && String(f.name).trim() ? String(f.name).trim() : '';
      if (!fName || fName === 'blob' || (fromPaste && fName === 'image.png')) {
        var ext = (String(f.type || '').split('/')[1] || 'png').split(';')[0].replace(/[^a-z0-9]/gi, '') || 'bin';
        var stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
        fName = 'paste-' + stamp + (i > 0 ? '-' + (i + 1) : '') + '.' + ext;
      }
      if (fSize > MAX_THREAD_UPLOAD_BYTES) {
        threadUiState.error = fName + ' is ' + formatHumanBytes(fSize) + ' (server max is 25 MB).';
        continue;
      }
      var mime = String(f.type || 'application/octet-stream');
      var isImg = mime.indexOf('image/') === 0;
      var previewUrl = '';
      if (isImg && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
        try {
          previewUrl = URL.createObjectURL(f);
        } catch (_e) {}
      }
      threadUiState.attachments.push({
        id: 'att_' + Date.now() + '_' + Math.random().toString(36).slice(2, 7),
        file: f,
        name: fName,
        size: fSize,
        mime: mime,
        isImage: isImg,
        previewUrl: previewUrl,
      });
      added += 1;
    }
    if (added > 0) {
      threadUiState.editingEventId = null;
      threadUiState.error = '';
    }
    renderThreadDrawerContents();
    var inputEl = getActiveThreadInput();
    if (inputEl && typeof inputEl.focus === 'function') inputEl.focus();
  }

  function wrapTextareaSelection(inputEl, prefix, suffix) {
    if (!inputEl) return;
    var val = String(inputEl.value || '');
    var start = typeof inputEl.selectionStart === 'number' ? inputEl.selectionStart : val.length;
    var end = typeof inputEl.selectionEnd === 'number' ? inputEl.selectionEnd : val.length;
    var sel = val.slice(start, end);
    var hasWrap =
      start >= prefix.length &&
      val.slice(start - prefix.length, start) === prefix &&
      val.slice(end, end + suffix.length) === suffix;
    if (hasWrap) {
      inputEl.value =
        val.slice(0, start - prefix.length) + sel + val.slice(end + suffix.length);
      try {
        inputEl.setSelectionRange(start - prefix.length, end - prefix.length);
      } catch (_e) {}
    } else {
      inputEl.value = val.slice(0, start) + prefix + sel + suffix + val.slice(end);
      var newStart = start + prefix.length;
      var newEnd = newStart + sel.length;
      try {
        inputEl.setSelectionRange(newStart, newEnd);
      } catch (_e2) {}
    }
    autosizeThreadComposer(inputEl);
  }

  function updateThreadMentionSuggestions(inputEl) {
    var drawer = threadUiState.drawerEl;
    var menu = drawer && drawer.querySelector ? drawer.querySelector('[data-pt-mention-menu]') : null;
    if (!inputEl || !menu || !threadUiState.roomId || threadUiState.mode === 'list') {
      closeThreadMentionMenu();
      return;
    }
    var val = String(inputEl.value || '');
    var caret = typeof inputEl.selectionStart === 'number' ? inputEl.selectionStart : val.length;
    var before = val.slice(0, caret);
    var m = before.match(/(?:^|[\s(])@([A-Za-z0-9._=-]{0,24})$/);
    if (!m) {
      closeThreadMentionMenu();
      return;
    }
    var query = m[1].toLowerCase();
    var atStart = caret - m[1].length - 1;
    var members = roomMembersCache.get(threadUiState.roomId) || new Map();
    var me = detectStoredUserId();
    var localCounts = new Map();
    members.forEach(function (_disp, uid) {
      var lp = uid.split(':')[0].slice(1).toLowerCase();
      localCounts.set(lp, (localCounts.get(lp) || 0) + 1);
    });

    var candidates = [];
    members.forEach(function (disp, uid) {
      if (uid === me) return;
      var local = uid.split(':')[0].slice(1);
      var dStr = String(disp || local);
      if (
        !query ||
        local.toLowerCase().indexOf(query) === 0 ||
        dStr.toLowerCase().indexOf(query) !== -1
      ) {
        var insertTok = (localCounts.get(local.toLowerCase()) || 0) > 1 ? uid : '@' + local;
        candidates.push({
          uid: uid,
          display: dStr,
          local: '@' + local,
          insert: insertTok,
          exactPrefix: local.toLowerCase().indexOf(query) === 0 ? 0 : 1,
        });
      }
    });
    candidates.sort(function (a, b) {
      if (a.exactPrefix !== b.exactPrefix) return a.exactPrefix - b.exactPrefix;
      return a.display.localeCompare(b.display);
    });
    if (candidates.length > 8) candidates = candidates.slice(0, 8);
    if (candidates.length === 0) {
      closeThreadMentionMenu();
      return;
    }

    threadUiState.mentionItems = candidates;
    threadUiState.mentionRange = { start: atStart, end: caret };
    if (threadUiState.mentionIndex >= candidates.length) {
      threadUiState.mentionIndex = 0;
    }
    renderThreadMentionMenu(menu);
  }

  function renderThreadMentionMenu(menu) {
    var items = threadUiState.mentionItems || [];
    if (!menu || items.length === 0) {
      if (menu) menu.style.display = 'none';
      return;
    }
    menu.innerHTML = '';
    menu.style.display = 'block';
    for (var i = 0; i < items.length; i += 1) {
      (function (item, idx) {
        var row = document.createElement('button');
        row.type = 'button';
        row.className = 'pt-mention-item';
        if (idx === threadUiState.mentionIndex) row.setAttribute('data-active', '1');
        row.appendChild(buildUserAvatarDom(threadUiState.roomId, item.uid));
        var dSpan = document.createElement('span');
        dSpan.className = 'pt-mention-disp';
        dSpan.textContent = item.display;
        var uSpan = document.createElement('span');
        uSpan.className = 'pt-mention-uid';
        uSpan.textContent = item.uid;
        row.appendChild(dSpan);
        row.appendChild(uSpan);
        row.addEventListener('mousedown', function (ev) {
          ev.preventDefault();
          applyThreadMentionSelection(idx);
        });
        menu.appendChild(row);
      })(items[i], i);
    }
  }

  function applyThreadMentionSelection(idx) {
    var items = threadUiState.mentionItems || [];
    var range = threadUiState.mentionRange;
    var inputEl = getActiveThreadInput();
    if (!inputEl || !range || idx < 0 || idx >= items.length) return false;
    var chosen = items[idx];
    var val = String(inputEl.value || '');
    var after = val.slice(range.end);
    var pad = after.charAt(0) === ' ' ? '' : ' ';
    var inserted = chosen.insert + pad;
    inputEl.value = val.slice(0, range.start) + inserted + after;
    var nextCaret = range.start + inserted.length;
    closeThreadMentionMenu();
    try {
      inputEl.focus();
      inputEl.setSelectionRange(nextCaret, nextCaret);
    } catch (_e) {}
    autosizeThreadComposer(inputEl);
    return true;
  }

  function startEditingLastOwnThreadMessage(inputEl) {
    if (threadUiState.mode !== 'thread' || !inputEl) return false;
    var me = detectStoredUserId();
    if (!me) return false;
    var pool = threadUiState.replies.slice();
    if (threadUiState.rootEvent) pool.unshift(threadUiState.rootEvent);
    for (var i = pool.length - 1; i >= 0; i -= 1) {
      var ev = pool[i];
      if (!ev || ev.sender !== me || !ev.event_id) continue;
      var eff = effectiveEventRecord(ev).content;
      if (eff.msgtype === 'm.text' && typeof eff.body === 'string') {
        var cleanBody = stripFallbackQuotePlain(eff.body);
        threadUiState.editingEventId = ev.event_id;
        threadUiState.editingOrigBody = cleanBody;
        clearThreadAttachments();
        inputEl.value = cleanBody;
        autosizeThreadComposer(inputEl);
        try {
          inputEl.focus();
          inputEl.setSelectionRange(cleanBody.length, cleanBody.length);
        } catch (_e) {}
        renderThreadDrawerContents();
        return true;
      }
    }
    return false;
  }

  function renderThreadComposerAux(drawer) {
    if (!drawer) return;
    var editBar = drawer.querySelector('[data-pt-edit-bar]');
    if (editBar) {
      editBar.style.display = threadUiState.editingEventId ? 'flex' : 'none';
    }
    var strip = drawer.querySelector('[data-pt-attach-strip]');
    if (strip) {
      var atts = threadUiState.attachments || [];
      if (atts.length === 0) {
        strip.style.display = 'none';
        strip.innerHTML = '';
      } else {
        strip.style.display = 'flex';
        strip.innerHTML = '';
        for (var i = 0; i < atts.length; i += 1) {
          (function (att) {
            var chip = document.createElement('div');
            chip.className = 'pt-attach-chip';
            chip.setAttribute('data-pt-attach-chip', att.name);
            if (att.isImage && att.previewUrl) {
              var th = document.createElement('img');
              th.className = 'pt-attach-thumb';
              th.setAttribute('src', att.previewUrl);
              th.setAttribute('alt', att.name);
              chip.appendChild(th);
            } else {
              var fi = document.createElement('span');
              fi.className = 'pt-file-ico';
              fi.innerHTML = ptIcon(ICON_FILE_DOC, 'pt-ico-100');
              chip.appendChild(fi);
            }
            var meta = document.createElement('div');
            meta.className = 'pt-attach-meta';
            var nm = document.createElement('span');
            nm.className = 'pt-attach-name';
            nm.textContent = att.name;
            nm.title = att.name;
            var sz = document.createElement('span');
            sz.className = 'pt-attach-size';
            sz.textContent = formatHumanBytes(att.size);
            meta.appendChild(nm);
            meta.appendChild(sz);
            chip.appendChild(meta);

            var rm = document.createElement('button');
            rm.type = 'button';
            rm.className = 'pt-chip-rm';
            rm.title = 'Remove ' + att.name;
            rm.setAttribute('aria-label', 'Remove ' + att.name);
            rm.innerHTML = ptIcon(ICON_CROSS, 'pt-ico-50');
            rm.disabled = !!threadUiState.sending;
            rm.addEventListener('click', function () {
              if (att.previewUrl) {
                try {
                  URL.revokeObjectURL(att.previewUrl);
                } catch (_e) {}
              }
              threadUiState.attachments = (threadUiState.attachments || []).filter(function (x) {
                return x.id !== att.id;
              });
              renderThreadComposerAux(drawer);
            });
            chip.appendChild(rm);
            strip.appendChild(chip);
          })(atts[i]);
        }
      }
    }
  }

  function ensureThreadDrawerDom() {
    ensureThreadStyles();
    if (threadUiState.drawerEl && document.body.contains(threadUiState.drawerEl)) {
      return threadUiState.drawerEl;
    }
    var backdrop = document.createElement('div');
    backdrop.id = 'pewter-thread-backdrop';
    backdrop.setAttribute('data-pewter-ui', '1');
    backdrop.addEventListener('click', function () {
      closeThreadDrawer();
    });

    var drawer = document.createElement('aside');
    drawer.id = 'pewter-thread-drawer';
    drawer.setAttribute('data-pewter-ui', '1');
    drawer.setAttribute('data-pt-mode', 'thread');
    drawer.setAttribute('aria-label', 'Threads');
    drawer.innerHTML =
      '<header class="pt-drawer-head">' +
      '<button type="button" class="pt-icon-btn" data-pt-back title="Back to room" aria-label="Back to room">' +
      ptIcon(ICON_ARROW_LEFT, '') +
      '</button>' +
      '<span class="pt-avatar pt-head-avatar" aria-hidden="true">' +
      ptIcon(ICON_THREAD, 'pt-ico-100') +
      '</span >'.replace(' >', '>') +
      '<div class="pt-drawer-titles">' +
      '<div class="pt-drawer-title" data-pt-title>Thread</div>' +
      '<div class="pt-drawer-sub" data-pt-sub></div>' +
      '</div>' +
      '<div class="pt-drawer-actions">' +
      '<button type="button" class="pt-icon-btn" data-pt-list-btn title="All threads in room" aria-label="All threads in room">' +
      ptIcon(ICON_THREAD, '') +
      '</button>' +
      '<button type="button" class="pt-icon-btn" data-pt-new title="New thread" aria-label="New thread">' +
      ptIcon(ICON_THREAD_PLUS, '') +
      '</button>' +
      '<button type="button" class="pt-icon-btn" data-pt-pin data-pinned="0" aria-pressed="false" title="Pin thread" aria-label="Pin thread">' +
      PIN_ICON_SVG +
      '</button>' +
      '<button type="button" class="pt-icon-btn" data-pt-close title="Back to room (Esc)" aria-label="Back to room">' +
      ptIcon(ICON_CROSS, '') +
      '</button>' +
      '</div>' +
      '</header>' +
      '<div class="pt-drawer-list" data-pt-list></div>' +
      '<div class="pt-drawer-foot">' +
      '<div class="pt-mention-menu" data-pt-mention-menu style="display:none;"></div>' +
      '<div class="pt-drawer-err" data-pt-err role="alert" style="display:none;"></div>' +
      '<div class="pt-edit-bar" data-pt-edit-bar style="display:none;">' +
      '<span class="pt-edit-label">Editing message</span>' +
      '<button type="button" class="pt-file-btn" data-pt-edit-cancel>Cancel (Esc)</button>' +
      '</div>' +
      '<div class="pt-attach-strip" data-pt-attach-strip style="display:none;"></div>' +
      '<div class="pt-composer-row">' +
      '<div class="pt-composer-before">' +
      '<input type="file" multiple data-pt-file-input style="display:none;" />' +
      '<button type="button" class="pt-comp-btn" data-pt-attach title="Upload file or image" aria-label="Upload file or image">' +
      ptIcon(ICON_PLUS_CIRCLE, '') +
      '</button>' +
      '</div>' +
      '<textarea class="pt-composer-input" data-pt-input rows="1" placeholder="Reply in thread…" aria-label="Reply in thread"></textarea>' +
      '<div class="pt-composer-after">' +
      '<button type="button" class="pt-comp-btn" data-pt-mic title="Voice to text (click to dictate)" aria-label="Voice to text"></button>' +
      '<button type="button" class="pt-send-btn" data-pt-send title="Send" aria-label="Send">' +
      ptIcon(ICON_SEND, '') +
      '</button>' +
      '</div>' +
      '</div>' +
      '<div class="pt-composer-hint" data-pt-hint></div>' +
      '</div>';

    drawer.querySelector('[data-pt-close]').addEventListener('click', function () {
      closeThreadDrawer();
    });
    drawer.querySelector('[data-pt-back]').addEventListener('click', function () {
      if (threadUiState.fromList && threadUiState.mode !== 'list') {
        openThreadListDrawer(threadUiState.roomId);
      } else {
        closeThreadDrawer();
      }
    });
    drawer.querySelector('[data-pt-list-btn]').addEventListener('click', function () {
      openThreadListDrawer(threadUiState.roomId);
    });
    drawer.querySelector('[data-pt-new]').addEventListener('click', function () {
      openNewThreadCreator(threadUiState.roomId, null);
    });
    drawer.querySelector('[data-pt-pin]').addEventListener('click', function () {
      toggleActiveThreadPin();
    });

    var attachBtn = drawer.querySelector('[data-pt-attach]');
    var fileInput = drawer.querySelector('[data-pt-file-input]');
    var micBtn = drawer.querySelector('[data-pt-mic]');
    var editCancelBtn = drawer.querySelector('[data-pt-edit-cancel]');
    var inputEl = drawer.querySelector('[data-pt-input]');
    var sendBtn = drawer.querySelector('[data-pt-send]');

    applyVoiceButtonState(micBtn, 'pt-ico');

    attachBtn.addEventListener('click', function () {
      if (fileInput && !threadUiState.sending) fileInput.click();
    });
    fileInput.addEventListener('change', function () {
      if (fileInput.files && fileInput.files.length > 0) {
        queueThreadFiles(fileInput.files);
      }
      fileInput.value = '';
    });
    micBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      startOrStopVoiceDictation(inputEl);
    });
    editCancelBtn.addEventListener('click', function () {
      cancelThreadEditMode(true);
    });
    sendBtn.addEventListener('click', function () {
      submitThreadComposer();
    });

    inputEl.addEventListener('input', function () {
      autosizeThreadComposer(inputEl);
      updateThreadMentionSuggestions(inputEl);
    });
    inputEl.addEventListener('click', function () {
      updateThreadMentionSuggestions(inputEl);
    });
    inputEl.addEventListener('blur', function () {
      setTimeout(function () {
        closeThreadMentionMenu();
      }, 150);
    });
    inputEl.addEventListener('paste', function (ev) {
      var cd = ev && ev.clipboardData;
      if (!cd) return;
      var files = [];
      if (cd.items && cd.items.length) {
        for (var i = 0; i < cd.items.length; i += 1) {
          if (cd.items[i].kind === 'file') {
            var f = cd.items[i].getAsFile && cd.items[i].getAsFile();
            if (f) files.push(f);
          }
        }
      } else if (cd.files && cd.files.length) {
        for (var j = 0; j < cd.files.length; j += 1) {
          files.push(cd.files[j]);
        }
      }
      if (files.length > 0) {
        ev.preventDefault();
        queueThreadFiles(files, true);
      }
    });

    drawer.addEventListener('dragover', function (ev) {
      if (threadUiState.mode === 'list') return;
      var dt = ev && ev.dataTransfer;
      if (dt && dt.types && Array.prototype.indexOf.call(dt.types, 'Files') !== -1) {
        ev.preventDefault();
        drawer.setAttribute('data-drop-active', '1');
      }
    });
    drawer.addEventListener('dragleave', function (ev) {
      if (!ev.relatedTarget || !drawer.contains(ev.relatedTarget)) {
        drawer.removeAttribute('data-drop-active');
      }
    });
    drawer.addEventListener('drop', function (ev) {
      drawer.removeAttribute('data-drop-active');
      if (threadUiState.mode === 'list') return;
      var dt = ev && ev.dataTransfer;
      if (dt && dt.files && dt.files.length > 0) {
        ev.preventDefault();
        queueThreadFiles(dt.files);
      }
    });

    inputEl.addEventListener('keydown', function (ev) {
      if (threadUiState.mentionItems && threadUiState.mentionItems.length > 0) {
        if (ev.key === 'ArrowDown') {
          ev.preventDefault();
          threadUiState.mentionIndex =
            (threadUiState.mentionIndex + 1) % threadUiState.mentionItems.length;
          renderThreadMentionMenu(drawer.querySelector('[data-pt-mention-menu]'));
          return;
        }
        if (ev.key === 'ArrowUp') {
          ev.preventDefault();
          threadUiState.mentionIndex =
            (threadUiState.mentionIndex - 1 + threadUiState.mentionItems.length) %
            threadUiState.mentionItems.length;
          renderThreadMentionMenu(drawer.querySelector('[data-pt-mention-menu]'));
          return;
        }
        if (ev.key === 'Tab' || (ev.key === 'Enter' && !ev.isComposing)) {
          ev.preventDefault();
          applyThreadMentionSelection(threadUiState.mentionIndex);
          return;
        }
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          closeThreadMentionMenu();
          return;
        }
      }

      if ((ev.metaKey || ev.ctrlKey) && !ev.altKey) {
        var kLow = String(ev.key || '').toLowerCase();
        if (kLow === 'b' && !ev.shiftKey) {
          ev.preventDefault();
          wrapTextareaSelection(inputEl, '**', '**');
          return;
        }
        if (kLow === 'i' && !ev.shiftKey) {
          ev.preventDefault();
          wrapTextareaSelection(inputEl, '*', '*');
          return;
        }
        if (kLow === 'e' && !ev.shiftKey) {
          ev.preventDefault();
          wrapTextareaSelection(inputEl, '`', '`');
          return;
        }
        if (kLow === 'x' && ev.shiftKey) {
          ev.preventDefault();
          wrapTextareaSelection(inputEl, '~~', '~~');
          return;
        }
      }

      if (
        ev.key === 'ArrowUp' &&
        !ev.shiftKey &&
        !ev.metaKey &&
        !ev.ctrlKey &&
        !inputEl.value &&
        (!threadUiState.attachments || threadUiState.attachments.length === 0) &&
        !threadUiState.editingEventId
      ) {
        if (startEditingLastOwnThreadMessage(inputEl)) {
          ev.preventDefault();
          return;
        }
      }

      if (ev.key === 'Escape') {
        ev.preventDefault();
        ev.stopPropagation();
        if (threadUiState.editingEventId) {
          cancelThreadEditMode(true);
        } else {
          closeThreadDrawer();
        }
        return;
      }
      if (ev.key !== 'Enter' || ev.isComposing) return;
      // Mirrors Cinny's "Enter for newline" setting: off = Enter sends, on = Ctrl/⌘+Enter sends.
      var enterForNewline = !!cinnySettings().enterForNewline;
      var wantsSend = enterForNewline ? ev.ctrlKey || ev.metaKey : !ev.shiftKey;
      if (wantsSend) {
        ev.preventDefault();
        submitThreadComposer();
      }
    });

    document.body.appendChild(backdrop);
    document.body.appendChild(drawer);
    threadUiState.drawerEl = drawer;
    threadUiState.backdropEl = backdrop;
    return drawer;
  }

  function closeThreadDrawer() {
    threadUiState.open = false;
    threadUiState.fromList = false;
    threadUiState.rootId = null;
    threadUiState.error = '';
    resetThreadComposerTransientState();
    document.body.classList.remove('pewter-thread-drawer-open');
    scheduleThreadsUiSync();
  }

  function syncThreadPaneGeometry() {
    var drawer = threadUiState.drawerEl;
    if (!drawer || !threadUiState.open) return;
    var roomCol = findMainRoomColumn();
    if (roomCol && typeof window.ResizeObserver === 'function' && threadUiState.observedCol !== roomCol) {
      if (threadUiState.colResizeObs) {
        try {
          threadUiState.colResizeObs.disconnect();
        } catch (_e) {}
      } else {
        threadUiState.colResizeObs = new window.ResizeObserver(function () {
          syncThreadPaneGeometry();
        });
      }
      threadUiState.observedCol = roomCol;
      try {
        threadUiState.colResizeObs.observe(roomCol);
      } catch (_e2) {}
    }
    var topPx = 0;
    var leftPx = 0;
    var widthCss = '100vw';
    var heightCss = '100vh';
    if (roomCol && typeof roomCol.getBoundingClientRect === 'function') {
      var rect = roomCol.getBoundingClientRect();
      if (rect && rect.width >= 160 && rect.height >= 160) {
        topPx = Math.max(0, Math.round(rect.top));
        leftPx = Math.max(0, Math.round(rect.left));
        widthCss = Math.round(rect.width) + 'px';
        heightCss = Math.round(rect.height) + 'px';
      }
    }
    var sig = topPx + '|' + leftPx + '|' + widthCss + '|' + heightCss;
    if (threadUiState.lastColRectSig === sig) return;
    threadUiState.lastColRectSig = sig;
    drawer.style.setProperty('--pt-col-top', topPx + 'px');
    drawer.style.setProperty('--pt-col-left', leftPx + 'px');
    drawer.style.setProperty('--pt-col-width', widthCss);
    drawer.style.setProperty('--pt-col-height', heightCss);
  }

  function renderSubtitleBreadcrumb(subEl, roomLabel, tailText) {
    subEl.innerHTML = '';
    var roomBtn = document.createElement('button');
    roomBtn.type = 'button';
    roomBtn.className = 'pt-sub-room';
    roomBtn.textContent = roomLabel;
    roomBtn.title = 'Back to ' + roomLabel;
    roomBtn.addEventListener('click', function () {
      closeThreadDrawer();
    });
    subEl.appendChild(roomBtn);
    if (tailText) {
      var tail = document.createElement('span');
      tail.textContent = '· ' + tailText;
      subEl.appendChild(tail);
    }
  }

  function replyCountLabel(n) {
    return n === 1 ? '1 reply' : n + ' replies';
  }

  function threadListSignature(roomId, items) {
    var seenMap = loadSeenMap();
    return (
      roomId +
      '|' +
      items
        .map(function (it) {
          return (
            it.rootId + ':' + it.count + ':' + it.latestTs + ':' +
            (Number(seenMap[it.rootId] || 0) >= it.latestTs ? 's' : 'u') + ':' + it.title
          );
        })
        .join(',')
    );
  }

  // Header-button view: every thread in the room, newest activity first (same order as the sidebar).
  function openThreadListDrawer(roomId) {
    if (!roomId) return;
    resetThreadComposerTransientState();
    threadUiState.open = true;
    threadUiState.mode = 'list';
    threadUiState.fromList = false;
    threadUiState.roomId = roomId;
    threadUiState.rootId = null;
    threadUiState.rootEvent = null;
    threadUiState.replies = [];
    threadUiState.error = '';
    renderThreadDrawerContents();
    Promise.all([ensureRoomMembers(roomId), fetchRoomThreads(roomId, false)]).then(function () {
      if (threadUiState.open && threadUiState.mode === 'list' && threadUiState.roomId === roomId) {
        renderThreadDrawerContents();
      }
    });
    scheduleThreadsUiSync();
  }

  function renderThreadListInto(listEl, roomId, settings) {
    var rec = roomThreadsCache.get(roomId);
    var items = (rec && rec.items) || [];
    var seenMap = loadSeenMap();
    var me = detectStoredUserId();
    var prevTop = listEl.getAttribute('data-pt-key') === 'list|' + roomId ? listEl.scrollTop : 0;
    listEl.setAttribute('data-pt-key', 'list|' + roomId);
    listEl.innerHTML = '';

    if (!rec) {
      var loading = document.createElement('div');
      loading.className = 'pt-note';
      loading.textContent = 'Loading threads…';
      listEl.appendChild(loading);
      return;
    }
    if (items.length === 0) {
      var empty = document.createElement('div');
      empty.className = 'pt-empty';
      empty.innerHTML =
        '<span class="pt-empty-title">No threads yet</span>' +
        '<span>Threads keep a topic and its replies together in their own channel view.</span>';
      var startBtn = document.createElement('button');
      startBtn.type = 'button';
      startBtn.className = 'pt-text-btn';
      startBtn.textContent = 'New thread';
      startBtn.addEventListener('click', function () {
        openNewThreadCreator(roomId, null, true);
      });
      empty.appendChild(startBtn);
      listEl.appendChild(empty);
      return;
    }

    for (var i = 0; i < items.length; i += 1) {
      (function (item) {
        var rootSender = (item.rootEvent && item.rootEvent.sender) || '';
        var isUnread =
          item.count > 0 &&
          item.latestTs > Number(seenMap[item.rootId] || 0) &&
          item.latestSender !== me;

        var row = document.createElement('button');
        row.type = 'button';
        row.className = 'pt-trow';
        row.setAttribute('data-pt-thread', item.rootId);
        if (isUnread) row.setAttribute('data-unread', '1');
        row.appendChild(buildUserAvatarDom(roomId, rootSender));

        var main = document.createElement('span');
        main.className = 'pt-trow-main';
        var title = document.createElement('span');
        title.className = 'pt-trow-title';
        title.textContent = item.title;
        var meta = document.createElement('span');
        meta.className = 'pt-trow-meta';
        meta.textContent =
          senderLabel(roomId, rootSender) +
          ' · ' +
          (item.count > 0 ? replyCountLabel(item.count) : 'No replies yet') +
          ' · ' +
          formatLocalTime(item.latestTs || item.rootTs, settings);
        main.appendChild(title);
        main.appendChild(meta);
        row.appendChild(main);

        if (isUnread) {
          var dot = document.createElement('span');
          dot.className = 'pewter-thread-dot';
          dot.setAttribute('aria-label', 'Unread replies');
          row.appendChild(dot);
        }
        row.addEventListener('click', function () {
          openThreadDrawer(roomId, item.rootId, null, true);
        });
        listEl.appendChild(row);
      })(items[i]);
    }
    listEl.scrollTop = prevTop;
  }

  function renderThreadDrawerContents() {
    var drawer = ensureThreadDrawerDom();
    var titleEl = drawer.querySelector('[data-pt-title]');
    var subEl = drawer.querySelector('[data-pt-sub]');
    var pinBtn = drawer.querySelector('[data-pt-pin]');
    var listEl = drawer.querySelector('[data-pt-list]');
    var errEl = drawer.querySelector('[data-pt-err]');
    var inputEl = drawer.querySelector('[data-pt-input]');
    var sendBtn = drawer.querySelector('[data-pt-send]');
    var hintEl = drawer.querySelector('[data-pt-hint]');

    if (!threadUiState.open) {
      document.body.classList.remove('pewter-thread-drawer-open');
      return;
    }
    document.body.classList.add('pewter-thread-drawer-open');
    syncThreadPaneGeometry();

    var mode = threadUiState.mode;
    var roomId = threadUiState.roomId || '';
    var roomLabel = roomDisplayLabel(roomId);
    var settings = cinnySettings();
    var backBtn = drawer.querySelector('[data-pt-back]');
    drawer.setAttribute('data-pt-mode', mode);
    if (backBtn) {
      var backLabel =
        threadUiState.fromList && mode !== 'list' ? 'All threads' : 'Back to ' + roomLabel;
      backBtn.title = backLabel;
      backBtn.setAttribute('aria-label', backLabel);
    }

    if (threadUiState.error) {
      errEl.style.display = 'block';
      errEl.textContent = threadUiState.error;
    } else {
      errEl.style.display = 'none';
      errEl.textContent = '';
    }
    var attachBtn = drawer.querySelector('[data-pt-attach]');
    if (attachBtn) attachBtn.disabled = !!threadUiState.sending || !!threadUiState.editingEventId;
    sendBtn.disabled = !!threadUiState.sending;
    renderThreadComposerAux(drawer);
    var sendHint = settings.enterForNewline
      ? 'Ctrl + Enter to send · Paste or drop files'
      : 'Enter to send · Shift + Enter for a new line · Paste or drop files';
    autosizeThreadComposer(inputEl);

    if (mode === 'list') {
      var listRec = roomThreadsCache.get(roomId);
      var total = listRec && listRec.items ? listRec.items.length : 0;
      titleEl.textContent = 'Threads';
      renderSubtitleBreadcrumb(
        subEl,
        roomLabel,
        total > 0 ? (total === 1 ? '1 thread' : total + ' threads') : ''
      );
      threadUiState.listSig = threadListSignature(roomId, (listRec && listRec.items) || []);
      renderThreadListInto(listEl, roomId, settings);
      return;
    }

    if (mode === 'create') {
      titleEl.textContent = 'New thread';
      renderSubtitleBreadcrumb(subEl, roomLabel, '');
      inputEl.placeholder = 'Start a thread…';
      inputEl.setAttribute('aria-label', 'Thread starter');
      sendBtn.title = threadUiState.sending ? 'Creating…' : 'Create thread';
      sendBtn.setAttribute('aria-label', sendBtn.title);
      hintEl.textContent = sendHint;
      listEl.setAttribute('data-pt-key', 'create|' + roomId);
      listEl.innerHTML =
        '<div class="pt-empty">' +
        '<span class="pt-empty-title">Start a thread in ' +
        escapeHtml(roomLabel) +
        '</span>' +
        '<span>The first line becomes its name in the sidebar. Lead with a bold title, ' +
        'for example <code>🧭 **Topic**</code> and a one-line summary.</span>' +
        '</div>';
      return;
    }

    var rootId = threadUiState.rootId;
    var roomRec = roomThreadsCache.get(roomId);
    var isPinned = !!(roomRec && roomRec.pinnedSet && roomRec.pinnedSet.has(rootId));
    if (pinBtn.getAttribute('data-pinned') !== (isPinned ? '1' : '0')) {
      pinBtn.setAttribute('data-pinned', isPinned ? '1' : '0');
      pinBtn.setAttribute('aria-pressed', isPinned ? 'true' : 'false');
      pinBtn.innerHTML = ptIcon(isPinned ? ICON_PIN_FILLED : ICON_PIN, '');
    }
    pinBtn.title = isPinned ? 'Unpin thread' : 'Pin thread';
    pinBtn.setAttribute('aria-label', pinBtn.title);
    inputEl.placeholder = 'Reply in thread…';
    inputEl.setAttribute('aria-label', 'Reply in thread');
    sendBtn.title = threadUiState.sending ? 'Sending…' : 'Send';
    sendBtn.setAttribute('aria-label', sendBtn.title);
    hintEl.textContent = sendHint;

    var rootEv = threadUiState.rootEvent;
    var replyCount = threadUiState.replies.length;
    titleEl.textContent = rootEv ? extractThreadTitle(rootEv) : 'Thread';
    renderSubtitleBreadcrumb(subEl, roomLabel, replyCountLabel(replyCount));

    // Keep the reader's place on background refreshes; follow the tail only when already there.
    var viewKey = 'thread|' + roomId + '|' + rootId;
    var sameView = listEl.getAttribute('data-pt-key') === viewKey;
    var prevTop = listEl.scrollTop;
    var wasAtEnd = listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight < 48;
    listEl.setAttribute('data-pt-key', viewKey);
    listEl.innerHTML = '';

    if (threadUiState.loading && !rootEv) {
      var loadDiv = document.createElement('div');
      loadDiv.className = 'pt-note';
      loadDiv.textContent = 'Loading thread…';
      listEl.appendChild(loadDiv);
      return;
    }

    var sampledColors = sampleTimelineNameColors(roomId);
    var legacyColors = !!settings.legacyUsernameColor;

    // Cinny "Modern" row: 36px avatar gutter, coloured name + right-aligned time, 15/22 body;
    // a message from the same sender within 2 minutes collapses under the previous one.
    function appendEventRow(ev, isRoot, prevEv) {
      if (!ev) return;
      var ts = Number(ev.origin_server_ts || 0);
      var collapsed =
        !isRoot &&
        !!prevEv &&
        prevEv.sender === ev.sender &&
        Math.abs(ts - Number(prevEv.origin_server_ts || 0)) < 120000;
      var timeText = formatLocalTime(ts, settings);

      var row = document.createElement('div');
      row.className = 'pt-msg' + (isRoot ? ' pt-msg-root' : '');
      if (ev.event_id) row.setAttribute('data-pt-event', ev.event_id);

      var gutter = document.createElement('div');
      gutter.className = 'pt-msg-gutter';
      var main = document.createElement('div');
      main.className = 'pt-msg-main';

      if (collapsed) {
        row.setAttribute('data-collapsed', '1');
        row.title = timeText;
      } else {
        gutter.appendChild(buildUserAvatarDom(roomId, ev.sender));
        var meta = document.createElement('div');
        meta.className = 'pt-msg-meta';
        var sEl = document.createElement('span');
        sEl.className = 'pt-msg-sender';
        sEl.textContent = senderLabel(roomId, ev.sender);
        sEl.title = ev.sender || '';
        var nameColor = resolveUserNameColor(roomId, ev.sender, sampledColors, legacyColors);
        if (nameColor) sEl.style.color = nameColor;
        var tEl = document.createElement('time');
        tEl.className = 'pt-msg-time';
        tEl.textContent = timeText;
        if (ts) {
          var when = new Date(ts);
          tEl.setAttribute('datetime', when.toISOString());
          tEl.title = when.toLocaleString();
        }
        meta.appendChild(sEl);
        meta.appendChild(tEl);
        main.appendChild(meta);
      }

      var bodyWrap = document.createElement('div');
      bodyWrap.className = 'pt-msg-body';
      bodyWrap.appendChild(buildMessageBodyDom(ev));
      if (effectiveEventRecord(ev).edited) {
        var edTag = document.createElement('span');
        edTag.className = 'pt-msg-edited';
        edTag.textContent = '(edited)';
        bodyWrap.appendChild(edTag);
      }
      main.appendChild(bodyWrap);

      var ann =
        ev.unsigned &&
        ev.unsigned['m.relations'] &&
        ev.unsigned['m.relations']['m.annotation'];
      var annChunk = ann && Array.isArray(ann.chunk) ? ann.chunk : [];
      if (annChunk.length > 0 && ev.event_id) {
        var reactRow = document.createElement('div');
        reactRow.className = 'pt-reactions';
        for (var rIdx = 0; rIdx < annChunk.length; rIdx += 1) {
          (function (agg) {
            if (!agg || agg.type !== 'm.reaction' || !agg.key) return;
            var pill = document.createElement('button');
            pill.type = 'button';
            pill.className = 'pt-react-pill';
            pill.textContent = agg.key + ' ' + Number(agg.count || 1);
            pill.title = 'React with ' + agg.key;
            pill.addEventListener('click', function () {
              var txn = 'ptr' + Date.now() + '_' + Math.random().toString(36).slice(2, 7);
              mxFetchJson(
                '/_matrix/client/v3/rooms/' +
                  encodeURIComponent(roomId) +
                  '/send/m.reaction/' +
                  encodeURIComponent(txn),
                {
                  method: 'PUT',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({
                    'm.relates_to': {
                      rel_type: 'm.annotation',
                      event_id: ev.event_id,
                      key: agg.key,
                    },
                  }),
                }
              )
                .then(function () {
                  loadActiveThreadMessages(false);
                })
                .catch(function () {});
            });
            reactRow.appendChild(pill);
          })(annChunk[rIdx]);
        }
        if (reactRow.children.length > 0) {
          main.appendChild(reactRow);
        }
      }

      row.appendChild(gutter);
      row.appendChild(main);
      listEl.appendChild(row);
    }

    if (rootEv) {
      appendEventRow(rootEv, true, null);
    }

    var divLine = document.createElement('div');
    divLine.className = 'pt-divider';
    divLine.textContent = replyCount === 0 ? 'No replies yet' : replyCountLabel(replyCount);
    listEl.appendChild(divLine);

    for (var i = 0; i < threadUiState.replies.length; i += 1) {
      appendEventRow(threadUiState.replies[i], false, i > 0 ? threadUiState.replies[i - 1] : null);
    }
    listEl.scrollTop = !sameView || wasAtEnd ? listEl.scrollHeight : prevTop;
  }

  function loadActiveThreadMessages(showSpinner) {
    var roomId = threadUiState.roomId;
    var rootId = threadUiState.rootId;
    if (!roomId || !rootId) return;
    if (showSpinner) {
      threadUiState.loading = true;
      renderThreadDrawerContents();
    }

    Promise.all([
      ensureRoomMembers(roomId),
      fetchSingleEventCached(roomId, rootId),
      fetchAllThreadRelations(roomId, rootId),
    ])
      .then(function (res) {
        if (threadUiState.roomId !== roomId || threadUiState.rootId !== rootId) return;
        var rootEv = res[1];
        var rawReplies = res[2] || [];
        var seenIds = new Set();
        var replies = [];
        var cachedRec = roomThreadsCache.get(roomId);

        for (var i = 0; i < rawReplies.length; i += 1) {
          var ev = rawReplies[i];
          if (!ev || !ev.event_id || seenIds.has(ev.event_id)) continue;
          if (ev.type !== 'm.room.message') continue;
          if (ev.unsigned && ev.unsigned.redacted_because) continue;
          var rel = (ev.content && ev.content['m.relates_to']) || {};
          if (rel.rel_type === 'm.replace') continue;
          seenIds.add(ev.event_id);
          replies.push(ev);
          if (cachedRec) cachedRec.replyToRoot.set(ev.event_id, rootId);
        }

        replies.sort(function (a, b) {
          return Number(a.origin_server_ts || 0) - Number(b.origin_server_ts || 0);
        });

        threadUiState.rootEvent = rootEv;
        threadUiState.replies = replies;
        threadUiState.loading = false;
        threadUiState.error = '';

        var latestTs = replies.length
          ? replies[replies.length - 1].origin_server_ts
          : rootEv && rootEv.origin_server_ts;
        markThreadSeen(rootId, latestTs || Date.now());
        renderThreadDrawerContents();
        scheduleThreadsUiSync();
      })
      .catch(function (err) {
        if (threadUiState.roomId !== roomId || threadUiState.rootId !== rootId) return;
        threadUiState.loading = false;
        threadUiState.error = (err && err.message) || 'Could not load thread.';
        renderThreadDrawerContents();
      });
  }

  function navigateSidebarToRoomIfNeeded(roomId, sidebarAnchor) {
    var curKey = currentActiveRoomKey();
    var meta = roomIdToMeta.get(roomId);
    var alreadyInRoom =
      curKey === roomId || (meta && meta.alias && curKey === meta.alias);
    if (!alreadyInRoom && sidebarAnchor && typeof sidebarAnchor.click === 'function') {
      threadUiState.navigatingToRoom = true;
      sidebarAnchor.click();
    }
  }

  function findMainRoomColumn() {
    var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
    var cur = ed;
    while (cur && cur.parentElement && cur !== document.body) {
      var rcs = window.getComputedStyle(cur);
      if (rcs.display === 'flex' && rcs.flexDirection === 'column' && cur.children.length === 2) {
        var hRect = cur.firstElementChild.getBoundingClientRect();
        var bRect = cur.lastElementChild.getBoundingClientRect();
        if (hRect.height >= 36 && hRect.height <= 76 && bRect.height > 200) {
          return cur;
        }
      }
      cur = cur.parentElement;
    }
    return null;
  }

  function collapseCinnySideDrawerIfTight() {
    if (window.innerWidth >= 1560) return;
    var roomCol = findMainRoomColumn();
    var splitRow = roomCol && roomCol.parentElement;
    if (!splitRow || splitRow.children.length < 3) return;
    var sidePane = splitRow.lastElementChild;
    if (!sidePane || sidePane === roomCol) return;
    var sideHeader = sidePane.firstElementChild;
    if (!sideHeader) return;
    var btns = sideHeader.querySelectorAll('button');
    if (btns.length > 0) {
      var closeBtn = btns[btns.length - 1];
      if (closeBtn && typeof closeBtn.click === 'function') {
        closeBtn.click();
      }
    }
  }

  function openThreadDrawer(roomId, rootId, sidebarAnchor, viaList) {
    if (!roomId || !rootId) return;
    if (threadUiState.roomId !== roomId || threadUiState.rootId !== rootId) {
      resetThreadComposerTransientState();
    }
    navigateSidebarToRoomIfNeeded(roomId, sidebarAnchor);
    var cached = roomThreadsCache.get(roomId);
    var hit = null;
    if (cached && cached.items) {
      for (var i = 0; i < cached.items.length; i += 1) {
        if (cached.items[i].rootId === rootId) {
          hit = cached.items[i];
          break;
        }
      }
    }
    threadUiState.open = true;
    threadUiState.mode = 'thread';
    threadUiState.fromList = !!viaList;
    threadUiState.roomId = roomId;
    threadUiState.rootId = rootId;
    threadUiState.rootEvent = (hit && hit.rootEvent) || eventByIdCache.get(roomId + '|' + rootId) || null;
    threadUiState.replies = [];
    threadUiState.error = '';
    markThreadSeen(rootId, (hit && hit.latestTs) || Date.now());
    renderThreadDrawerContents();
    loadActiveThreadMessages(true);
    scheduleThreadsUiSync();
  }

  function openNewThreadCreator(roomId, sidebarAnchor, viaList) {
    if (!roomId) return;
    resetThreadComposerTransientState();
    navigateSidebarToRoomIfNeeded(roomId, sidebarAnchor);
    threadUiState.open = true;
    threadUiState.mode = 'create';
    threadUiState.fromList = !!viaList;
    threadUiState.roomId = roomId;
    threadUiState.rootId = null;
    threadUiState.rootEvent = null;
    threadUiState.replies = [];
    threadUiState.error = '';
    renderThreadDrawerContents();
    var drawer = ensureThreadDrawerDom();
    var inputEl = drawer.querySelector('[data-pt-input]');
    if (inputEl) inputEl.focus();
    scheduleThreadsUiSync();
  }

  function computeMentionsForRoom(roomId, text) {
    var members = roomMembersCache.get(roomId) || new Map();
    var me = detectStoredUserId();
    var users = new Set();
    var fullMatches = text.match(/@[A-Za-z0-9._=/+-]+:[A-Za-z0-9.-]+/g) || [];
    for (var i = 0; i < fullMatches.length; i += 1) {
      if (members.has(fullMatches[i]) && fullMatches[i] !== me) {
        users.add(fullMatches[i]);
      }
    }
    var byLocal = new Map();
    members.forEach(function (_disp, uid) {
      var local = uid.split(':')[0].slice(1).toLowerCase();
      if (!byLocal.has(local)) byLocal.set(local, []);
      byLocal.get(local).push(uid);
    });
    var shortRe = /(?:^|[^\w@])@([A-Za-z0-9._=-]+)(?![:\w])/g;
    var sm;
    while ((sm = shortRe.exec(text)) !== null) {
      var hits = byLocal.get(sm[1].toLowerCase());
      if (hits && hits.length === 1 && hits[0] !== me) {
        users.add(hits[0]);
      }
    }
    var out = { user_ids: Array.from(users) };
    if (/(?:^|[^\w@])@room\b/.test(text)) out.room = true;
    return out;
  }

  function toggleActiveThreadPin() {
    var roomId = threadUiState.roomId;
    var rootId = threadUiState.rootId;
    if (!roomId || !rootId) return;
    mxFetchJson(
      '/_matrix/client/v3/rooms/' +
        encodeURIComponent(roomId) +
        '/state/m.room.pinned_events/'
    )
      .catch(function () {
        return { pinned: [] };
      })
      .then(function (cur) {
        var list = Array.isArray(cur && cur.pinned) ? cur.pinned.slice() : [];
        var idx = list.indexOf(rootId);
        if (idx >= 0) {
          list.splice(idx, 1);
        } else {
          list.push(rootId);
        }
        return mxFetchJson(
          '/_matrix/client/v3/rooms/' +
            encodeURIComponent(roomId) +
            '/state/m.room.pinned_events/',
          {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ pinned: list }),
          }
        );
      })
      .then(function () {
        invalidateRoomThreads(roomId, true);
      })
      .catch(function (err) {
        threadUiState.error =
          err && err.status === 403
            ? 'Moderator permission required to pin/unpin thread cards.'
            : (err && err.message) || 'Could not update pins.';
        renderThreadDrawerContents();
      });
  }

  function probeImageNaturalDims(previewUrl) {
    if (!previewUrl || typeof window.Image !== 'function') {
      return Promise.resolve(null);
    }
    return new Promise(function (resolve) {
      var im = new window.Image();
      var done = false;
      var finish = function (res) {
        if (done) return;
        done = true;
        resolve(res);
      };
      var t = setTimeout(function () {
        finish(null);
      }, 1500);
      im.onload = function () {
        clearTimeout(t);
        var w = Number(im.naturalWidth || im.width || 0);
        var h = Number(im.naturalHeight || im.height || 0);
        finish(w > 0 && h > 0 ? { w: w, h: h } : null);
      };
      im.onerror = function () {
        clearTimeout(t);
        finish(null);
      };
      im.src = previewUrl;
    });
  }

  function uploadMatrixAttachment(att) {
    var tok = storedAccessToken();
    if (!tok) return Promise.reject(new Error('Not signed in'));
    var base = storedBaseUrl().replace(/\/+$/, '');
    var fetchFn = origFetch || window.fetch;
    var mime = att.mime || 'application/octet-stream';
    return Promise.all([
      fetchFn
        .call(
          window,
          base + '/_matrix/media/v3/upload?filename=' + encodeURIComponent(att.name),
          {
            method: 'POST',
            headers: {
              Authorization: 'Bearer ' + tok,
              'Content-Type': mime,
            },
            body: att.file,
          }
        )
        .then(function (res) {
          return res
            .json()
            .catch(function () {
              return {};
            })
            .then(function (data) {
              if (!res.ok || !data || !data.content_uri) {
                throw new Error((data && data.error) || 'Upload HTTP ' + res.status);
              }
              return data.content_uri;
            });
        }),
      att.isImage ? probeImageNaturalDims(att.previewUrl) : Promise.resolve(null),
    ]).then(function (pair) {
      var mxc = pair[0];
      var dims = pair[1];
      var major = mime.split('/')[0];
      var msgtype =
        major === 'image'
          ? 'm.image'
          : major === 'video'
          ? 'm.video'
          : major === 'audio'
          ? 'm.audio'
          : 'm.file';
      var info = { mimetype: mime, size: att.size };
      if (dims) {
        info.w = dims.w;
        info.h = dims.h;
      }
      return { mxc: mxc, msgtype: msgtype, info: info, filename: att.name };
    });
  }

  function sendRoomMessageEvent(roomId, payload) {
    var txnId = 'pt' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
    return mxFetchJson(
      '/_matrix/client/v3/rooms/' +
        encodeURIComponent(roomId) +
        '/send/m.room.message/' +
        encodeURIComponent(txnId),
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    );
  }

  function buildThreadRelatesTo(rootId, lastEventId) {
    return {
      rel_type: 'm.thread',
      event_id: rootId,
      is_falling_back: true,
      'm.in_reply_to': { event_id: lastEventId || rootId },
    };
  }

  function submitThreadComposer() {
    if (threadUiState.sending || !threadUiState.open || !threadUiState.roomId) return;
    if (threadUiState.mode === 'list') return;
    var drawer = ensureThreadDrawerDom();
    var inputEl = drawer.querySelector('[data-pt-input]');
    var body = String((inputEl && inputEl.value) || '').trim();
    var attachments = (threadUiState.attachments || []).slice();
    var editId = threadUiState.editingEventId;

    if (editId) {
      if (!body || body === threadUiState.editingOrigBody) {
        cancelThreadEditMode(true);
        return;
      }
    } else if (!body && attachments.length === 0) {
      return;
    }

    var roomId = threadUiState.roomId;
    var isCreate = threadUiState.mode === 'create' && !editId;
    var rootId = threadUiState.rootId;
    closeThreadMentionMenu();
    threadUiState.sending = true;
    threadUiState.error = '';
    renderThreadDrawerContents();

    ensureRoomMembers(roomId)
      .then(function () {
        if (editId) {
          var editHtml = markdownToMatrixHtml(body);
          var newContent = {
            msgtype: 'm.text',
            body: body,
            format: 'org.matrix.custom.html',
            formatted_body: editHtml,
            'm.mentions': computeMentionsForRoom(roomId, body),
          };
          var editPayload = {
            msgtype: 'm.text',
            body: '* ' + body,
            format: 'org.matrix.custom.html',
            formatted_body: '* ' + editHtml,
            'm.mentions': newContent['m.mentions'],
            'm.new_content': newContent,
            'm.relates_to': {
              rel_type: 'm.replace',
              event_id: editId,
            },
          };
          eventByIdCache.delete(roomId + '|' + editId);
          return sendRoomMessageEvent(roomId, editPayload);
        }

        var lastReply =
          threadUiState.replies.length > 0
            ? threadUiState.replies[threadUiState.replies.length - 1].event_id
            : rootId;
        var activeRootId = isCreate ? null : rootId;

        if (attachments.length === 0) {
          var formatted = markdownToMatrixHtml(body);
          var textPayload = {
            msgtype: 'm.text',
            body: body,
            format: 'org.matrix.custom.html',
            formatted_body: formatted,
            'm.mentions': computeMentionsForRoom(roomId, body),
          };
          if (activeRootId) {
            textPayload['m.relates_to'] = buildThreadRelatesTo(activeRootId, lastReply);
          }
          return sendRoomMessageEvent(roomId, textPayload);
        }

        // Single attachment + typed text => single Matrix v1.10 / MSC2530 captioned media message!
        // Multiple attachments => send each attachment in sequence, plus any typed message after.
        var singleCaptioned = attachments.length === 1 && body.length > 0;
        var firstSentEvent = null;
        var chain = Promise.resolve();

        attachments.forEach(function (att) {
          chain = chain.then(function () {
            return uploadMatrixAttachment(att).then(function (up) {
              var mediaPayload = {
                msgtype: up.msgtype,
                body: singleCaptioned ? body : up.filename,
                filename: up.filename,
                url: up.mxc,
                info: up.info,
              };
              if (singleCaptioned) {
                mediaPayload.format = 'org.matrix.custom.html';
                mediaPayload.formatted_body = markdownToMatrixHtml(body);
                mediaPayload['m.mentions'] = computeMentionsForRoom(roomId, body);
              }
              if (activeRootId) {
                mediaPayload['m.relates_to'] = buildThreadRelatesTo(activeRootId, lastReply);
              }
              return sendRoomMessageEvent(roomId, mediaPayload).then(function (sentEv) {
                if (!firstSentEvent) firstSentEvent = sentEv;
                if (sentEv && sentEv.event_id) {
                  lastReply = sentEv.event_id;
                  if (!activeRootId) activeRootId = sentEv.event_id;
                }
                return sentEv;
              });
            });
          });
        });

        if (!singleCaptioned && body.length > 0) {
          chain = chain.then(function () {
            var followPayload = {
              msgtype: 'm.text',
              body: body,
              format: 'org.matrix.custom.html',
              formatted_body: markdownToMatrixHtml(body),
              'm.mentions': computeMentionsForRoom(roomId, body),
            };
            if (activeRootId) {
              followPayload['m.relates_to'] = buildThreadRelatesTo(activeRootId, lastReply);
            }
            return sendRoomMessageEvent(roomId, followPayload);
          });
        }

        return chain.then(function (lastSent) {
          return firstSentEvent || lastSent;
        });
      })
      .then(function (sent) {
        var newEid = sent && sent.event_id;
        if (inputEl) {
          inputEl.value = '';
          autosizeThreadComposer(inputEl);
        }
        resetThreadComposerTransientState();
        threadUiState.sending = false;
        if (isCreate && newEid) {
          // Best-effort pin so the 0-reply root immediately appears as a sidebar card;
          // gracefully ignored if the sender does not have m.room.pinned_events PL.
          mxFetchJson(
            '/_matrix/client/v3/rooms/' +
              encodeURIComponent(roomId) +
              '/state/m.room.pinned_events/'
          )
            .catch(function () {
              return { pinned: [] };
            })
            .then(function (cur) {
              var pins = Array.isArray(cur && cur.pinned) ? cur.pinned.slice() : [];
              if (pins.indexOf(newEid) === -1) pins.push(newEid);
              return mxFetchJson(
                '/_matrix/client/v3/rooms/' +
                  encodeURIComponent(roomId) +
                  '/state/m.room.pinned_events/',
                {
                  method: 'PUT',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ pinned: pins }),
                }
              );
            })
            .catch(function () {})
            .then(function () {
              invalidateRoomThreads(roomId, true);
              openThreadDrawer(roomId, newEid, null);
            });
          return;
        }
        markThreadSeen(rootId, Date.now() + 2000);
        invalidateRoomThreads(roomId, true);
        loadActiveThreadMessages(false);
      })
      .catch(function (err) {
        threadUiState.sending = false;
        threadUiState.error = (err && err.message) || 'Failed to send message.';
        renderThreadDrawerContents();
      });
  }

  // Structure contract (web/test_web.py): tree.children = [head, .pewter-thread-cards],
  // and every .pewter-thread-card's first child is its title span.
  function buildSidebarThreadTreeDom(roomId, record, roomAnchor) {
    var items = (record && record.items) || [];
    var collapsed = isRoomThreadsCollapsed(roomId);
    var seenMap = loadSeenMap();
    var me = detectStoredUserId();
    var countLabel = items.length === 1 ? '1 thread' : items.length + ' threads';

    var wrap = document.createElement('div');
    wrap.className = 'pewter-thread-tree';
    wrap.setAttribute('data-pewter-ui', '1');

    var head = document.createElement('div');
    head.className = 'pewter-thread-tree-head';

    var toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'pewter-thread-toggle';
    toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    toggle.title = collapsed ? 'Show threads' : 'Hide threads';
    toggle.innerHTML =
      ptIcon(collapsed ? ICON_CHEVRON_RIGHT : ICON_CHEVRON_BOTTOM, 'pt-ico-50') +
      '<span class="pewter-thread-toggle-label">' +
      escapeHtml(countLabel) +
      '</span>';
    toggle.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      setRoomThreadsCollapsed(roomId, !collapsed);
      syncSidebarThreadCards(true);
    });

    var addBtn = document.createElement('button');
    addBtn.type = 'button';
    addBtn.className = 'pewter-thread-add';
    addBtn.title = 'New thread';
    addBtn.setAttribute('aria-label', 'New thread');
    addBtn.innerHTML = ptIcon(ICON_PLUS, 'pt-ico-50');
    addBtn.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      openNewThreadCreator(roomId, roomAnchor);
    });

    head.appendChild(toggle);
    head.appendChild(addBtn);
    wrap.appendChild(head);

    if (!collapsed) {
      var list = document.createElement('div');
      list.className = 'pewter-thread-cards';

      for (var i = 0; i < items.length; i += 1) {
        (function (item) {
          var isActive =
            threadUiState.open &&
            threadUiState.mode === 'thread' &&
            threadUiState.roomId === roomId &&
            threadUiState.rootId === item.rootId;
          var seenTs = Number(seenMap[item.rootId] || 0);
          var isUnread =
            !isActive &&
            item.count > 0 &&
            item.latestTs > seenTs &&
            item.latestSender !== me;

          var btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'pewter-thread-card';
          // Cinny's own vocabulary: filled row = open, bold + dot = unread (never bold for "open").
          if (isActive) {
            btn.setAttribute('data-active', '1');
            btn.setAttribute('aria-current', 'true');
          }
          if (isUnread) btn.setAttribute('data-unread', '1');
          btn.title =
            item.title +
            (item.count > 0 ? ' · ' + (item.count === 1 ? '1 reply' : item.count + ' replies') : '') +
            (isUnread ? ' · unread' : '');

          var titleSpan = document.createElement('span');
          titleSpan.className = 'pewter-thread-card-title';
          titleSpan.textContent = item.title;
          btn.appendChild(titleSpan);

          if (isUnread) {
            var dot = document.createElement('span');
            dot.className = 'pewter-thread-dot';
            btn.appendChild(dot);
          }
          if (item.count > 0) {
            // A quiet numeral, not a pill: pills are Cinny's unread/mention badges.
            var cnt = document.createElement('span');
            cnt.className = 'pewter-thread-count';
            cnt.textContent = String(item.count);
            btn.appendChild(cnt);
          }

          btn.addEventListener('click', function (ev) {
            ev.preventDefault();
            ev.stopPropagation();
            openThreadDrawer(roomId, item.rootId, roomAnchor);
          });
          list.appendChild(btn);
        })(items[i]);
      }
      wrap.appendChild(list);
    }

    return wrap;
  }

  function syncSidebarThreadCards(forceRebuild) {
    if (!storedAccessToken()) return;
    ensureThreadStyles();
    var anchors = document.querySelectorAll('[data-index] a[href]');
    for (var i = 0; i < anchors.length; i += 1) {
      (function (anchor) {
        var qa = anchor.closest('[data-index]');
        if (!qa) return;
        var roomKey = parseSidebarRoomKey(anchor.getAttribute('href') || '');
        var existingTree = qa.querySelector(':scope > .pewter-thread-tree');
        if (!roomKey) {
          if (existingTree) existingTree.remove();
          return;
        }
        var labelText = (anchor.textContent || '').trim();
        resolveRoomKeyToId(roomKey).then(function (roomId) {
          if (!roomId || !document.body.contains(qa)) return;
          if (labelText && !roomIdToMeta.get(roomId)) {
            rememberRoomAlias(roomId, roomKey.charAt(0) === '#' ? roomKey : '', '');
          }
          fetchRoomThreads(roomId, false).then(function (rec) {
            if (!document.body.contains(qa)) return;
            var curAnchor = qa.querySelector('a[href]');
            if (!curAnchor || parseSidebarRoomKey(curAnchor.getAttribute('href') || '') !== roomKey) {
              return;
            }
            var curTree = qa.querySelector(':scope > .pewter-thread-tree');
            var items = (rec && rec.items) || [];
            if (items.length === 0) {
              if (curTree) curTree.remove();
              return;
            }
            var collapsed = isRoomThreadsCollapsed(roomId);
            var seenMap = loadSeenMap();
            var threadViewActiveHere = !!(threadUiState.open && threadUiState.roomId === roomId);
            var navRow = curAnchor.parentElement;
            if (navRow && navRow.setAttribute) {
              if (threadViewActiveHere && threadUiState.mode === 'thread') {
                navRow.setAttribute('data-pewter-thread-active', '1');
              } else if (navRow.hasAttribute && navRow.hasAttribute('data-pewter-thread-active')) {
                navRow.removeAttribute('data-pewter-thread-active');
              }
            }
            if (!curAnchor.dataset.pewterParentBound) {
              curAnchor.dataset.pewterParentBound = '1';
              curAnchor.addEventListener('click', function () {
                if (threadUiState.open && !threadUiState.navigatingToRoom) {
                  closeThreadDrawer();
                }
              });
            }
            var activeKey = threadViewActiveHere ? threadUiState.rootId || threadUiState.mode : '';
            var sig =
              roomId +
              '|c=' +
              (collapsed ? '1' : '0') +
              '|a=' +
              activeKey +
              '|' +
              items
                .map(function (it) {
                  return (
                    it.rootId +
                    ':' +
                    it.count +
                    ':' +
                    it.latestTs +
                    ':' +
                    (Number(seenMap[it.rootId] || 0) >= it.latestTs ? 's' : 'u') +
                    ':' +
                    it.title
                  );
                })
                .join(',');

            if (!forceRebuild && curTree && curTree.dataset.pewterSig === sig) {
              if (curTree !== qa.lastElementChild) qa.appendChild(curTree);
              return;
            }
            var nextTree = buildSidebarThreadTreeDom(roomId, rec, curAnchor);
            nextTree.dataset.pewterSig = sig;
            if (curTree) {
              qa.replaceChild(nextTree, curTree);
            } else {
              qa.appendChild(nextTree);
            }
          });
        });
      })(anchors[i]);
    }
  }

  // Cinny already renders `[Thread] ↳ Name excerpt…` above every thread reply. The "Thread" part is
  // <button data-event-id="<thread root id>">…Thread</button>; the excerpt is a second button that
  // jumps to the replied-to message. (Hover-toolbar buttons also carry data-event-id, but with the
  // message's own id, hence the `=== mid` skip.)
  function findCinnyThreadIndicator(msgEl, mid) {
    var btns = msgEl.querySelectorAll('button[data-event-id]');
    for (var i = 0; i < btns.length; i += 1) {
      var eid = btns[i].getAttribute('data-event-id');
      if (!eid || eid === mid) continue;
      if ((btns[i].textContent || '').trim() === 'Thread') return btns[i];
    }
    return null;
  }

  // Click = open the thread drawer; modified click keeps Cinny's native jump-to-root.
  function hookCinnyThreadIndicator(btn) {
    if (btn.getAttribute('data-pewter-thread-hook') === '1') return;
    btn.setAttribute('data-pewter-thread-hook', '1');
    btn.setAttribute('title', 'Open thread');
    btn.addEventListener('click', function (ev) {
      if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      var rootId = btn.getAttribute('data-event-id'); // read live: React may recycle the node
      var roomKey = currentActiveRoomKey();
      if (!rootId || !roomKey) return;
      ev.preventDefault();
      ev.stopPropagation();
      resolveRoomKeyToId(roomKey).then(function (rid) {
        if (rid) openThreadDrawer(rid, rootId, null);
      });
    });
  }

  // The column holding reply row / body / reactions (Cinny gives it inline `max-width: 100%`),
  // so the summary lines up with the message text instead of sitting under the avatar.
  function findMessageContentColumn(msgEl) {
    var cands = msgEl.querySelectorAll('div[style*="max-width: 100%"]');
    for (var i = 0; i < cands.length; i += 1) {
      if (!cands[i].closest('[data-pewter-ui]')) return cands[i];
    }
    return null;
  }

  function syncHeaderThreadsButton(roomId, threadCount) {
    var roomCol = findMainRoomColumn();
    var headerEl = roomCol && roomCol.firstElementChild;
    if (!headerEl) return;
    var pressed = !!(threadUiState.open && threadUiState.roomId === roomId);
    var sig = threadCount + '|' + (pressed ? '1' : '0');
    var btn = headerEl.querySelector('[data-pewter-new-thread-hdr]');
    if (!btn) {
      var headerRow =
        headerEl.children.length === 1 && headerEl.firstElementChild
          ? headerEl.firstElementChild
          : headerEl;
      var rightBox = headerRow.lastElementChild || headerRow;
      btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'pewter-header-threads-btn';
      btn.setAttribute('data-pewter-ui', '1');
      btn.setAttribute('data-pewter-new-thread-hdr', '1');
      btn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        var rid = btn.dataset.pewterRoomId;
        if (threadUiState.open && threadUiState.mode === 'list' && threadUiState.roomId === rid) {
          closeThreadDrawer();
        } else {
          openThreadListDrawer(rid);
        }
      });
      rightBox.insertBefore(btn, rightBox.firstChild);
    }
    btn.dataset.pewterRoomId = roomId;
    if (btn.dataset.pewterSig === sig) return;
    btn.dataset.pewterSig = sig;
    btn.title = 'Threads';
    btn.setAttribute(
      'aria-label',
      threadCount > 0 ? 'Threads (' + threadCount + ')' : 'Threads'
    );
    btn.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    // Same anatomy as Cinny's Pinned Messages button: Secondary pill badge top-left, icon fills while open.
    btn.innerHTML =
      (threadCount > 0 ? '<span class="pt-badge">' + threadCount + '</span>' : '') +
      ptIcon(pressed ? ICON_THREAD_FILLED : ICON_THREAD, '');
  }

  function syncRoomHeaderAndTimelineThreads() {
    if (!storedAccessToken()) return;
    var roomKey = currentActiveRoomKey();
    if (!roomKey) {
      if (threadUiState.open) closeThreadDrawer();
      return;
    }

    resolveRoomKeyToId(roomKey).then(function (roomId) {
      if (!roomId || currentActiveRoomKey() !== roomKey) return;
      if (threadUiState.open && threadUiState.roomId && threadUiState.roomId !== roomId) {
        // User clicked into a different room in the sidebar: show that room cleanly!
        closeThreadDrawer();
      }
      fetchRoomThreads(roomId, false).then(function (rec) {
        if (currentActiveRoomKey() !== roomKey) return;
        var items = (rec && rec.items) || [];
        var byRoot = new Map();
        for (var i = 0; i < items.length; i += 1) {
          byRoot.set(items[i].rootId, items[i]);
        }
        var replyToRoot = (rec && rec.replyToRoot) || new Map();
        var settings = cinnySettings();

        syncHeaderThreadsButton(roomId, items.length);

        if (threadUiState.open && threadUiState.mode === 'list' && threadUiState.roomId === roomId) {
          if (threadUiState.listSig !== threadListSignature(roomId, items)) {
            renderThreadDrawerContents();
          }
        }

        var msgNodes = document.querySelectorAll('[data-message-id]');
        for (var m = 0; m < msgNodes.length; m += 1) {
          (function (msgEl) {
            var mid = msgEl.getAttribute('data-message-id');
            if (!mid) return;
            var rootInfo = byRoot.get(mid);
            var parentRootId = null;
            var nativeRow = null;

            if (!rootInfo) {
              nativeRow = findCinnyThreadIndicator(msgEl, mid);
              if (nativeRow) {
                parentRootId = nativeRow.getAttribute('data-event-id');
                replyToRoot.set(mid, parentRootId);
                hookCinnyThreadIndicator(nativeRow);
              } else {
                parentRootId = replyToRoot.get(mid) || null;
              }
            }

            // Belt-and-suspenders fallback alongside build_pewter_web.py's `Qq` filter:
            // hide any `m.thread` reply row from the main room timeline while keeping root pills.
            if (!rootInfo && parentRootId) {
              if (msgEl.getAttribute('data-pewter-thread-reply') !== '1') {
                msgEl.setAttribute('data-pewter-thread-reply', '1');
              }
              var staleBadge = msgEl.querySelector('[data-pewter-msg-thread]');
              if (staleBadge) staleBadge.remove();
              return;
            }
            if (msgEl.hasAttribute('data-pewter-thread-reply')) {
              msgEl.removeAttribute('data-pewter-thread-reply');
            }

            var existingBadge = msgEl.querySelector('[data-pewter-msg-thread]');
            var needsBadge = !!rootInfo;
            if (!needsBadge) {
              if (existingBadge) existingBadge.remove();
              return;
            }

            var pillMeta =
              rootInfo && rootInfo.count > 0 && rootInfo.latestTs
                ? 'Last reply ' + formatLocalTime(rootInfo.latestTs, settings)
                : '';
            var sig = rootInfo
              ? 'root:' + rootInfo.rootId + ':' + rootInfo.count + ':' + pillMeta
              : 'reply:' + parentRootId + ':' + ((parentInfo && parentInfo.title) || '');
            if (existingBadge && existingBadge.dataset.pewterSig === sig) {
              // React appends late children (e.g. first reaction) after us; stay last.
              var holder = existingBadge.parentNode;
              if (holder && holder.lastElementChild !== existingBadge) holder.appendChild(existingBadge);
              return;
            }
            if (existingBadge) existingBadge.remove();

            var badge = document.createElement('button');
            badge.type = 'button';
            badge.setAttribute('data-pewter-ui', '1');
            badge.setAttribute('data-pewter-msg-thread', '1');
            badge.dataset.pewterSig = sig;

            if (rootInfo) {
              // Thread summary under a root: a sibling of Cinny's reaction chips.
              badge.className = 'pewter-timeline-pill';
              badge.title = 'Open thread';
              badge.innerHTML =
                ptIcon(ICON_THREAD, 'pt-ico-50') +
                '<span class="pewter-tl-count">' +
                escapeHtml(rootInfo.count > 0 ? replyCountLabel(rootInfo.count) : 'Open thread') +
                '</span>' +
                (pillMeta ? '<span class="pewter-tl-meta">' + escapeHtml(pillMeta) + '</span>' : '');
              badge.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                openThreadDrawer(roomId, rootInfo.rootId, null);
              });
            } else {
              // Fallback only: a known thread reply for which Cinny rendered no "Thread" row.
              badge.className = 'pewter-timeline-chip';
              badge.title = 'Open thread';
              badge.innerHTML =
                ptIcon(ICON_THREAD, 'pt-ico-50') +
                '<span>' +
                escapeHtml('In ' + ((parentInfo && parentInfo.title) || 'thread')) +
                '</span>';
              badge.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                openThreadDrawer(roomId, parentRootId, null);
              });
            }

            var mount = findMessageContentColumn(msgEl);
            if (mount) {
              mount.appendChild(badge);
            } else {
              badge.className += ' pewter-tl-outdent';
              msgEl.appendChild(badge);
            }
          })(msgNodes[m]);
        }
      });
    });
  }

  function scheduleThreadsUiSync() {
    if (threadUiState.syncScheduled) return;
    threadUiState.syncScheduled = true;
    var run = function () {
      threadUiState.syncScheduled = false;
      if (window.location.pathname !== threadUiState.lastUrl) {
        var prevUrl = threadUiState.lastUrl;
        threadUiState.lastUrl = window.location.pathname;
        if (prevUrl && threadUiState.open && !threadUiState.navigatingToRoom) {
          var nextKey = currentActiveRoomKey();
          if (!nextKey || !isViewingRoom(threadUiState.roomId)) {
            closeThreadDrawer();
          }
        }
        threadUiState.navigatingToRoom = false;
      }
      if (threadUiState.open) {
        syncThreadPaneGeometry();
      }
      syncSidebarThreadCards(false);
      syncRoomHeaderAndTimelineThreads();
    };
    if (typeof window.requestAnimationFrame === 'function') {
      window.requestAnimationFrame(run);
    } else {
      setTimeout(run, 16);
    }
  }

  window.addEventListener('resize', function () {
    if (threadUiState.open) syncThreadPaneGeometry();
  });
  window.addEventListener('popstate', function () {
    scheduleThreadsUiSync();
  });

  window.addEventListener(
    'keydown',
    function (ev) {
      if (!ev || ev.key !== 'Escape' || voiceState.mode === 'recording') return;
      if (threadUiState.lightboxOpen) {
        ev.preventDefault();
        closePewterLightbox();
        return;
      }
      if (threadUiState.mentionItems && threadUiState.mentionItems.length > 0) {
        ev.preventDefault();
        closeThreadMentionMenu();
        return;
      }
      if (threadUiState.editingEventId) {
        ev.preventDefault();
        cancelThreadEditMode(true);
        return;
      }
      if (threadUiState.open) {
        ev.preventDefault();
        closeThreadDrawer();
      }
    },
    false
  );

  function isPewterUiNode(node) {
    var cur = node && node.nodeType === 1 ? node : node && node.parentElement;
    return !!(cur && cur.closest && cur.closest('[data-pewter-ui]'));
  }

  function applyAll() {
    applyPewterBranding();
    renderPewterMath();
    mountPewterVoiceButton();
    ensurePewterDictatePoller();
    scheduleThreadsUiSync();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', applyAll);
  } else {
    applyAll();
  }

  var obs = new MutationObserver(function (mutations) {
    var externalChange = false;
    for (var i = 0; i < mutations.length; i += 1) {
      if (!isPewterUiNode(mutations[i].target)) {
        externalChange = true;
        break;
      }
    }
    if (!externalChange) return;
    applyAll();
  });
  obs.observe(document.documentElement, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['data-mx-maths'],
  });
})();
