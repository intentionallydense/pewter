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

  if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator && navigator.serviceWorker) {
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
          url.indexOf('/state/m.room.pinned_events') !== -1 ||
          url.indexOf('/state/net.intentiondense.pewter.thread_pins/') !== -1 ||
          url.indexOf('/state/net.intentiondense.pewter.thread_meta/') !== -1)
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
    return null;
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
    var trailingSpace = !!(opts && opts.trailingSpace);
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
      var padAfter = (trailingSpace && !/^\s/.test(after)) || (after.length > 0 && !/^\s/.test(after)) ? ' ' : '';
      var piece = padBefore + trimmed + padAfter;
      threadInput.value = before + piece + after;
      var caret = before.length + padBefore.length + trimmed.length + (trailingSpace && padAfter ? 1 : 0);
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
    var toInsert = (needsSpace ? ' ' : '') + trimmed + (trailingSpace ? ' ' : '');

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
   * Native Cinny Channel-Layout Threads & `#jobs` Header Bar (MSC3440 + Pins)
   *
   * `build_pewter_web.py` enables `threadSupport: !0` in Cinny v4.12.8's bundled
   * `matrix-js-sdk` (`class Thread`) and exposes React-owned leaf slots
   * (`[data-pewter-topbar-slot]`, `[data-pewter-create-slot]`, `[data-pewter-list-slot]`)
   * plus `window.__pewter*` timeline-set & `sendEvent` hooks so threads reuse Cinny's
   * real `<RoomTimeline>` + `<RoomInput>` channel layout with 100% parity (Matrix v1.10
   * media captions, PDF/file/image viewers, Prism syntax highlighting, KaTeX, reactions,
   * read receipts, `ArrowUp` edit, `@mention` autocomplete, file paste/drop, and Whisper
   * voice dictation).
   * ========================================================================== */

  var JOB_STATE_TYPE = 'net.intentiondense.pewter.job';
  var JOB_FOLDER_KEY = 'net.intentiondense.pewter.folder';
  var JOB_VM_KEY = 'net.intentiondense.pewter.vm';
  var JOB_VM_SIZE_KEY = 'net.intentiondense.pewter.vm_size';
  var JOB_MODEL_KEY = 'net.intentiondense.pewter.model';
  var FALLBACK_VM_SIZES = [
    { id: 'cx23', cpus: 2, ram_gb: 4, disk_gb: 40, eur_hour: '0.0105', default: true },
    { id: 'cx33', cpus: 4, ram_gb: 8, disk_gb: 80, eur_hour: '0.0175' },
    { id: 'cx43', cpus: 8, ram_gb: 16, disk_gb: 160, eur_hour: '0.0320' },
    { id: 'cx53', cpus: 16, ram_gb: 32, disk_gb: 320, eur_hour: '0.0600' },
  ];
  var FALLBACK_BACKEND_MODELS = {
    'claude-code': [
      { id: 'opus', label: 'Claude Opus' },
      { id: 'claude-opus-5-6', label: 'Claude Opus 5.6' },
      { id: 'claude-opus-5-5', label: 'Claude Opus 5.5' },
      { id: 'sonnet', label: 'Claude Sonnet' },
      { id: 'claude-sonnet-5-6', label: 'Claude Sonnet 5.6' },
      { id: 'claude-sonnet-5-5', label: 'Claude Sonnet 5.5' },
      { id: 'fable', label: 'Claude Fable' },
      { id: 'claude-fable-5-2', label: 'Claude Fable 5.2' },
      { id: 'claude-fable-5-1', label: 'Claude Fable 5.1' },
      { id: 'haiku', label: 'Claude Haiku' },
      { id: 'claude-haiku-5-5', label: 'Claude Haiku 5.5' },
    ],
    agy: [
      { id: 'gemini-4-neon', label: 'Gemini Neon' },
      { id: 'gemini-4-carbon', label: 'Gemini Carbon' },
      { id: 'gemini-helium', label: 'Gemini Helium' },
      { id: 'gemini-4-hydrogen', label: 'Gemini Hydrogen' },
      { id: 'gemini-pro-orchestrator-neon', label: 'Orchestrator (Neon)' },
      { id: 'gemini-pro-orchestrator', label: 'Orchestrator (Carbon)' },
      { id: 'claude-opus-5-5', label: 'Claude Opus 5.5' },
      { id: 'claude-sonnet-5-5', label: 'Claude Sonnet 5.5' },
    ],
    native: [],
  };
  var THREAD_PINS_STATE_TYPE = 'net.intentiondense.pewter.thread_pins';
  var THREAD_META_STATE_TYPE = 'net.intentiondense.pewter.thread_meta';
  var roomThreadPinIdsCache = new Map(); // roomId -> Map<rootId, Array<eventId>>
  var roomThreadPinsFetched = new Set(); // roomId + '|' + rootId
  var roomThreadPinsInflight = new Map(); // roomId + '|' + rootId -> Promise
  var roomThreadMetaCache = new Map(); // roomId -> Map<rootId, { title, archived, updated_at }>
  var roomStateSynced = new Set(); // roomId (one-time /state scan for thread_meta, thread_pins, and #jobs)
  var roomProjectsCache = new Map(); // roomId -> { projects: [...], canPickFolder: bool, loaded: bool }
  var roomDirsCache = new Map(); // roomId + '|' + relPath -> { dirs: [...], error: '' }
  var aliasToRoomId = new Map();
  var roomIdToMeta = new Map(); // roomId -> { alias: '#...', name: '...' }
  var roomMembersCache = new Map(); // roomId -> Map<userId, displayName>
  var roomMemberAvatars = new Map(); // roomId -> Map<userId, mxc://...>
  var roomMembersLoaded = new Set();
  var roomMembersInflight = new Map();
  var avatarBlobByUrl = new Map();
  var aliasResolveInflight = new Map();
  var eventByIdCache = new Map(); // roomId + '|' + eventId -> raw event JSON
  var roomThreadsCache = new Map(); // roomId -> { items, pinnedSet, pinnedIds, replyToRoot, fetchedAt }
  var roomThreadsInflight = new Map();
  var roomThreadsRefreshing = new Map(); // roomId -> true when another forced refresh was asked for mid-flight
  var roomJobsCache = new Map(); // roomId -> Map<rootId, jobContent>
  var roomJobsOptimistic = new Map(); // roomId + '|' + rootId -> { patch, expiresAt }
  var roomJobsInflight = new Set();
  var roomJobsActionInflight = new Map(); // roomId + '|' + rootId
  var THREAD_CACHE_TTL_MS = 45000;

  var threadUiState = {
    open: false,
    mode: 'thread', // 'thread' | 'list' | 'create'
    fromList: false,
    roomId: null,
    rootId: null,
    rootEvent: null,
    error: '',
    jobError: '',
    navigatingToRoom: false,
    lastUrl: '',
    topbarSig: '',
    listSig: '',
    createSig: '',
    selectedFolder: '',
    selectedVm: false,
    selectedVmSize: '',
    selectedBackend: '',
    selectedModel: '',
    folderBrowserOpen: false,
    folderBrowsePath: '',
    renamingRootId: null,
    renameDraft: '',
    renameFocusPending: false,
    metaBusy: false,
    showArchived: false,
    jobTimerId: null,
    syncScheduled: false,
  };

  /* Thread & #jobs UI tokens mapped directly to Cinny's live `folds` theme variables
   * (Stannum Dark / Pewter Light / Silver / Butter). */
  var PT_TOKENS = [
    ['bg', '0', '#EAE7DF', '#141619'],
    ['bg-hover', '1', '#E1DDD3', '#1C1F24'],
    ['bg-active', '2', '#D6D1C6', '#252930'],
    ['bg-line', '3', '#C7C2B5', '#30353E'],
    ['on-bg', '4', '#191918', '#ECEAE4'],
    ['surface', '5', '#F5F3EE', '#1B1E23'],
    ['surface-hover', '6', '#ECEAE3', '#242830'],
    ['surface-active', '7', '#E2DFD6', '#2D323C'],
    ['surface-line', '8', '#D3CFC4', '#393F4B'],
    ['on-surface', '9', '#191918', '#ECEAE4'],
    ['sv', 'a', '#E2DFD6', '#252930'],
    ['sv-hover', 'b', '#D8D4CA', '#2E333C'],
    ['sv-active', 'c', '#CDC9BD', '#383E49'],
    ['sv-line', 'd', '#BEB9AC', '#454C59'],
    ['on-sv', 'e', '#191918', '#ECEAE4'],
    ['primary', 'f', '#2E5275', '#9BB9DA'],
    ['primary-hover', 'g', '#284867', '#8CAED4'],
    ['on-primary', 'j', '#FFFFFF', '#152333'],
    ['secondary', 'p', '#222426', '#E6E4DC'],
    ['on-secondary', 't', '#F5F3EE', '#141619'],
    ['success', 'z', '#1B6E46', '#7AD6A8'],
    ['warning', '19', '#874C0A', '#E2B279'],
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
    var BTN =
      '.pewter-thread-toggle,.pewter-thread-add,.pewter-thread-card,.pewter-timeline-pill,' +
      '.pewter-timeline-chip,.pewter-header-threads-btn,.pt-icon-btn,.pt-trow,.pt-trow-action,.pt-text-btn,' +
      '.pt-job-btn,.pt-starter-chip,.pt-pin-toggle,.pt-pin-unpin';
    st.textContent = [
      'body#appBody{' + ptTokenBlock(2) + '--pt-link:var(--tc-link,#244F7A);' +
        '--pt-mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace;' +
        '--pt-tint-primary:color-mix(in srgb,var(--pt-primary) 14%,transparent);' +
        '--pt-tint-success:color-mix(in srgb,var(--pt-success) 14%,transparent);' +
        '--pt-tint-warning:color-mix(in srgb,var(--pt-warning) 16%,transparent);' +
        '--pt-tint-critical:color-mix(in srgb,var(--pt-critical) 14%,transparent);}',
      'body#appBody.dark-theme,body#appBody.butter-theme{' + ptTokenBlock(3) + '--pt-link:var(--tc-link,#A3C2E3);}',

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

      /* --- sidebar thread tree --------------------------------------------- */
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
      '.pewter-thread-cards{position:relative;display:flex;flex-direction:column;padding-left:1.75rem;}',
      '.pewter-thread-cards::before{content:"";position:absolute;left:calc(1.25rem - .5px);top:.125rem;' +
        'bottom:.375rem;width:1px;background:var(--pt-bg-line);}',
      '.pewter-thread-card{display:flex;align-items:center;gap:.4375rem;width:100%;min-height:2rem;' +
        'padding:0 .625rem 0 .75rem;border-radius:.5rem;font-size:.875rem;line-height:1.25rem;font-weight:500;' +
        'transition:background-color .12s ease;}',
      '.pewter-thread-card:hover,.pewter-thread-card:focus-visible{background:var(--pt-bg-hover);}',
      '.pewter-thread-card:active,.pewter-thread-card[data-active="1"]{background:var(--pt-bg-active);}',
      '.pewter-thread-card-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;opacity:.75;}',
      '.pewter-thread-card:hover .pewter-thread-card-title,' +
        '.pewter-thread-card[data-active="1"] .pewter-thread-card-title,' +
        '.pewter-thread-card[data-unread="1"] .pewter-thread-card-title{opacity:1;}',
      '.pewter-thread-card[data-unread="1"]{font-weight:600;}',
      '.pewter-thread-dot{flex:none;width:.5rem;height:.5rem;border-radius:9999px;background:var(--pt-secondary);}',
      '.pewter-job-dot{flex:none;width:.4375rem;height:.4375rem;border-radius:9999px;background:var(--pt-success);}',
      '.pewter-job-dot[data-state="waiting"]{background:var(--pt-warning);}',
      '.pewter-job-dot[data-state="paused"]{background:transparent;box-shadow:inset 0 0 0 .09375rem var(--pt-sv-line);}',
      '.pewter-job-dot[data-state="stopped"],.pewter-job-dot[data-state="failed"]{background:var(--pt-critical);}',
      '.pewter-job-dot[data-state="done"],.pewter-job-dot[data-state="ended"]{opacity:.4;background:var(--pt-secondary);}',
      '@keyframes pt-job-pulse{0%{box-shadow:0 0 0 0 color-mix(in srgb,var(--pt-success) 55%,transparent);}' +
        '70%,100%{box-shadow:0 0 0 .3125rem color-mix(in srgb,var(--pt-success) 0%,transparent);}}',
      '@media (prefers-reduced-motion:no-preference){' +
        '.pewter-job-dot[data-state="running"]{animation:pt-job-pulse 2s ease-out infinite;}}',
      /* Quiet "VM" tag: outlined while the VM is gone, success-tinted while it is still up (and billing). */
      '.pewter-job-vm-chip{flex:none;padding:0 .25rem;border-radius:.25rem;font-size:.625rem;line-height:1rem;' +
        'font-weight:600;letter-spacing:.04em;color:var(--pt-on-bg);opacity:.55;' +
        'box-shadow:inset 0 0 0 1px var(--pt-bg-line);}',
      '.pewter-job-vm-chip[data-live="1"]{opacity:1;color:var(--pt-success);background:var(--pt-tint-success);box-shadow:none;}',
      '.pewter-thread-count{flex:none;box-sizing:border-box;min-width:1rem;text-align:center;font-size:.75rem;line-height:1rem;' +
        'font-weight:500;font-variant-numeric:tabular-nums;opacity:.6;}',
      /* Unread replies: Cinny-style filled count badge instead of a second, ambiguous dot. */
      '.pewter-thread-count[data-unread="1"]{min-width:1rem;height:1rem;line-height:1rem;padding:0 .28125rem;' +
        'border-radius:9999px;background:var(--pt-secondary);color:var(--pt-on-secondary);font-size:.6875rem;' +
        'font-weight:600;opacity:1;}',
      'div[aria-selected="true"][data-pewter-thread-active="1"]{background-color:transparent !important;}',
      'div[aria-selected="true"][data-pewter-thread-active="1"]:hover{background-color:var(--pt-bg-hover) !important;}',

      /* --- room header button & timeline root pills ------------------------- */
      '.pewter-header-threads-btn{position:relative;display:inline-flex;align-items:center;' +
        'justify-content:center;flex:none;padding:.5rem;border-radius:.5rem;line-height:1;}',
      '.pewter-header-threads-btn:hover,.pewter-header-threads-btn:focus-visible{background:var(--pt-surface-hover);}',
      '.pewter-header-threads-btn:active,.pewter-header-threads-btn[aria-pressed="true"]{background:var(--pt-surface-active);}',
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
      '.pewter-tl-outdent{margin-left:3rem;}',
      '.pt-ligand-tag{display:inline-flex;align-items:center;gap:.25rem;height:1.125rem;padding:0 .4375rem;' +
        'margin-left:.375rem;border-radius:9999px;background:var(--pt-sv);color:var(--pt-on-sv);' +
        'box-shadow:inset 0 0 0 1px var(--pt-sv-line);font-family:var(--pt-mono);font-size:.6875rem;' +
        'line-height:1.125rem;font-weight:500;vertical-align:middle;white-space:nowrap;}',
      '.pt-ligand-tag[data-compact="1"]{display:inline-flex;align-self:flex-start;margin:.125rem 0 .1875rem 0;}',

      /* --- native channel-layout thread header (`[data-pewter-topbar-slot]`) */
      '.pt-topbar-wrap{display:flex;flex-direction:column;background:var(--pt-surface);color:var(--pt-on-surface);}',
      '.pt-drawer-head{flex:none;display:flex;align-items:center;gap:.5rem;box-sizing:border-box;' +
        'height:3.375rem;padding:0 .5rem;border-bottom:1px solid var(--pt-surface-line);}',
      '.pt-head-avatar{width:2rem;height:2rem;border-radius:.5rem;background:var(--pt-sv);color:var(--pt-on-sv);}',
      '.pt-drawer-titles{flex:1;min-width:0;display:flex;flex-direction:column;}',
      '.pt-drawer-title{font-size:1rem;line-height:1.375rem;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-rename-form{display:flex;align-items:center;gap:.375rem;min-width:0;width:100%;}',
      '.pt-rename-input{flex:1 1 auto;min-width:0;height:1.75rem;box-sizing:border-box;margin:0;padding:0 .5rem;' +
        'border:0;border-radius:.375rem;background:var(--pt-bg);color:var(--pt-on-bg);font:inherit;font-size:.875rem;' +
        'font-weight:600;box-shadow:inset 0 0 0 1px var(--pt-sv-line);outline:none;}',
      '.pt-rename-input:focus{box-shadow:inset 0 0 0 1px var(--pt-primary),0 0 0 .15rem var(--pt-focus);}',
      '.pt-archived-pill{display:inline-flex;align-items:center;height:1.0625rem;padding:0 .375rem;border-radius:.25rem;' +
        'background:var(--pt-sv);color:var(--pt-on-sv);box-shadow:inset 0 0 0 1px var(--pt-sv-line);' +
        'font-size:.6875rem;line-height:1.0625rem;font-weight:600;}',
      '.pt-drawer-sub{display:flex;align-items:center;gap:.375rem;font-size:.75rem;line-height:1.125rem;opacity:.75;' +
        'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-drawer-sub:empty{display:none;}',
      '.pt-sub-room{color:inherit;font-weight:500;cursor:pointer;border:0;padding:0;margin:0;background:transparent;}',
      '.pt-sub-room:hover,.pt-sub-room:focus-visible{color:var(--pt-primary);text-decoration:underline;}',
      '.pt-drawer-actions{flex:none;display:flex;align-items:center;}',
      '.pt-icon-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;padding:.5rem;border-radius:.5rem;line-height:1;}',
      '.pt-icon-btn:hover,.pt-icon-btn:focus-visible{background:var(--pt-surface-hover);}',
      '.pt-icon-btn:active,.pt-icon-btn[aria-pressed="true"]{background:var(--pt-surface-active);}',
      '.pt-head-err{padding:.25rem 1rem;font-size:.75rem;line-height:1.125rem;color:var(--pt-critical);' +
        'border-bottom:1px solid var(--pt-surface-line);background:var(--pt-surface);}',

      /* --- `#jobs` live status & budget bar beneath thread header ----------- */
      '.pt-topbar-wrap{container-type:inline-size;}',
      '.pt-job-bar{display:flex;flex-wrap:nowrap;align-items:center;gap:.375rem;box-sizing:border-box;' +
        'min-height:2.25rem;padding:.25rem .75rem .25rem 1rem;background:var(--pt-surface);color:var(--pt-on-surface);' +
        'border-bottom:1px solid var(--pt-surface-line);font-size:.8125rem;line-height:1.125rem;}',
      '.pt-job-pill{flex:none;display:inline-flex;align-items:center;gap:.375rem;height:1.5rem;padding:0 .625rem 0 .5rem;' +
        'border-radius:9999px;font-size:.75rem;font-weight:600;white-space:nowrap;background:var(--pt-sv);' +
        'color:var(--pt-on-sv);}',
      '.pt-job-pill[data-state="waiting"]{color:var(--pt-warning);background:var(--pt-tint-warning);}',
      '.pt-job-pill[data-state="running"]{color:var(--pt-success);background:var(--pt-tint-success);}',
      '.pt-job-pill[data-state="stopped"],.pt-job-pill[data-state="failed"]{color:var(--pt-critical);' +
        'background:var(--pt-tint-critical);}',
      '.pt-job-pill[data-state="done"] .pewter-job-dot{opacity:.55;}',
      '.pt-job-vm{flex:none;display:inline-flex;align-items:center;gap:.375rem;height:1.5rem;padding:0 .5rem;' +
        'border-radius:.375rem;font-size:.75rem;font-weight:500;font-variant-numeric:tabular-nums;white-space:nowrap;' +
        'color:var(--pt-on-surface);box-shadow:inset 0 0 0 1px var(--pt-surface-line);}',
      /* Square status light = the machine (round dots are jobs). */
      '.pt-job-vm::before{content:"";flex:none;width:.375rem;height:.375rem;border-radius:.09375rem;' +
        'background:var(--pt-success);}',
      '.pt-job-vm[data-vm-state="creating"]::before,.pt-job-vm[data-vm-state="starting"]::before,' +
        '.pt-job-vm[data-vm-state="booting"]::before,.pt-job-vm[data-vm-state="cloning"]::before,' +
        '.pt-job-vm[data-vm-state="waking"]::before,.pt-job-vm[data-vm-state="restoring"]::before,' +
        '.pt-job-vm[data-vm-state="snapshotting"]::before,.pt-job-vm[data-vm-state="saving"]::before' +
        '{background:var(--pt-warning);}',
      '.pt-job-vm[data-vm-state="sleeping"],.pt-job-vm[data-vm-state="asleep"]' +
        '{color:color-mix(in srgb,var(--pt-on-surface) 80%,transparent);}',
      '.pt-job-vm[data-vm-state="sleeping"]::before,.pt-job-vm[data-vm-state="asleep"]::before' +
        '{background:transparent;box-shadow:inset 0 0 0 .09375rem var(--pt-warning);}',
      '.pt-job-vm[data-vm-state="failed"]::before,.pt-job-vm[data-vm-state="error"]::before{background:var(--pt-critical);}',
      '.pt-job-vm[data-vm-state="failed"],.pt-job-vm[data-vm-state="error"]{color:var(--pt-critical);}',
      '.pt-job-vm[data-vm-state="deleted"],.pt-job-vm[data-vm-state="reaped"],.pt-job-vm[data-vm-state="stopped"]' +
        '{color:color-mix(in srgb,var(--pt-on-surface) 68%,transparent);}',
      '.pt-job-vm[data-vm-state="deleted"]::before,.pt-job-vm[data-vm-state="reaped"]::before,' +
        '.pt-job-vm[data-vm-state="stopped"]::before{background:transparent;box-shadow:inset 0 0 0 .09375rem currentColor;}',
      '.pt-job-metrics{flex:0 1 auto;min-width:0;padding-left:.125rem;font-size:.75rem;font-variant-numeric:tabular-nums;' +
        'color:color-mix(in srgb,var(--pt-on-surface) 72%,transparent);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-job-crew-menu{position:relative;flex:none;display:inline-flex;align-items:center;}',
      '.pt-job-crew-btn{display:inline-flex;align-items:center;gap:.3125rem;height:1.5rem;padding:0 .5rem;' +
        'border:none;border-radius:.375rem;background:transparent;color:color-mix(in srgb,var(--pt-on-surface) 80%,transparent);' +
        'font:inherit;font-size:.75rem;font-weight:500;font-variant-numeric:tabular-nums;white-space:nowrap;cursor:pointer;' +
        'box-shadow:inset 0 0 0 1px var(--pt-surface-line);transition:background-color .12s ease,color .12s ease;}',
      '.pt-job-crew-btn:hover,.pt-job-crew-btn:focus-visible,.pt-job-crew-btn[aria-expanded="true"]' +
        '{background:var(--pt-surface-hover);color:var(--pt-on-surface);outline:none;}',
      '.pt-job-crew-btn .pt-ico{width:.75rem;height:.75rem;opacity:.7;transition:transform .12s ease;}',
      '.pt-job-crew-btn[aria-expanded="true"] .pt-ico{transform:rotate(180deg);}',
      '.pt-job-crew-popover{position:absolute;top:calc(100% + .3125rem);left:0;z-index:40;min-width:14.5rem;max-width:19rem;' +
        'display:flex;flex-direction:column;gap:.1875rem;padding:.375rem;border-radius:.5rem;background:var(--pt-surface);' +
        'color:var(--pt-on-surface);box-shadow:0 .375rem 1.125rem rgba(0,0,0,.24),inset 0 0 0 1px var(--pt-surface-line);}',
      '.pt-job-crew-popover[hidden]{display:none !important;}',
      /* Right-hand RoomMembers sidebar `Thread Crew` section */
      '.pt-members-crew{display:flex;flex-direction:column;gap:.25rem;padding:.5rem .75rem .625rem;' +
        'border-bottom:1px solid var(--pt-surface-line);background:var(--pt-surface);color:var(--pt-on-surface);}',
      '.pt-members-crew-head{display:flex;align-items:center;justify-content:space-between;gap:.5rem;' +
        'padding:0 .25rem .125rem;font-size:.6875rem;font-weight:700;letter-spacing:.04em;text-transform:uppercase;' +
        'color:color-mix(in srgb,var(--pt-on-surface) 64%,transparent);}',
      '.pt-members-crew-sub{font-weight:500;letter-spacing:0;text-transform:none;font-variant-numeric:tabular-nums;}',
      '.pt-members-crew-list{display:flex;flex-direction:column;gap:.125rem;}',
      '.pt-job-member-pill{display:flex;align-items:center;gap:.4375rem;width:100%;min-height:1.875rem;padding:.1875rem .4375rem;' +
        'border:none;border-radius:.375rem;background:transparent;color:var(--pt-on-surface);text-align:left;' +
        'font:inherit;font-size:.75rem;line-height:1.125rem;cursor:pointer;transition:background-color .12s ease,color .12s ease;}',
      '.pt-job-member-pill:hover,.pt-job-member-pill:focus-visible{background:var(--pt-surface-hover);color:var(--pt-primary);outline:none;}',
      '.pt-job-member-pill:disabled{opacity:.5;cursor:default;}',
      '.pt-job-member-name{flex:none;font-family:var(--pt-mono);font-size:.75rem;font-weight:600;white-space:nowrap;}',
      '.pt-job-member-meta{flex:1 1 auto;min-width:0;text-align:right;font-size:.6875rem;opacity:.68;' +
        'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-job-controls{flex:none;display:inline-flex;align-items:center;gap:.3125rem;margin-left:auto;}',
      '.pt-job-btn{display:inline-flex;align-items:center;justify-content:center;height:1.5rem;' +
        'padding:0 .5625rem;border-radius:.375rem;font-size:.75rem;line-height:1rem;font-weight:600;white-space:nowrap;' +
        'color:var(--pt-on-surface);box-shadow:inset 0 0 0 1px var(--pt-surface-line);' +
        'transition:background-color .12s ease,color .12s ease,box-shadow .12s ease;}',
      '.pt-job-btn:hover,.pt-job-btn:focus-visible{background:var(--pt-surface-hover);}',
      '.pt-job-btn:active{background:var(--pt-surface-active);}',
      '.pt-job-btn[data-danger="1"]{color:var(--pt-critical);}',
      '.pt-job-btn[data-danger="1"]:hover,.pt-job-btn[data-danger="1"]:focus-visible{background:var(--pt-tint-critical);' +
        'box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--pt-critical) 55%,transparent);}',
      '.pt-job-btn:disabled{opacity:.42;cursor:default;background:transparent;}',
      '.pt-job-select{height:1.5rem;max-width:9.25rem;padding:0 .4375rem;border:none;border-radius:.375rem;font:inherit;font-size:.75rem;' +
        'line-height:1rem;font-weight:600;color:var(--pt-on-surface);background:var(--pt-surface);cursor:pointer;' +
        'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;' +
        'box-shadow:inset 0 0 0 1px var(--pt-surface-line);transition:background-color .12s ease,box-shadow .12s ease;}',
      '.pt-job-select:hover,.pt-job-select:focus-visible{background:var(--pt-surface-hover);outline:none;}',
      '.pt-job-select:disabled{opacity:.42;cursor:default;background:transparent;}',
      /* Only wrap on genuinely narrow split/mobile viewports (<44rem). */
      '@container (max-width:44rem){.pt-job-bar{flex-wrap:wrap;}.pt-job-controls{flex-wrap:wrap;}}',

      /* --- in-thread pinned status banner beneath thread header ------------- */
      '.pt-pin-bar{display:flex;flex-direction:column;background:var(--pt-sv);color:var(--pt-on-sv);' +
        'border-bottom:1px solid var(--pt-surface-line);font-size:.8125rem;line-height:1.25rem;}',
      '.pt-pin-head{display:flex;align-items:center;gap:.5rem;box-sizing:border-box;min-height:2.25rem;' +
        'padding:.3125rem .5rem .3125rem 1rem;}',
      '.pt-pin-ico{flex:none;display:inline-flex;color:var(--pt-primary);}',
      '.pt-pin-ico .pt-ico{width:1rem;height:1rem;}',
      '.pt-pin-lead{flex:1 1 auto;min-width:0;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-pin-meta{flex:none;font-size:.75rem;opacity:.7;white-space:nowrap;}',
      '.pt-pin-bar[data-expanded="1"] .pt-pin-lead{flex:none;}',
      '.pt-pin-bar[data-expanded="1"] .pt-pin-meta{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;}',
      '.pt-pin-actions{flex:none;display:inline-flex;align-items:center;gap:.125rem;margin-left:auto;}',
      '.pt-pin-toggle,.pt-pin-unpin{flex:none;display:inline-flex;align-items:center;gap:.25rem;height:1.625rem;' +
        'padding:0 .5rem;border-radius:.375rem;font-size:.75rem;line-height:1rem;font-weight:600;' +
        'color:color-mix(in srgb,var(--pt-on-sv) 78%,transparent);transition:background-color .12s ease,color .12s ease;}',
      '.pt-pin-toggle{padding-right:.3125rem;}',
      '.pt-pin-toggle .pt-ico{width:.875rem;height:.875rem;transition:transform .15s ease;}',
      '.pt-pin-toggle[aria-expanded="true"] .pt-ico{transform:rotate(180deg);}',
      '.pt-pin-toggle:hover,.pt-pin-toggle:focus-visible{background:var(--pt-sv-hover);color:var(--pt-on-sv);}',
      '.pt-pin-unpin:hover,.pt-pin-unpin:focus-visible{background:var(--pt-tint-critical);color:var(--pt-critical);}',
      '.pt-pin-body{display:flex;flex-direction:column;gap:.5rem;max-height:11rem;overflow-y:auto;' +
        'padding:0 1rem .6875rem 2.5rem;font-size:.8125rem;line-height:1.3125rem;}',
      '.pt-pin-entry{display:flex;flex-direction:column;gap:.1875rem;padding-top:.375rem;' +
        'border-top:1px solid var(--pt-sv-line);}',
      '.pt-pin-entry:first-child{padding-top:0;border-top:0;}',
      '.pt-pin-entry-top{display:flex;align-items:center;justify-content:space-between;gap:.5rem;min-height:1.625rem;}',
      '.pt-pin-entry-who{font-size:.75rem;font-weight:600;opacity:.75;}',
      '.pt-pin-line{white-space:pre-wrap;word-break:break-word;}',
      '.pt-pin-bullet{position:relative;padding-left:.875rem;white-space:pre-wrap;word-break:break-word;}',
      '.pt-pin-bullet::before{content:"•";position:absolute;left:.125rem;opacity:.6;}',
      '.pt-pin-body code,.pt-empty code{font-family:var(--pt-mono);font-size:.92em;padding:.0625rem .3125rem;' +
        'border-radius:.25rem;background:var(--pt-surface);box-shadow:inset 0 0 0 1px var(--pt-sv-line);}',
      '.pt-empty code{white-space:nowrap;}',

      /* --- thread list & new-thread starter slots --------------------------- */
      '.pt-slot-body{flex:1;min-height:0;background:var(--pt-surface);color:var(--pt-on-surface);padding:0 0 1rem;}',
      '.pt-note{padding:1rem 1rem 0;font-size:.875rem;line-height:1.25rem;opacity:.75;}',
      '.pt-list-filters{display:flex;align-items:center;gap:.375rem;padding:.625rem 1rem .25rem;}',
      '.pt-trow-wrap{display:flex;align-items:center;gap:.25rem;margin:0 .5rem;}',
      '.pt-trow-wrap:first-child{margin-top:.5rem;}',
      '.pt-trow{display:flex;align-items:center;gap:.75rem;width:calc(100% - 1rem);margin:0 .5rem;' +
        'padding:.5rem .75rem .5rem .5rem;border-radius:.5rem;transition:background-color .12s ease;}',
      '.pt-trow-wrap .pt-trow{flex:1;min-width:0;width:auto;margin:0;}',
      '.pt-trow-action{flex:none;opacity:.55;}',
      '.pt-trow-wrap:hover .pt-trow-action,.pt-trow-action:focus-visible{opacity:1;}',
      '.pt-trow:first-child{margin-top:.5rem;}',
      '.pt-trow-wrap .pt-trow:first-child{margin-top:0;}',
      '.pt-trow:hover,.pt-trow:focus-visible{background:var(--pt-surface-hover);}',
      '.pt-trow:active{background:var(--pt-surface-active);}',
      '.pt-trow-main{flex:1;min-width:0;display:flex;flex-direction:column;}',
      '.pt-trow-title{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-trow[data-unread="1"] .pt-trow-title{font-weight:600;}',
      '.pt-trow-meta{font-size:.75rem;line-height:1.125rem;font-variant-numeric:tabular-nums;opacity:.72;' +
        'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-trow-status{flex:none;display:inline-flex;align-items:center;gap:.4375rem;height:1.5rem;padding:0 .5625rem 0 .5rem;' +
        'border-radius:9999px;font-size:.75rem;line-height:1rem;font-weight:500;white-space:nowrap;' +
        'color:color-mix(in srgb,var(--pt-on-surface) 78%,transparent);box-shadow:inset 0 0 0 1px var(--pt-surface-line);}',
      '.pt-trow-status[data-state="waiting"]{color:var(--pt-warning);background:var(--pt-tint-warning);box-shadow:none;}',
      '.pt-trow-status[data-state="running"]{color:var(--pt-success);background:var(--pt-tint-success);box-shadow:none;}',
      '.pt-trow-status[data-state="stopped"],.pt-trow-status[data-state="failed"]{color:var(--pt-critical);}',
      '.pt-empty{display:flex;flex-direction:column;gap:.375rem;margin:1rem;padding:.875rem 1rem 1rem;border-radius:.5rem;' +
        'background:var(--pt-sv);color:var(--pt-on-sv);font-size:.875rem;line-height:1.3125rem;}',
      '.pt-create-wrap{margin-top:auto;display:flex;flex-direction:column;}',
      '.pt-empty-title{font-size:.9375rem;line-height:1.375rem;font-weight:600;}',
      '.pt-text-btn{align-self:flex-start;display:inline-flex;align-items:center;height:2rem;margin-top:.375rem;' +
        'padding:0 .75rem;border-radius:.5rem;background:var(--pt-primary);color:var(--pt-on-primary);' +
        'font-size:.875rem;line-height:1.125rem;font-weight:500;}',
      '.pt-text-btn:hover,.pt-text-btn:focus-visible{background:var(--pt-primary-hover);}',

      /* --- `#jobs` new-job form: one card, label column + control column ---- */
      '.pt-job-form{gap:0;}',
      '.pt-form-head{display:flex;flex-direction:column;margin-bottom:.75rem;}',
      '.pt-form-sub{font-size:.8125rem;line-height:1.25rem;opacity:.72;}',
      '.pt-form-row{display:grid;grid-template-columns:4.25rem minmax(0,1fr);column-gap:.75rem;align-items:start;' +
        'padding:.4375rem 0;}',
      '.pt-form-row+.pt-form-row{border-top:1px solid color-mix(in srgb,var(--pt-sv-line) 55%,transparent);}',
      '.pt-form-row:last-child{padding-bottom:0;}',
      '.pt-form-label{font-size:.75rem;line-height:1.75rem;font-weight:500;opacity:.68;white-space:nowrap;}',
      '.pt-form-ctl{display:flex;flex-wrap:wrap;align-items:center;gap:.375rem .625rem;min-width:0;min-height:1.75rem;}',
      '.pt-form-hint{flex:1 1 11rem;min-width:0;font-size:.75rem;line-height:1.125rem;opacity:.68;}',
      '.pt-form-hint[data-pt-backend-lock-hint]{flex-basis:100%;}',
      '.pt-form-value{font-size:.8125rem;line-height:1.75rem;}',
      '.pt-starter-chips{display:flex;flex-wrap:wrap;gap:.375rem;}',
      '.pt-starter-chip{display:inline-flex;align-items:center;gap:.4375rem;height:1.75rem;padding:0 .6875rem;' +
        'border-radius:.4375rem;font-size:.8125rem;line-height:1rem;font-weight:500;white-space:nowrap;' +
        'background:var(--pt-surface);color:color-mix(in srgb,var(--pt-on-surface) 88%,transparent);' +
        'box-shadow:inset 0 0 0 1px var(--pt-sv-line);' +
        'transition:background-color .12s ease,color .12s ease,box-shadow .12s ease;}',
      '.pt-starter-chip:hover,.pt-starter-chip:focus-visible{background:var(--pt-surface-hover);color:var(--pt-on-surface);}',
      '.pt-starter-chip:active{background:var(--pt-surface-active);}',
      '.pt-starter-chip[aria-pressed="true"]{background:var(--pt-primary);color:var(--pt-on-primary);box-shadow:none;}',
      '.pt-starter-chip[aria-pressed="true"]:hover,.pt-starter-chip[aria-pressed="true"]:focus-visible' +
        '{background:var(--pt-primary-hover);}',
      '.pt-starter-chip[aria-pressed="true"] .pt-chip-sub{opacity:.72;}',
      '.pt-starter-chip:disabled{opacity:.4;cursor:not-allowed;background:transparent;}',
      '.pt-form-select{height:1.75rem;max-width:18rem;padding:0 .625rem;border:none;border-radius:.4375rem;' +
        'font:inherit;font-size:.8125rem;line-height:1rem;font-weight:500;color:var(--pt-on-surface);' +
        'background:var(--pt-surface);cursor:pointer;box-shadow:inset 0 0 0 1px var(--pt-sv-line);' +
        'transition:background-color .12s ease,box-shadow .12s ease;}',
      '.pt-form-select:hover,.pt-form-select:focus-visible{background:var(--pt-surface-hover);outline:none;}',
      '.pt-form-select:disabled{opacity:.4;cursor:not-allowed;background:transparent;}',
      '.pt-chip-sub{font-weight:400;opacity:.66;}',
      '.pt-proj-chip{font-family:var(--pt-mono);font-size:.78125rem;color:var(--pt-primary);}',
      '.pt-proj-chip .pt-chip-sub{color:var(--pt-on-surface);}',
      '.pt-folder-active{display:inline-flex;align-items:center;height:1.75rem;padding:0 .5rem;border-radius:.4375rem;' +
        'background:var(--pt-tint-primary);color:var(--pt-primary);font-family:var(--pt-mono);font-size:.78125rem;' +
        'max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}',
      '.pt-folder-browser{flex:1 1 100%;display:flex;flex-direction:column;gap:.5rem;max-width:32rem;margin-top:.125rem;}',
      '.pt-folder-input-row{display:flex;align-items:center;gap:.375rem;}',
      '.pt-folder-field{flex:1;min-width:0;display:flex;align-items:center;height:1.75rem;border-radius:.4375rem;' +
        'background:var(--pt-bg);box-shadow:inset 0 0 0 1px var(--pt-sv-line);font-family:var(--pt-mono);font-size:.78125rem;}',
      '.pt-folder-field:focus-within{box-shadow:inset 0 0 0 1px var(--pt-primary),0 0 0 .1875rem var(--pt-focus);}',
      '.pt-folder-prefix{flex:none;padding-left:.5625rem;opacity:.6;user-select:none;}',
      '.pt-folder-input{flex:1;min-width:0;height:100%;box-sizing:border-box;margin:0;padding:0 .5625rem 0 .0625rem;border:0;outline:0;' +
        'background:transparent;color:var(--pt-on-bg);font:inherit;}',
      '.pt-folder-input::placeholder{color:inherit;opacity:.45;}',
      '.pt-folder-dirs{display:flex;flex-wrap:wrap;gap:.3125rem;max-height:7.5rem;overflow-y:auto;}',
      '.pt-folder-dirs .pt-starter-chip{height:1.625rem;padding:0 .5625rem;font-family:var(--pt-mono);font-size:.75rem;' +
        'font-weight:400;}',
      '.pt-folder-err{font-size:.75rem;line-height:1.125rem;opacity:.75;}',
      '@media (max-width:34rem){.pt-form-row{grid-template-columns:minmax(0,1fr);}' +
        '.pt-form-label{line-height:1.25rem;margin-bottom:.1875rem;}.pt-empty{margin:.75rem;}}',
    ].join('');
    (document.head || document.documentElement).appendChild(st);
  }

  /* Glyphs from Cinny's own `folds` 24px icon set. */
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
  var ICON_EDIT =
    '<path d="M16.2929 3.29289C16.6834 2.90237 17.3166 2.90237 17.7071 3.29289L20.7071 6.29289C21.0976 6.68342 21.0976 7.31658 20.7071 7.70711L9.41421 19H5V14.5858L16.2929 3.29289ZM17 5.41421L6.5 15.9142V17.5H8.08579L18.5858 7L17 5.41421Z" fill="currentColor"/>';
  var ICON_ARCHIVE =
    '<path fill-rule="evenodd" clip-rule="evenodd" d="M3 4H21V8.5H19.5V19C19.5 20.1046 18.6046 21 17.5 21H6.5C5.39543 21 4.5 20.1046 4.5 19V8.5H3V4ZM4.5 5.5V7H19.5V5.5H4.5ZM6 8.5V19C6 19.2761 6.22386 19.5 6.5 19.5H17.5C17.7761 19.5 18 19.2761 18 19V8.5H6ZM9.5 11.5H14.5V13H9.5V11.5Z" fill="currentColor"/>';
  var ICON_UNARCHIVE =
    '<path fill-rule="evenodd" clip-rule="evenodd" d="M3 4H21V8.5H19.5V19C19.5 20.1046 18.6046 21 17.5 21H6.5C5.39543 21 4.5 20.1046 4.5 19V8.5H3V4ZM4.5 5.5V7H19.5V5.5H4.5ZM6 8.5V19C6 19.2761 6.22386 19.5 6.5 19.5H17.5C17.7761 19.5 18 19.2761 18 19V8.5H6ZM12 10.2929L15.3536 13.6464L14.2929 14.7071L12.75 13.1642V17H11.25V13.1642L9.70711 14.7071L8.64645 13.6464L12 10.2929Z" fill="currentColor"/>';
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

  function ptIcon(paths, sizeClass) {
    return (
      '<svg class="pt-ico' +
      (sizeClass ? ' ' + sizeClass : '') +
      '" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">' +
      paths +
      '</svg>'
    );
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

  function normalizeThreadMeta(content) {
    if (!content || typeof content !== 'object') return null;
    var title =
      typeof content.title === 'string'
        ? content.title.replace(/\s+/g, ' ').trim().slice(0, 160)
        : '';
    var archived = content.archived === true;
    var updatedAt =
      typeof content.updated_at === 'number' && isFinite(content.updated_at)
        ? Math.floor(content.updated_at)
        : 0;
    if (!title && !archived && !updatedAt) return null;
    return { title: title, archived: archived, updated_at: updatedAt };
  }

  function rememberThreadMeta(roomId, rootId, content) {
    if (!roomId || !rootId || rootId.charAt(0) !== '$') return;
    var m = roomThreadMetaCache.get(roomId);
    if (!m) {
      m = new Map();
      roomThreadMetaCache.set(roomId, m);
    }
    var norm = normalizeThreadMeta(content);
    if (norm) {
      m.set(rootId, norm);
    } else {
      m.delete(rootId);
    }
  }

  function getThreadMeta(roomId, rootId) {
    if (!roomId || !rootId) return null;
    var rm = roomThreadMetaCache.get(roomId);
    var cachedMeta = (rm && rm.get(rootId)) || null;
    var sdkMeta = null;
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room && room.currentState && typeof room.currentState.getStateEvents === 'function') {
      var stEv = room.currentState.getStateEvents(THREAD_META_STATE_TYPE, rootId);
      var stContent =
        stEv && (typeof stEv.getContent === 'function' ? stEv.getContent() : stEv.content);
      sdkMeta = normalizeThreadMeta(stContent);
    }
    if (cachedMeta && sdkMeta) {
      return Number(cachedMeta.updated_at || 0) >= Number(sdkMeta.updated_at || 0)
        ? cachedMeta
        : sdkMeta;
    }
    return cachedMeta || sdkMeta || null;
  }

  function knownThreadMetaRootIds(roomId) {
    if (!roomId) return [];
    var ids = [];
    var seen = new Set();
    var rm = roomThreadMetaCache.get(roomId);
    if (rm) {
      rm.forEach(function (val, key) {
        if (val && (val.title || val.archived) && !seen.has(key)) {
          seen.add(key);
          ids.push(key);
        }
      });
    }
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room && room.currentState && typeof room.currentState.getStateEvents === 'function') {
      var stList = room.currentState.getStateEvents(THREAD_META_STATE_TYPE);
      if (Array.isArray(stList)) {
        for (var i = 0; i < stList.length; i += 1) {
          var stEv = stList[i];
          var sk = stEv && (typeof stEv.getStateKey === 'function' ? stEv.getStateKey() : stEv.state_key);
          var norm = normalizeThreadMeta(
            stEv && (typeof stEv.getContent === 'function' ? stEv.getContent() : stEv.content)
          );
          if (typeof sk === 'string' && sk.charAt(0) === '$' && norm && (norm.title || norm.archived) && !seen.has(sk)) {
            seen.add(sk);
            ids.push(sk);
          }
        }
      }
    }
    return ids;
  }

  function putThreadMeta(roomId, rootId, patch) {
    if (!roomId || !rootId || rootId.charAt(0) !== '$') {
      return Promise.reject(new Error('Missing thread root id'));
    }
    var cur = getThreadMeta(roomId, rootId) || { title: '', archived: false, updated_at: 0 };
    var nextTitle =
      patch && Object.prototype.hasOwnProperty.call(patch, 'title')
        ? String(patch.title || '').replace(/\s+/g, ' ').trim().slice(0, 160)
        : cur.title;
    var nextArchived =
      patch && Object.prototype.hasOwnProperty.call(patch, 'archived')
        ? Boolean(patch.archived)
        : Boolean(cur.archived);
    var nowSec = Math.floor(Date.now() / 1000);
    var nextUpdated = Math.max(nowSec, Math.floor(Number(cur.updated_at || 0)) + 1);
    // Matrix canonical JSON strictly forbids floats: integers, booleans, and strings only.
    var payload = { updated_at: nextUpdated };
    if (nextTitle) payload.title = nextTitle;
    if (nextArchived) payload.archived = true;
    rememberThreadMeta(roomId, rootId, payload);
    var rec = roomThreadsCache.get(roomId);
    if (rec && Array.isArray(rec.items)) {
      for (var i = 0; i < rec.items.length; i += 1) {
        if (rec.items[i].rootId === rootId) {
          var autoT = rec.items[i].autoTitle || extractThreadTitle(rec.items[i].rootEvent);
          rec.items[i].customTitle = nextTitle;
          rec.items[i].title = nextTitle || autoT;
          rec.items[i].archived = nextArchived;
          break;
        }
      }
    }
    threadUiState.metaBusy = true;
    renderMountedThreadSlots(true);
    scheduleThreadsUiSync();
    return mxFetchJson(
      '/_matrix/client/v3/rooms/' +
        encodeURIComponent(roomId) +
        '/state/' +
        encodeURIComponent(THREAD_META_STATE_TYPE) +
        '/' +
        encodeURIComponent(rootId),
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    )
      .then(function () {
        threadUiState.metaBusy = false;
        threadUiState.error = '';
        invalidateRoomThreads(roomId, true);
      })
      .catch(function (err) {
        threadUiState.metaBusy = false;
        threadUiState.error =
          err && err.status === 403
            ? 'Moderator permission required to rename or archive threads.'
            : (err && err.message) || 'Could not update thread metadata.';
        renderMountedThreadSlots(true);
        throw err;
      });
  }

  function rememberJobState(roomId, rootId, content) {
    if (!roomId || !rootId || rootId.charAt(0) !== '$') return;
    var m = roomJobsCache.get(roomId);
    if (!m) {
      m = new Map();
      roomJobsCache.set(roomId, m);
    }
    if (content && typeof content === 'object' && Object.keys(content).length > 0) {
      m.set(rootId, content);
      roomJobsOptimistic.delete(roomId + '|' + rootId);
    } else {
      m.delete(rootId);
    }
  }

  function getJobStateForThread(roomId, rootId) {
    if (!roomId || !rootId) return null;
    var base = null;
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room && room.currentState && typeof room.currentState.getStateEvents === 'function') {
      var stEv = room.currentState.getStateEvents(JOB_STATE_TYPE, rootId);
      var stSender = stEv && (typeof stEv.getSender === 'function' ? stEv.getSender() : stEv.sender);
      var stContent =
        stEv && (!stSender || isLigandMemberId(stSender)) && typeof stEv.getContent === 'function'
          ? stEv.getContent()
          : null;
      if (stContent && typeof stContent === 'object' && Object.keys(stContent).length > 0) {
        base = stContent;
      }
    }
    if (!base) {
      var rm = roomJobsCache.get(roomId);
      base = (rm && rm.get(rootId)) || null;
    }
    if (!base) return null;
    var opt = roomJobsOptimistic.get(roomId + '|' + rootId);
    if (opt && opt.expiresAt > Date.now()) {
      return Object.assign({}, base, opt.patch);
    }
    if (opt) roomJobsOptimistic.delete(roomId + '|' + rootId);
    return base;
  }

  function normalizedJobUiState(job) {
    if (!job || typeof job !== 'object') return '';
    var s = String(job.state || '').toLowerCase();
    if (s === 'paused') return 'paused';
    if (s === 'stopped' || s === 'interrupted') return 'stopped';
    if (s === 'failed' || s === 'error') return 'failed';
    if (s === 'ended' || s === 'done' || s === 'completed') return 'done';
    var isSwarm = typeof job.swarm_id === 'string' && job.swarm_id.indexOf('swm_') === 0;
    if (
      !isSwarm &&
      Array.isArray(job.members) &&
      job.members.some(function (m) {
        return m && (m.state === 'working' || m.state === 'running');
      })
    ) {
      return 'running';
    }
    if (job.waiting_for_human === true || s === 'waiting') return 'waiting';
    if (s === 'running' || s === 'working') return 'running';
    return s || 'running';
  }

  function isLigandMemberId(uid) {
    return typeof uid === 'string' && /^@ligand(?:-[^:]+)?:/i.test(uid);
  }

  function isJobAccountId(uid) {
    return typeof uid === 'string' && /^@job-[a-z0-9._=-]+:/i.test(uid);
  }

  function isLigandOrJobSenderId(uid) {
    return isLigandMemberId(uid) || isJobAccountId(uid);
  }

  function isJobsAliasOrName(s) {
    if (!s || typeof s !== 'string') return false;
    return /(?:^|#)(?:[\w.-]+-)?jobs(?::|$)/i.test(s.trim());
  }

  function isJobsRoom(roomId) {
    var meta = roomIdToMeta.get(roomId);
    var al = (meta && meta.alias) || '';
    var nm = (meta && meta.name) || '';
    if (isJobsAliasOrName(al) || isJobsAliasOrName(nm)) return true;
    var cachedMembers = roomMembersCache.get(roomId);
    if (cachedMembers) {
      var mIter = cachedMembers.keys();
      for (var step = mIter.next(); !step.done; step = mIter.next()) {
        if (isLigandMemberId(step.value)) return true;
      }
    } else if (roomId && !roomMembersLoaded.has(roomId) && !roomMembersInflight.has(roomId)) {
      ensureRoomMembers(roomId).then(function () {
        renderMountedThreadSlots(false);
      });
    }
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room) {
      var canon = typeof room.getCanonicalAlias === 'function' ? room.getCanonicalAlias() || '' : '';
      if (isJobsAliasOrName(canon) || isJobsAliasOrName(String(room.name || ''))) return true;
      if (typeof room.getJoinedMembers === 'function') {
        var jms = room.getJoinedMembers() || [];
        for (var i = 0; i < jms.length; i += 1) {
          var uid = jms[i] && (jms[i].userId || jms[i].user_id);
          if (isLigandMemberId(uid)) return true;
        }
      }
    }
    return false;
  }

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

  function mxUserColorVar(uid) {
    var s = String(uid || '');
    var h = 0;
    for (var i = 0; i < s.length; i += 1) {
      h = (h << 5) - h + s.charCodeAt(i);
      h |= 0;
    }
    return 'var(--mx-uc-' + ((Math.abs(h) % 8) + 1) + ')';
  }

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
      avatarBlobByUrl.delete(httpUrl);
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
    if (!ev) return { content: {}, edited: false };
    if (typeof ev.getContent === 'function') {
      return { content: ev.getContent() || {}, edited: !!(ev.replacingEvent && ev.replacingEvent()) };
    }
    var c = ev.content || {};
    var repl =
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
    // Job threads all start with `@ligand:<project> [backend]`; drop that boilerplate so the
    // narrow sidebar card shows what the job is about instead of ten identical prefixes.
    var sansMention = firstLine.replace(
      /^@ligand(?:-[\w.-]+)?:[A-Za-z0-9][\w.-]{0,63}(?:[ \t]+(?:cc|claude-code|agy|antigravity|native)(?=$|[\s.,:;!?]))?[\s,:;—–-]*/i,
      ''
    );
    if (sansMention) firstLine = sansMention;
    // Link-first threads: the scheme is noise in a 42-character title.
    firstLine = firstLine.replace(/^https?:\/\/(?:www\.)?(?=\S)/i, '');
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

  function knownJobRootIds(roomId) {
    if (!roomId) return [];
    var ids = [];
    var seen = new Set();
    var rm = roomJobsCache.get(roomId);
    if (rm) {
      rm.forEach(function (val, key) {
        if (
          typeof key === 'string' &&
          key.charAt(0) === '$' &&
          val &&
          typeof val === 'object' &&
          Object.keys(val).length > 0 &&
          !seen.has(key)
        ) {
          seen.add(key);
          ids.push(key);
        }
      });
    }
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room && room.currentState && typeof room.currentState.getStateEvents === 'function') {
      var stList = room.currentState.getStateEvents(JOB_STATE_TYPE);
      if (Array.isArray(stList)) {
        for (var i = 0; i < stList.length; i += 1) {
          var stEv = stList[i];
          var sk = stEv && (typeof stEv.getStateKey === 'function' ? stEv.getStateKey() : stEv.state_key);
          var stSender = stEv && (typeof stEv.getSender === 'function' ? stEv.getSender() : stEv.sender);
          var stContent =
            stEv &&
            (!stSender || isLigandMemberId(stSender)) &&
            (typeof stEv.getContent === 'function' ? stEv.getContent() : stEv.content);
          if (
            typeof sk === 'string' &&
            sk.charAt(0) === '$' &&
            stContent &&
            typeof stContent === 'object' &&
            Object.keys(stContent).length > 0 &&
            !seen.has(sk)
          ) {
            seen.add(sk);
            ids.push(sk);
          }
        }
      }
    }
    return ids;
  }

  function jobSortTier(roomId, item) {
    var job = getJobStateForThread(roomId, item.rootId);
    if (job) {
      var ui = normalizedJobUiState(job);
      if (ui === 'running') return 2;
      if (ui === 'done') return 0;
      return 1; // waiting, paused, stopped, failed
    }
    if (item && item.rootTs && Date.now() - item.rootTs < 120000) {
      return 2;
    }
    return 0;
  }

  function sortRoomThreadItems(roomId, list) {
    var inJobs = isJobsRoom(roomId);
    return list.slice().sort(function (a, b) {
      if (inJobs) {
        var ta = jobSortTier(roomId, a);
        var tb = jobSortTier(roomId, b);
        if (ta !== tb) return tb - ta;
      }
      var aActive = inJobs || a.hasJob || a.count > 0;
      var bActive = inJobs || b.hasJob || b.count > 0;
      if (aActive !== bActive) return aActive ? -1 : 1;
      if (b.latestTs !== a.latestTs) return b.latestTs - a.latestTs;
      if (a.pinned && b.pinned && a.pinOrder !== b.pinOrder) {
        return a.pinOrder - b.pinOrder;
      }
      return b.rootTs - a.rootTs;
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

    var roomStateP =
      !roomStateSynced.has(roomId)
        ? mxFetchJson('/_matrix/client/v3/rooms/' + encodeURIComponent(roomId) + '/state')
            .then(function (arr) {
              if (Array.isArray(arr)) {
                roomStateSynced.add(roomId);
                for (var sIdx = 0; sIdx < arr.length; sIdx += 1) {
                  var sev = arr[sIdx];
                  if (!sev || typeof sev.state_key !== 'string' || sev.state_key.charAt(0) !== '$') {
                    continue;
                  }
                  if (sev.type === THREAD_META_STATE_TYPE) {
                    rememberThreadMeta(roomId, sev.state_key, sev.content || null);
                  } else if (sev.type === THREAD_PINS_STATE_TYPE) {
                    rememberThreadPinIds(roomId, sev.state_key, sev.content || null);
                  } else if (
                    sev.type === JOB_STATE_TYPE &&
                    (!sev.sender || isLigandMemberId(sev.sender))
                  ) {
                    rememberJobState(roomId, sev.state_key, sev.content || null);
                  }
                }
              }
              return null;
            })
            .catch(function () {
              return null;
            })
        : Promise.resolve(null);

    var p = Promise.all([threadsP, pinsP, roomStateP])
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

        var extraRootIds = pinnedIds.slice();
        var jobRootIds = knownJobRootIds(roomId);
        for (var kIdx = 0; kIdx < jobRootIds.length; kIdx += 1) {
          if (extraRootIds.indexOf(jobRootIds[kIdx]) === -1) {
            extraRootIds.push(jobRootIds[kIdx]);
          }
        }
        var metaRootIds = knownThreadMetaRootIds(roomId);
        for (var mIdx = 0; mIdx < metaRootIds.length; mIdx += 1) {
          if (extraRootIds.indexOf(metaRootIds[mIdx]) === -1) {
            extraRootIds.push(metaRootIds[mIdx]);
          }
        }
        var missingPins = extraRootIds.filter(function (eid) {
          return !byId.has(eid);
        });

        return Promise.all(
          missingPins.map(function (eid) {
            return fetchSingleEventCached(roomId, eid);
          })
        ).then(function (pinEvents) {
          var threadPinsByRoot = new Map();
          var prevReplyMap = cached ? cached.replyToRoot : new Map();
          var replyToRoot = new Map(prevReplyMap);

          for (var j = 0; j < pinEvents.length; j += 1) {
            var pev = pinEvents[j];
            if (!pev || !pev.event_id) continue;
            if (pev.type !== 'm.room.message') continue;
            if (pev.unsigned && pev.unsigned.redacted_because) continue;
            var pRel = pev.content && pev.content['m.relates_to'];
            if (pRel && pRel.rel_type === 'm.thread' && pRel.event_id) {
              var pRootId = pRel.event_id;
              var bucket = threadPinsByRoot.get(pRootId);
              if (!bucket) {
                bucket = [];
                threadPinsByRoot.set(pRootId, bucket);
              }
              bucket.push(pev);
              replyToRoot.set(pev.event_id, pRootId);
              continue;
            }
            byId.set(pev.event_id, pev);
          }

          threadPinsByRoot.forEach(function (arr) {
            arr.sort(function (a, b) {
              var ia = pinnedIds.indexOf(a.event_id);
              var ib = pinnedIds.indexOf(b.event_id);
              if (ia !== ib) return ib - ia;
              return Number(b.origin_server_ts || 0) - Number(a.origin_server_ts || 0);
            });
          });

          var seenMap = loadSeenMap();
          var seedInitialSeen = Object.keys(seenMap).length === 0;
          var items = [];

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
            var jobSt = getJobStateForThread(roomId, eid);
            var jobTs = jobSt ? Number(jobSt.updated_at || jobSt.started_at || 0) * 1000 : 0;
            var latestTs = Math.max(
              Number((latestEv && latestEv.origin_server_ts) || rootEv.origin_server_ts || 0),
              jobTs
            );
            var latestSender = (latestEv && latestEv.sender) || rootEv.sender || '';
            if (seedInitialSeen && latestTs > 0) {
              seenMap[eid] = latestTs;
            }
            var tMeta = getThreadMeta(roomId, eid);
            var autoTitle = extractThreadTitle(rootEv);
            var customTitle = (tMeta && tMeta.title) || '';
            items.push({
              rootId: eid,
              roomId: roomId,
              title: customTitle || autoTitle,
              autoTitle: autoTitle,
              customTitle: customTitle,
              archived: Boolean(tMeta && tMeta.archived),
              count: count,
              hasJob: Boolean(jobSt),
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

          items = sortRoomThreadItems(roomId, items);

          var record = {
            items: items,
            pinnedSet: pinnedSet,
            pinnedIds: pinnedIds,
            threadPinsByRoot: threadPinsByRoot,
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
    if (!refreshNow) {
      roomThreadsInflight.delete(roomId);
      return;
    }
    // One forced refresh per room at a time: a busy thread dirties its room on every sync tick, and overlapping
    // refetches could finish out of order (an older answer overwriting a newer one). Run one more when this ends.
    if (roomThreadsRefreshing.has(roomId)) {
      roomThreadsRefreshing.set(roomId, true);
      return;
    }
    roomThreadsInflight.delete(roomId);
    roomThreadsRefreshing.set(roomId, false);
    fetchRoomThreads(roomId, true).then(
      function () {
        var again = roomThreadsRefreshing.get(roomId);
        roomThreadsRefreshing.delete(roomId);
        renderMountedThreadSlots(true);
        scheduleThreadsUiSync();
        if (again) invalidateRoomThreads(roomId, true);
      },
      function () {
        roomThreadsRefreshing.delete(roomId);
      }
    );
  }

  function ingestSyncForThreads(data) {
    if (!data || !data.rooms || !data.rooms.join) return;
    var join = data.rooms.join;
    var roomIds = Object.keys(join);
    var dirtyRooms = [];
    var jobsTouched = false;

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
        } else if (
          ev.type === THREAD_META_STATE_TYPE &&
          typeof ev.state_key === 'string' &&
          ev.state_key.charAt(0) === '$'
        ) {
          rememberThreadMeta(rid, ev.state_key, ev.content || null);
          roomDirty = true;
        } else if (
          ev.type === THREAD_PINS_STATE_TYPE &&
          typeof ev.state_key === 'string' &&
          ev.state_key.charAt(0) === '$'
        ) {
          rememberThreadPinIds(rid, ev.state_key, ev.content || null);
          jobsTouched = true;
          roomDirty = true;
        } else if (
          ev.type === JOB_STATE_TYPE &&
          typeof ev.state_key === 'string' &&
          ev.state_key.charAt(0) === '$' &&
          (!ev.sender || isLigandMemberId(ev.sender))
        ) {
          rememberJobState(rid, ev.state_key, ev.content || null);
          jobsTouched = true;
          roomDirty = true;
        } else if (ev.type === 'm.room.message' && ev.content) {
          if (ev.event_id && ev.content['net.intentiondense.ligand'] && (!ev.sender || isLigandOrJobSenderId(ev.sender))) {
            eventByIdCache.set(rid + '|' + ev.event_id, ev);
          }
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
        }
      }

      if (roomDirty) dirtyRooms.push(rid);
    }

    if (jobsTouched) {
      renderMountedThreadSlots(true);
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
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room && room.name) return '#' + String(room.name).replace(/^#/, '');
    return roomId;
  }

  function replyCountLabel(n) {
    return n === 1 ? '1 reply' : n + ' replies';
  }

  /* ---- Native `matrix-js-sdk` Thread bindings (`window.__pewter*`) --------- */

  function ensureSdkThread(room, rootId) {
    if (!room || !rootId || typeof room.getThread !== 'function') return null;
    var th = room.getThread(rootId);
    if (!th && typeof room.createThread === 'function') {
      var rootEv = typeof room.findEventById === 'function' ? room.findEventById(rootId) : undefined;
      if (!rootEv) {
        var raw = eventByIdCache.get(room.roomId + '|' + rootId);
        var cli = window.__pewterMatrixClient || room.client;
        if (raw && cli && typeof cli.getEventMapper === 'function') {
          try {
            rootEv = cli.getEventMapper()(raw);
          } catch (_e) {}
        }
      }
      th = room.createThread(rootId, rootEv || undefined, [], false);
    }
    if (th && !th.__pewterBound && typeof th.on === 'function') {
      th.__pewterBound = true;
      var onThUpdate = function () {
        if (
          threadUiState.open &&
          threadUiState.mode === 'thread' &&
          threadUiState.roomId === room.roomId &&
          threadUiState.rootId === rootId
        ) {
          markThreadSeen(rootId, Date.now());
          renderMountedThreadSlots(true);
        }
      };
      th.on('Thread.update', onThUpdate);
      th.on('Thread.newReply', onThUpdate);
    }
    if (th && typeof th.updateThreadMetadata === 'function') {
      if (th.initalEventFetchProm && typeof th.initalEventFetchProm.catch === 'function' && !th.__pewterPromGuarded) {
        th.__pewterPromGuarded = true;
        th.initalEventFetchProm.catch(function () {
          th.initalEventFetchProm = undefined;
          th.__pewterPromGuarded = false;
        });
      }
      if (
        th.initialEventsFetched &&
        !th.initalEventFetchProm &&
        Array.isArray(th.events) &&
        th.events.length === 0
      ) {
        th.initialEventsFetched = false;
        if (!th.replayEvents) th.replayEvents = [];
      }
      if (!th.initialEventsFetched && !th.initalEventFetchProm) {
        try {
          th.updateThreadMetadata();
        } catch (_e2) {}
      }
    }
    return th;
  }

  window.__pewterViewMode = function (roomId) {
    if (!threadUiState.open || !roomId || threadUiState.roomId !== roomId) return '';
    return threadUiState.mode || 'thread';
  };

  window.__pewterActiveRootId = function (roomId) {
    if (
      !threadUiState.open ||
      threadUiState.mode !== 'thread' ||
      !threadUiState.rootId ||
      (roomId && threadUiState.roomId !== roomId)
    ) {
      return null;
    }
    return threadUiState.rootId;
  };

  window.__pewterDraftKey = function (roomId) {
    if (!roomId || !threadUiState.open || threadUiState.roomId !== roomId) return roomId;
    if (threadUiState.mode === 'thread' && threadUiState.rootId) {
      return roomId + '::' + threadUiState.rootId;
    }
    if (threadUiState.mode === 'create') {
      return roomId + '::create';
    }
    return roomId;
  };

  window.__pewterActiveThread = function (room) {
    if (!room || !window.__pewterActiveRootId(room.roomId)) return null;
    return ensureSdkThread(room, threadUiState.rootId);
  };

  window.__pewterActiveTS = function (room) {
    var th = window.__pewterActiveThread(room);
    return (th && th.timelineSet) || null;
  };

  window.__pewterInThread = function (ev) {
    if (!threadUiState.open || threadUiState.mode !== 'thread' || !threadUiState.rootId || !ev) {
      return false;
    }
    var evRoom = typeof ev.getRoomId === 'function' ? ev.getRoomId() : ev.room_id;
    if (evRoom && threadUiState.roomId && evRoom !== threadUiState.roomId) return false;
    if (ev.threadRootId === threadUiState.rootId) return true;
    var rel = typeof ev.getRelation === 'function' ? ev.getRelation() : null;
    return !!(rel && rel.rel_type === 'm.thread' && rel.event_id === threadUiState.rootId);
  };

  function cleanClientRelFolder(raw) {
    var s = String(raw || '').trim().replace(/^~\/+/, '').replace(/^\/+|\/+$/g, '');
    if (!s || s.length > 512 || /[\x00-\x1f\x7f\\]/.test(s)) return '';
    var parts = s.split('/');
    for (var i = 0; i < parts.length; i += 1) {
      if (!parts[i] || parts[i] === '.' || parts[i] === '..') return '';
    }
    return s;
  }

  function loadJobsProjectsForRoom(roomId) {
    if (!roomId || roomProjectsCache.has(roomId)) return;
    var tok = storedAccessToken();
    if (!tok) return;
    roomProjectsCache.set(roomId, {
      projects: [{ name: 'ligand', folder: '~/src/ligand' }],
      backends: null,
      vmSizes: null,
      canPickFolder: true,
      loaded: false,
    });
    (origFetch || window.fetch)
      .call(window, '/_pewter/jobs/projects?room_id=' + encodeURIComponent(roomId), {
        method: 'GET',
        headers: { Authorization: 'Bearer ' + tok },
      })
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (d) {
        if (!d || typeof d !== 'object') return;
        var list = Array.isArray(d.projects) && d.projects.length ? d.projects : [{ name: 'ligand', folder: '~/src/ligand' }];
        roomProjectsCache.set(roomId, {
          projects: list,
          backends: Array.isArray(d.backends) ? d.backends : null,
          vmSizes: Array.isArray(d.vm_sizes) ? d.vm_sizes : null,
          canPickFolder: d.can_pick_folder !== false,
          loaded: true,
        });
        renderMountedThreadSlots(true);
      })
      .catch(function () {});
  }

  function resolveVmSizeOptions(projInfo) {
    var raw =
      projInfo && Array.isArray(projInfo.vmSizes) && projInfo.vmSizes.length > 0
        ? projInfo.vmSizes
        : FALLBACK_VM_SIZES;
    var items = [];
    var defaultId = '';
    for (var i = 0; i < raw.length; i += 1) {
      var s = raw[i];
      if (!s || typeof s.id !== 'string' || !s.id.trim()) continue;
      var id = s.id.trim();
      var cpus = typeof s.cpus === 'number' && s.cpus > 0 ? s.cpus : null;
      var ram = typeof s.ram_gb === 'number' && s.ram_gb > 0 ? s.ram_gb : null;
      var disk = typeof s.disk_gb === 'number' && s.disk_gb > 0 ? s.disk_gb : null;
      var rate = s.eur_hour !== undefined && s.eur_hour !== null ? Number(s.eur_hour) : NaN;
      var specBits = [];
      if (cpus !== null) specBits.push(cpus + ' vCPU');
      if (ram !== null) specBits.push(ram + ' GB');
      var tipBits = [id];
      if (cpus !== null) tipBits.push(cpus + ' vCPUs');
      if (ram !== null) tipBits.push(ram + ' GB RAM');
      if (disk !== null) tipBits.push(disk + ' GB SSD');
      if (!isNaN(rate) && rate > 0) {
        var centsPerHr = rate * 100;
        tipBits.push((centsPerHr < 10 ? centsPerHr.toFixed(1).replace(/\.0$/, '') : Math.round(centsPerHr)) + '¢/hr');
      }
      if (s.default === true && !defaultId) defaultId = id;
      items.push({
        id: id,
        sub: specBits.join(' · '),
        tooltip: tipBits.join(' · '),
        isDefault: s.default === true,
      });
    }
    if (!defaultId && items[0]) defaultId = items[0].id;
    return { items: items, defaultId: defaultId };
  }

  function resolveBackendModelOptions(projInfo, selectedBackend) {
    var p0 =
      projInfo && Array.isArray(projInfo.projects) && projInfo.projects[0] && typeof projInfo.projects[0] === 'object'
        ? projInfo.projects[0]
        : null;
    var projBk = p0 && typeof p0.backend === 'string' && p0.backend ? p0.backend : 'native';
    var effBk =
      selectedBackend === 'cc'
        ? 'claude-code'
        : selectedBackend === 'agy'
          ? 'agy'
          : selectedBackend === 'native'
            ? 'native'
            : projBk;
    var models = null;
    if (projInfo && Array.isArray(projInfo.backends)) {
      for (var i = 0; i < projInfo.backends.length; i += 1) {
        var b = projInfo.backends[i];
        if (b && b.id === effBk && Array.isArray(b.models)) {
          models = b.models
            .filter(function (m) {
              return m && typeof m.id === 'string' && m.id;
            })
            .map(function (m) {
              return { id: m.id, label: String(m.label || m.id) };
            });
          break;
        }
      }
    }
    if (!models) {
      models = (FALLBACK_BACKEND_MODELS[effBk] || []).slice();
    }
    var defaultId = !selectedBackend && p0 && typeof p0.model === 'string' && p0.model ? p0.model : models[0] ? models[0].id : '';
    var defaultLabel = defaultId;
    for (var j = 0; j < models.length; j += 1) {
      if (models[j].id === defaultId) {
        defaultLabel = models[j].label;
        break;
      }
    }
    return { backendId: effBk, models: models, defaultId: defaultId, defaultLabel: defaultLabel };
  }

  function loadJobsDirsForRoom(roomId, relPath) {
    var cleanRel = cleanClientRelFolder(relPath);
    var key = roomId + '|' + cleanRel;
    if (roomDirsCache.has(key)) return;
    var tok = storedAccessToken();
    if (!tok) return;
    roomDirsCache.set(key, { dirs: null, error: '' });
    (origFetch || window.fetch)
      .call(
        window,
        '/_pewter/jobs/dirs?room_id=' + encodeURIComponent(roomId) + '&path=' + encodeURIComponent(cleanRel),
        { method: 'GET', headers: { Authorization: 'Bearer ' + tok } }
      )
      .then(function (r) {
        return r.json().then(function (j) {
          return { ok: r.ok, data: j };
        });
      })
      .then(function (res) {
        if (!res.ok) {
          roomDirsCache.set(key, { dirs: [], error: (res.data && res.data.error) || 'Folder list unavailable' });
        } else {
          var ds = Array.isArray(res.data && res.data.dirs) ? res.data.dirs : [];
          roomDirsCache.set(key, { dirs: ds, error: '' });
        }
        renderMountedThreadSlots(true);
      })
      .catch(function () {
        roomDirsCache.set(key, { dirs: [], error: 'Folder list not ready yet — type a ~/ relative path directly' });
        renderMountedThreadSlots(true);
      });
  }

  function extractMemberMxid(obj) {
    if (!obj || typeof obj !== 'object') return '';
    var raw = obj.pewter_user || obj.mxid || obj.user_id || '';
    return typeof raw === 'string' && raw.charAt(0) === '@' && raw.indexOf(':') > 1 ? raw.trim() : '';
  }

  function mxidLocalpart(mxid) {
    if (typeof mxid !== 'string' || mxid.charAt(0) !== '@') return '';
    var idx = mxid.indexOf(':');
    return idx > 1 ? mxid.slice(1, idx) : mxid.slice(1);
  }

  function collectJobCrewEntries(job, uiState) {
    if (!job || typeof job !== 'object') return [];
    var out = [];
    var seenMxids = Object.create(null);
    var seenSessions = Object.create(null);
    var coordMxid = extractMemberMxid(job);
    var coordSid = typeof job.session_id === 'string' ? job.session_id : '';
    var members = Array.isArray(job.members) ? job.members : [];
    var coordInMembers = false;
    for (var i = 0; i < members.length; i += 1) {
      var m0 = members[i];
      if (!m0 || typeof m0 !== 'object') continue;
      var m0Mxid = extractMemberMxid(m0);
      if ((coordMxid && m0Mxid === coordMxid) || (coordSid && m0.session === coordSid)) {
        coordInMembers = true;
        break;
      }
    }
    if (coordMxid && !coordInMembers) {
      var coordLp = mxidLocalpart(coordMxid);
      var coordShort = coordLp.replace(/^job-/, '') || 'coordinator';
      seenMxids[coordMxid] = true;
      if (coordSid) seenSessions[coordSid] = true;
      out.push({
        name: coordShort,
        mxid: coordMxid,
        localpart: coordLp,
        model: typeof job.model === 'string' ? job.model : '',
        state: uiState || normalizedJobUiState(job),
        tokens: typeof job.tokens_used === 'number' ? job.tokens_used : null,
        isCoord: true,
      });
    }
    for (var j = 0; j < members.length; j += 1) {
      var m = members[j];
      if (!m || typeof m !== 'object') continue;
      var mxid = extractMemberMxid(m);
      var sid = typeof m.session === 'string' ? m.session : '';
      if ((mxid && seenMxids[mxid]) || (sid && seenSessions[sid])) continue;
      if (mxid) seenMxids[mxid] = true;
      if (sid) seenSessions[sid] = true;
      var lp = mxid ? mxidLocalpart(mxid) : '';
      var rawName = typeof m.name === 'string' && m.name.trim() ? m.name.trim() : lp.replace(/^job-/, '') || 'agent';
      var rawState = typeof m.state === 'string' ? m.state.trim().toLowerCase() : '';
      var dotState =
        rawState === 'working' || rawState === 'running'
          ? 'running'
          : rawState === 'ended' || rawState === 'done'
            ? 'done'
            : rawState === 'failed' || rawState === 'error'
              ? 'failed'
              : 'waiting';
      out.push({
        name: rawName,
        mxid: mxid,
        localpart: lp,
        model: typeof m.model === 'string' ? m.model : '',
        state: rawState || dotState,
        dotState: dotState,
        tokens: typeof m.tokens === 'number' ? m.tokens : null,
        isCoord: Boolean(coordSid && sid === coordSid),
      });
    }
    return out;
  }

  function enrichJobThreadMentions(roomId, rootId, content) {
    if (!roomId || !rootId || !content || typeof content.body !== 'string') return;
    var body = content.body;
    if (body.indexOf('@') === -1) return;
    var tokenRe = /(?:^|[^\w@])@([a-z0-9._=-]{1,64})(?::[a-z0-9.-]+)?(?![\w-])/gi;
    var found = Object.create(null);
    var match;
    while ((match = tokenRe.exec(body)) !== null) {
      found[match[1].toLowerCase()] = true;
    }
    var keys = Object.keys(found);
    if (keys.length === 0) return;

    var resolved = [];
    var job = getJobStateForThread(roomId, rootId);
    var crew = collectJobCrewEntries(job);
    for (var i = 0; i < crew.length; i += 1) {
      var c = crew[i];
      if (!c.mxid || c.state === 'ended' || c.state === 'done') continue;
      if (
        (c.localpart && found[c.localpart.toLowerCase()]) ||
        (c.name && found[c.name.toLowerCase()])
      ) {
        if (resolved.indexOf(c.mxid) === -1) resolved.push(c.mxid);
      }
    }
    var cached = roomMembersCache.get(roomId);
    if (cached) {
      cached.forEach(function (_v, uid) {
        if (!isJobAccountId(uid)) return;
        var lp = mxidLocalpart(uid).toLowerCase();
        if (lp && found[lp] && resolved.indexOf(uid) === -1) resolved.push(uid);
      });
    }
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room && typeof room.getJoinedMembers === 'function') {
      var jms = room.getJoinedMembers() || [];
      for (var k = 0; k < jms.length; k += 1) {
        var uid = jms[k] && (jms[k].userId || jms[k].user_id);
        if (!isJobAccountId(uid)) continue;
        var jlp = mxidLocalpart(uid).toLowerCase();
        if (jlp && found[jlp] && resolved.indexOf(uid) === -1) resolved.push(uid);
      }
    }
    if (resolved.length === 0) return;
    var curMentions =
      content['m.mentions'] && typeof content['m.mentions'] === 'object' ? content['m.mentions'] : {};
    var curUsers = Array.isArray(curMentions.user_ids) ? curMentions.user_ids.slice() : [];
    for (var r = 0; r < resolved.length; r += 1) {
      if (curUsers.indexOf(resolved[r]) === -1) curUsers.push(resolved[r]);
    }
    content['m.mentions'] = Object.assign({}, curMentions, { user_ids: curUsers });
  }

  window.__pewterSendThreadId = function (roomId, evType, content) {
    var activeRoot = window.__pewterActiveRootId(roomId);
    if (activeRoot && evType === 'm.room.message' && content && typeof content === 'object' && isJobsRoom(roomId)) {
      enrichJobThreadMentions(roomId, activeRoot, content);
    }
    if (
      !activeRoot &&
      evType === 'm.room.message' &&
      content &&
      typeof content === 'object' &&
      (threadUiState.selectedVm ||
        threadUiState.selectedFolder ||
        threadUiState.selectedBackend ||
        threadUiState.selectedModel) &&
      isJobsRoom(roomId)
    ) {
      if (threadUiState.selectedVm) {
        content[JOB_VM_KEY] = true;
        if (threadUiState.selectedVmSize) {
          content[JOB_VM_SIZE_KEY] = threadUiState.selectedVmSize;
        }
      } else if (threadUiState.selectedFolder) {
        content[JOB_FOLDER_KEY] = threadUiState.selectedFolder;
      }
      var blockedAgentOnFolder =
        threadUiState.selectedFolder &&
        (threadUiState.selectedBackend === 'cc' || threadUiState.selectedBackend === 'agy');
      if (threadUiState.selectedModel && !blockedAgentOnFolder) {
        content[JOB_MODEL_KEY] = threadUiState.selectedModel;
      }
      if (
        threadUiState.open &&
        threadUiState.mode === 'create' &&
        threadUiState.roomId === roomId &&
        typeof content.body === 'string'
      ) {
        var projRec = roomProjectsCache.get(roomId);
        var defaultProj =
          (projRec &&
            Array.isArray(projRec.projects) &&
            projRec.projects[0] &&
            projRec.projects[0].name) ||
          'ligand';
        var bk = blockedAgentOnFolder ? '' : threadUiState.selectedBackend;
        var hasMention = /@ligand:[A-Za-z0-9_.-]+/.test(content.body);
        if (!hasMention && (threadUiState.selectedVm || threadUiState.selectedFolder || bk || threadUiState.selectedModel)) {
          var tagPrefix = '@ligand:' + defaultProj + (bk ? ' ' + bk : '') + ' ';
          content.body = tagPrefix + content.body.replace(/^(?:@?ligand\b[:\s]*)/i, '');
          if (typeof content.formatted_body === 'string') {
            content.formatted_body = escapeHtml(tagPrefix) + content.formatted_body;
          }
        } else if (hasMention && bk) {
          var mentionWithoutBackend =
            /(@ligand:[A-Za-z0-9][\w.-]{0,63})(?![ \t]+(?:cc|claude-code|agy|antigravity|native)(?=$|[\s.,:;!?]))/i;
          if (mentionWithoutBackend.test(content.body)) {
            content.body = content.body.replace(mentionWithoutBackend, '$1 ' + bk);
            if (typeof content.formatted_body === 'string') {
              content.formatted_body = content.formatted_body.replace(
                mentionWithoutBackend,
                '$1 ' + escapeHtml(bk)
              );
            }
          }
        }
      }
    }
    return activeRoot;
  };

  window.__pewterPlaceholder = function (roomId) {
    if (!threadUiState.open || threadUiState.roomId !== roomId) return '';
    if (threadUiState.mode === 'create') {
      return isJobsRoom(roomId)
        ? 'Start a job thread (e.g. @ligand:ligand …)…'
        : 'Start a thread…';
    }
    if (threadUiState.mode === 'thread') {
      return 'Reply in thread…';
    }
    return '';
  };

  window.__pewterOpenThread = function (roomId, rootId) {
    openThreadDrawer(roomId, rootId, null);
  };

  var pendingCreateByRoom = new Map();

  window.__pewterPendingCreate = function (roomId, evType) {
    if (evType !== 'm.room.message' && evType !== 'm.sticker') return null;
    if (!threadUiState.open || threadUiState.roomId !== roomId) return null;
    return pendingCreateByRoom.get(roomId) || null;
  };

  window.__pewterAfterSend = function (roomId, threadId, evType, _content, sendProm) {
    if (!sendProm || typeof sendProm.then !== 'function') return sendProm;
    if (
      threadUiState.open &&
      threadUiState.mode === 'create' &&
      threadUiState.roomId === roomId &&
      !threadId &&
      (evType === 'm.room.message' || evType === 'm.sticker') &&
      !pendingCreateByRoom.has(roomId)
    ) {
      // Transition out of 'create' synchronously via pendingCreateByRoom (while sendProm is in flight)
      // and switch openThreadDrawer immediately on event_id (before pinned_events GET/PUT) so attaching
      // an image + text in "+ New job" never splits into two separate root threads / VM sessions!
      var rootProm = sendProm.then(
        function (res) {
          if (pendingCreateByRoom.get(roomId) === rootProm) {
            pendingCreateByRoom.delete(roomId);
          }
          var newEid = (res && res.event_id) || null;
          if (!newEid) return null;
          threadUiState.selectedFolder = '';
          threadUiState.selectedVm = false;
          threadUiState.selectedVmSize = '';
          threadUiState.selectedBackend = '';
          threadUiState.selectedModel = '';
          threadUiState.folderBrowserOpen = false;
          if (threadUiState.open && threadUiState.roomId === roomId && threadUiState.mode === 'create') {
            openThreadDrawer(roomId, newEid, null);
          }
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
            });
          return newEid;
        },
        function (err) {
          if (pendingCreateByRoom.get(roomId) === rootProm) {
            pendingCreateByRoom.delete(roomId);
          }
          throw err;
        }
      );
      pendingCreateByRoom.set(roomId, rootProm);
      rootProm.catch(function () {});
    } else if (threadId) {
      sendProm
        .then(function () {
          markThreadSeen(threadId, Date.now() + 2000);
          invalidateRoomThreads(roomId, true);
        })
        .catch(function () {});
    }
    return sendProm;
  };

  function notifyCinnyThreadChange() {
    threadUiState.topbarSig = '';
    threadUiState.listSig = '';
    threadUiState.createSig = '';
    try {
      if (typeof window.CustomEvent === 'function') {
        window.dispatchEvent(new window.CustomEvent('pewter-thread-change'));
      } else if (typeof window.Event === 'function') {
        window.dispatchEvent(new window.Event('pewter-thread-change'));
      } else if (typeof window.dispatchEvent === 'function') {
        window.dispatchEvent({ type: 'pewter-thread-change' });
      }
    } catch (_e) {}
    syncJobElapsedTicker();
    renderMountedThreadSlots(true);
  }

  /* ---- `#jobs` live status, token/time budget meter, & Pause/Resume/Stop --- */

  function formatCompactTokens(n) {
    var v = Number(n);
    if (!isFinite(v) || v < 0) return '';
    if (v >= 1000000) {
      var m = v / 1000000;
      return (m >= 10 ? Math.round(m) : m.toFixed(1).replace(/\.0$/, '')) + 'M';
    }
    if (v >= 1000) {
      var k = v / 1000;
      return (k >= 10 ? Math.round(k) : k.toFixed(1).replace(/\.0$/, '')) + 'k';
    }
    return String(Math.round(v));
  }

  function formatJobDuration(sec, asBudget) {
    var s = Math.max(0, Math.floor(Number(sec) || 0));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    if (asBudget) {
      if (h > 0 && m === 0) return h + ' h';
      if (h > 0) return h + 'h ' + m + 'm';
      return m + ' min';
    }
    return h + ':' + pad2(m);
  }

  function formatCompactUptime(sec) {
    var s = Math.max(0, Math.floor(Number(sec) || 0));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    if (h > 0) return h + 'h ' + m + 'm';
    if (m > 0) return m + 'm';
    return '<1m';
  }

  function computeJobElapsedSeconds(job, uiState, forceLive) {
    if (!job) return null;
    if (!forceLive && typeof job.elapsed_s === 'number' && isFinite(job.elapsed_s)) {
      return Math.max(0, job.elapsed_s);
    }
    if (typeof job.started_at === 'number' && job.started_at > 0) {
      var isTerminal =
        !forceLive &&
        (uiState === 'done' || uiState === 'stopped' || uiState === 'failed' || uiState === 'paused');
      var endRef =
        isTerminal && typeof job.updated_at === 'number' && job.updated_at >= job.started_at
          ? job.updated_at
          : Date.now() / 1000;
      return Math.max(0, endRef - job.started_at);
    }
    return null;
  }

  function jobStatusLabel(uiState) {
    switch (uiState) {
      case 'waiting': return 'Waiting for you';
      case 'running': return 'Working';
      case 'paused': return 'Paused';
      case 'stopped': return 'Stopped';
      case 'failed': return 'Failed';
      case 'done': return 'Done';
      default: return uiState ? uiState.charAt(0).toUpperCase() + uiState.slice(1) : 'Working';
    }
  }

  function formatVmCostEur(cost, cents) {
    if (typeof cost === 'string') {
      var trimmed = cost.trim().replace(/^€\s*/, '');
      if (!trimmed) return '';
      cost = Number(trimmed);
    }
    if ((typeof cost !== 'number' || !isFinite(cost)) && typeof cents === 'number' && isFinite(cents)) {
      cost = cents / 100;
    }
    var v = Number(cost);
    if (typeof cost !== 'number' || !isFinite(v) || v < 0) return '';
    if (v === 0) return '€0.00';
    if (v < 0.01) return '€' + v.toFixed(3);
    return '€' + v.toFixed(2);
  }

  function vmStateLabel(vState) {
    switch (vState) {
      case 'creating':
      case 'starting':
      case 'booting':
        return 'VM starting';
      case 'cloning':
        return 'VM cloning';
      case 'running':
      case 'ready':
        return 'VM up';
      case 'pushing':
        return 'VM pushing';
      case 'snapshotting':
      case 'saving':
        return 'VM snapshotting';
      case 'sleeping':
      case 'asleep':
        return 'VM sleeping';
      case 'waking':
      case 'restoring':
        return 'VM waking';
      case 'deleted':
      case 'reaped':
      case 'stopped':
        return 'VM deleted';
      case 'failed':
      case 'error':
        return 'VM failed';
      default:
        return vState ? 'VM ' + vState : 'VM up';
    }
  }

  function formatJobBackendInfo(job) {
    var raw = job && typeof job.backend === 'string' ? job.backend.trim().toLowerCase() : '';
    if (!raw || raw === 'native') return null;
    if (raw === 'claude-code' || raw === 'cc') {
      return {
        id: 'claude-code',
        barLabel: 'Claude Code',
        compact: 'CC',
        tooltip: 'Backend: Claude Code',
      };
    }
    if (raw === 'agy' || raw === 'antigravity') {
      return {
        id: 'agy',
        barLabel: 'Antigravity',
        compact: 'AGY',
        tooltip: 'Backend: Antigravity',
      };
    }
    return {
      id: raw,
      barLabel: raw,
      compact: raw.toUpperCase(),
      tooltip: 'Backend: ' + raw,
    };
  }

  function formatJobVmInfo(job, uiState) {
    if (!job || !job.vm) return null;
    if (job.vm === true) {
      return {
        state: 'creating',
        stateLabel: 'VM starting',
        serverType: '',
        uptimeText: '',
        costText: '',
        branch: '',
        barLabel: 'VM starting',
        compact: 'VM starting',
        tooltip: 'Throwaway Cloud VM',
        sig: 'true',
      };
    }
    if (typeof job.vm !== 'object') return null;
    var vm = job.vm;
    var state = typeof vm.state === 'string' ? vm.state.trim().toLowerCase() : '';
    var isDown = state === 'deleted' || state === 'reaped' || state === 'stopped';
    var isAsleep = state === 'sleeping' || state === 'asleep';
    var sLabel = vmStateLabel(state);
    var sType =
      typeof vm.server_type === 'string'
        ? vm.server_type.trim()
        : typeof vm.type === 'string'
          ? vm.type.trim()
          : '';
    var elapsedS = !isDown && !isAsleep
      ? typeof job.started_at === 'number' && job.started_at > 0
        ? computeJobElapsedSeconds(job, uiState || 'running', true)
        : computeJobElapsedSeconds(job, uiState || 'running', false)
      : null;
    var uptimeText = elapsedS !== null ? formatCompactUptime(elapsedS) : '';
    var costText = formatVmCostEur(vm.cost_eur, vm.cost_cents);
    var branch =
      typeof vm.branch === 'string' ? vm.branch.trim().replace(/^refs\/heads\//, '') : '';
    var headText = uptimeText ? sLabel + ' ' + uptimeText : sLabel;
    var barBits = [headText];
    if (costText) barBits.push(costText);
    var compactBits = [headText];
    if (costText) compactBits.push(costText);
    var tipBits = ['Throwaway Cloud VM', headText];
    if (isAsleep) tipBits.push('snapshot saved (send a message to wake)');
    if (costText) tipBits.push('cost: ' + costText);
    if (sType) tipBits.push('type: ' + sType);
    if (branch) tipBits.push('branch: ' + branch);
    return {
      state: state || 'running',
      stateLabel: sLabel,
      serverType: sType,
      uptimeText: uptimeText,
      costText: costText,
      branch: branch,
      barLabel: barBits.join(' · '),
      compact: compactBits.join(' · '),
      tooltip: tipBits.join(' · '),
      sig: [state, sType, uptimeText, costText, branch].join(':'),
    };
  }

  function formatJobMetricsSummary(job, uiState) {
    var parts = [];
    var isSwarm = Boolean(typeof job.swarm_id === 'string' && job.swarm_id.indexOf('swm_') === 0);
    var actA = typeof job.active_agents === 'number' ? job.active_agents : null;
    var totA = typeof job.total_agents === 'number' ? job.total_agents : null;
    if (actA !== null && totA !== null && totA > 0) {
      parts.push(actA + ' of ' + totA + (totA === 1 ? ' agent' : ' agents'));
    } else if (totA !== null && totA > 0) {
      parts.push(totA + (totA === 1 ? ' agent' : ' agents'));
    } else if (Array.isArray(job.members) && job.members.length > 0) {
      var working = job.members.filter(function (m) {
        return m && (m.state === 'working' || m.state === 'running');
      }).length;
      var noun = isSwarm
        ? job.members.length === 1 ? ' agent' : ' agents'
        : job.members.length === 1 ? ' peer' : ' peers';
      parts.push(working + ' of ' + job.members.length + noun);
    }

    if (isSwarm) {
      var usedTok = typeof job.tokens_used === 'number' ? job.tokens_used : null;
      var budTok = typeof job.token_budget === 'number' && job.token_budget > 0 ? job.token_budget : null;
      if (usedTok !== null && budTok !== null) {
        parts.push(formatCompactTokens(usedTok) + ' / ' + formatCompactTokens(budTok) + ' tokens');
      }
    }

    var hasLiveVm = Boolean(
      job.vm &&
        (job.vm === true ||
          (typeof job.vm === 'object' &&
            job.vm.state !== 'deleted' &&
            job.vm.state !== 'reaped' &&
            job.vm.state !== 'stopped'))
    );
    if (!hasLiveVm && !job.vm) {
      var elapsedS = computeJobElapsedSeconds(job, uiState, false);
      var wallBud = typeof job.wall_budget_s === 'number' && job.wall_budget_s > 0 ? job.wall_budget_s : null;
      if (elapsedS !== null && wallBud !== null) {
        parts.push(formatJobDuration(elapsedS, false) + ' / ' + formatJobDuration(wallBud, true));
      } else if (elapsedS !== null) {
        parts.push(formatCompactUptime(elapsedS));
      }
    }
    return parts.join(' · ');
  }

  function formatJobMembersTooltip(job) {
    var crew = collectJobCrewEntries(job);
    if (crew.length === 0) return '';
    return crew
      .map(function (m) {
        var bits = [m.name || 'agent'];
        if (m.mxid) bits.push(m.mxid);
        if (m.model) bits.push(m.model);
        if (m.state) bits.push(m.state);
        if (typeof m.tokens === 'number') bits.push(formatCompactTokens(m.tokens) + ' tok');
        return bits.join(' · ');
      })
      .filter(Boolean)
      .join('\n');
  }

  function sendJobControlAction(roomId, rootId, targetId, action, extraBody) {
    var tok = storedAccessToken();
    if (!tok || !targetId) return;
    var key = roomId + '|' + rootId;
    if (roomJobsInflight.has(key)) return;
    roomJobsInflight.add(key);
    roomJobsActionInflight.set(key, action);
    threadUiState.jobError = '';
    renderMountedThreadSlots(true);

    var reqPayload = Object.assign({ room_id: roomId, thread_id: rootId }, extraBody || {});
    var fetchFn = origFetch || window.fetch;
    fetchFn
      .call(
        window,
        '/_pewter/jobs/' + encodeURIComponent(targetId) + '/' + encodeURIComponent(action),
        {
          method: 'POST',
          headers: {
            Authorization: 'Bearer ' + tok,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify(reqPayload),
        }
      )
      .then(function (res) {
        return res
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!res.ok) {
              throw new Error((data && data.error) || 'Job control HTTP ' + res.status);
            }
            if (action === 'resize' && data && data.ligand && data.ligand.resized === false && data.ligand.error) {
              throw new Error(data.ligand.error);
            }
            return data;
          });
      })
      .then(function (data) {
        roomJobsInflight.delete(key);
        roomJobsActionInflight.delete(key);
        var curJob = getJobStateForThread(roomId, rootId);
        var curVm = curJob && typeof curJob.vm === 'object' ? curJob.vm : {};
        var patch;
        if (action === 'resize') {
          var lig = data && data.ligand ? data.ligand : null;
          var newType =
            (lig && typeof lig.server_type === 'string' && lig.server_type) ||
            (extraBody && extraBody.server_type) ||
            curVm.server_type ||
            'cx23';
          patch = {
            updated_at: Date.now() / 1000,
            vm: Object.assign({}, curVm, { state: 'running', server_type: newType }),
          };
        } else if (action === 'model') {
          var ligSes = data && data.ligand && typeof data.ligand === 'object' ? data.ligand : null;
          var nextBk =
            ligSes && typeof ligSes.backend === 'string' && ligSes.backend
              ? ligSes.backend
              : extraBody && typeof extraBody.backend === 'string' && extraBody.backend
                ? extraBody.backend
                : (curJob && curJob.backend) || 'native';
          var pRec = roomProjectsCache.get(roomId);
          var bkDefaultModels = resolveBackendModelOptions(
            pRec,
            nextBk === 'claude-code' ? 'cc' : nextBk === 'agy' ? 'agy' : 'native'
          );
          var nextMd =
            ligSes && typeof ligSes.model === 'string' && ligSes.model
              ? ligSes.model
              : extraBody && typeof extraBody.model === 'string' && extraBody.model
                ? extraBody.model
                : extraBody && extraBody.backend
                  ? bkDefaultModels.defaultId || ''
                  : (curJob && curJob.model) || '';
          patch = {
            updated_at: Date.now() / 1000,
            backend: nextBk,
            model: nextMd,
          };
        } else {
          var nextState =
            action === 'pause'
              ? 'paused'
              : action === 'resume'
                ? 'running'
                : action === 'finish'
                  ? 'done'
                  : 'stopped';
          patch = { state: nextState, waiting_for_human: false, updated_at: Date.now() / 1000 };
          if (action === 'finish') {
            patch.vm = Object.assign({}, curVm, { state: 'deleted' });
          }
        }
        var prevOpt = roomJobsOptimistic.get(key);
        var prevPatch = prevOpt && prevOpt.expiresAt > Date.now() && prevOpt.patch ? prevOpt.patch : {};
        roomJobsOptimistic.set(key, {
          patch: Object.assign({}, prevPatch, patch),
          expiresAt: Date.now() + 8000,
        });
        renderMountedThreadSlots(true);
        syncSidebarThreadCards(true);
      })
      .catch(function (err) {
        roomJobsInflight.delete(key);
        roomJobsActionInflight.delete(key);
        threadUiState.jobError = (err && err.message) || 'Could not update job state.';
        renderMountedThreadSlots(true);
      });
  }

  function friendlyModelShortName(modelId) {
    if (!modelId || typeof modelId !== 'string') return '';
    var m = modelId.trim();
    var known = {
      'claude-opus-5-6': 'Opus 5.6',
      'claude-opus-5-5': 'Opus 5.5',
      'claude-sonnet-5-6': 'Sonnet 5.6',
      'claude-sonnet-5-5': 'Sonnet 5.5',
      'claude-fable-5-2': 'Fable 5.2',
      'claude-haiku-5-5': 'Haiku 5.5',
      'gemini-4-neon': 'Gemini Neon',
      'gemini-4-carbon': 'Gemini Carbon',
      'gemini-helium': 'Gemini Helium',
      'gemini-4-hydrogen': 'Gemini Hydrogen',
    };
    return known[m] || m;
  }

  function buildCrewMemberButtonDom(entry, uiState, onPicked) {
    var mPill = document.createElement('button');
    mPill.type = 'button';
    mPill.className = 'pt-job-member-pill';
    var pillDotState =
      entry.dotState ||
      (entry.state === 'running' || entry.state === 'working'
        ? 'running'
        : entry.state === 'done' || entry.state === 'ended'
          ? 'done'
          : entry.state === 'failed' || entry.state === 'error'
            ? 'failed'
            : 'waiting');
    var isEnded = entry.state === 'ended' || entry.state === 'done' || uiState === 'done';
    mPill.setAttribute('data-pt-job-member', entry.name);
    if (entry.mxid) mPill.setAttribute('data-mxid', entry.mxid);
    mPill.setAttribute('data-state', pillDotState);
    mPill.disabled = isEnded;
    var mDot = document.createElement('span');
    mDot.className = 'pewter-job-dot';
    mDot.setAttribute('data-state', pillDotState);
    var mName = document.createElement('span');
    mName.className = 'pt-job-member-name';
    mName.textContent = '@' + entry.name;
    var mMeta = document.createElement('span');
    mMeta.className = 'pt-job-member-meta';
    var metaParts = [];
    if (entry.isCoord) metaParts.push('coord');
    if (entry.model) metaParts.push(friendlyModelShortName(entry.model) || entry.model);
    else if (entry.state) metaParts.push(entry.state);
    mMeta.textContent = metaParts.join(' · ');
    mPill.appendChild(mDot);
    mPill.appendChild(mName);
    if (mMeta.textContent) mPill.appendChild(mMeta);
    var tBits = [entry.name];
    if (entry.mxid) tBits.push(entry.mxid);
    if (entry.model) tBits.push(entry.model);
    if (entry.state) tBits.push(entry.state);
    if (!isEnded) tBits.push('click to mention');
    mPill.title = tBits.join(' · ');
    if (!isEnded) {
      mPill.addEventListener('click', function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        var mentionToken = entry.localpart ? '@' + entry.localpart : '@' + entry.name;
        insertDictatedText(mentionToken, { submit: false, trailingSpace: true });
        if (typeof onPicked === 'function') onPicked();
      });
    }
    return mPill;
  }

  function renderMembersSlot(slotEl, roomId, force) {
    if (!slotEl) return;
    var activeRoot =
      threadUiState.open &&
      threadUiState.mode === 'thread' &&
      threadUiState.roomId === roomId &&
      threadUiState.rootId
        ? threadUiState.rootId
        : '';
    var job = activeRoot ? getJobStateForThread(roomId, activeRoot) : null;
    var uiState = job ? normalizedJobUiState(job) : '';
    var crewEntries = job ? collectJobCrewEntries(job, uiState) : [];
    if (!job || crewEntries.length === 0) {
      if (slotEl.dataset.pewterMembersSig !== '') {
        slotEl.dataset.pewterMembersSig = '';
        slotEl.innerHTML = '';
        slotEl.style.display = 'none';
      }
      return;
    }
    var summary = formatJobMetricsSummary(job, uiState);
    var sig =
      activeRoot +
      '|' +
      uiState +
      '|' +
      summary +
      '|' +
      crewEntries
        .map(function (c) {
          return [c.name, c.mxid || '', c.model || '', c.state || ''].join(':');
        })
        .join(',');
    if (!force && slotEl.dataset.pewterMembersSig === sig) return;
    slotEl.dataset.pewterMembersSig = sig;
    slotEl.style.display = 'block';

    var box = document.createElement('div');
    box.className = 'pt-members-crew';
    box.setAttribute('data-pewter-ui', '1');
    box.setAttribute('data-pewter-members-crew', '1');

    var head = document.createElement('div');
    head.className = 'pt-members-crew-head';
    var hTitle = document.createElement('span');
    hTitle.textContent = 'Thread Crew';
    head.appendChild(hTitle);
    if (summary) {
      var hSub = document.createElement('span');
      hSub.className = 'pt-members-crew-sub';
      hSub.textContent = summary;
      head.appendChild(hSub);
    }
    box.appendChild(head);

    var list = document.createElement('div');
    list.className = 'pt-members-crew-list';
    crewEntries.forEach(function (entry) {
      list.appendChild(buildCrewMemberButtonDom(entry, uiState));
    });
    box.appendChild(list);

    slotEl.innerHTML = '';
    slotEl.appendChild(box);
  }

  function buildJobHeaderBarDom(roomId, rootId, job) {
    var uiState = normalizedJobUiState(job);
    var bar = document.createElement('div');
    bar.className = 'pt-job-bar';
    bar.setAttribute('data-pewter-job-bar', uiState);

    var pill = document.createElement('span');
    pill.className = 'pt-job-pill';
    pill.setAttribute('data-state', uiState);
    var dot = document.createElement('span');
    dot.className = 'pewter-job-dot';
    dot.setAttribute('data-state', uiState);
    var label = document.createElement('span');
    label.textContent = jobStatusLabel(uiState);
    pill.appendChild(dot);
    pill.appendChild(label);
    var projText = job.project ? '@ligand:' + String(job.project) : '';
    var folderText = String(job.cwd || job.folder || job.path || '');
    var backendInfo = formatJobBackendInfo(job);
    var pillTips = [];
    if (projText && folderText) pillTips.push(projText + ' → ' + folderText);
    else if (projText || folderText) pillTips.push(projText || folderText);
    if (backendInfo) pillTips.push(backendInfo.tooltip);
    if (job.model) pillTips.push('model: ' + String(job.model));
    if (typeof job.tokens_used === 'number') pillTips.push(formatCompactTokens(job.tokens_used) + ' tokens');
    if (uiState === 'waiting') pillTips.unshift('Turn done, waiting for your reply');
    if (pillTips.length > 0) pill.title = pillTips.join(' · ');
    bar.appendChild(pill);

    var vmInfo = formatJobVmInfo(job, uiState);
    var inflightAction = roomJobsActionInflight.get(roomId + '|' + rootId) || '';
    if (vmInfo) {
      var vmBadge = document.createElement('span');
      vmBadge.className = 'pt-job-vm';
      vmBadge.setAttribute('data-pt-job-vm', vmInfo.state);
      vmBadge.setAttribute('data-vm-state', vmInfo.state);
      vmBadge.textContent = inflightAction === 'resize' ? 'Resizing VM…' : vmInfo.barLabel;
      vmBadge.title = vmInfo.tooltip;
      bar.appendChild(vmBadge);
    }

    var summary = formatJobMetricsSummary(job, uiState);
    var tip = formatJobMembersTooltip(job);
    var crewEntries = collectJobCrewEntries(job, uiState);
    var hasMultiCrew = crewEntries.length > 1 || (Array.isArray(job.members) && job.members.length > 0 && crewEntries.length > 0);
    if (hasMultiCrew) {
      var crewMenu = document.createElement('div');
      crewMenu.className = 'pt-job-crew-menu';
      crewMenu.setAttribute('data-pt-job-crew', '1');
      var isOpen = threadUiState.crewMenuRootId === rootId;
      var crewBtn = document.createElement('button');
      crewBtn.type = 'button';
      crewBtn.className = 'pt-job-crew-btn';
      crewBtn.setAttribute('data-pt-crew-toggle', '1');
      crewBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      crewBtn.title = tip ? tip + '\nClick to view & mention crew' : 'View & mention thread crew';
      var crewBtnText = document.createElement('span');
      crewBtnText.textContent = summary || crewEntries.length + ' agents';
      crewBtn.appendChild(crewBtnText);
      var crewChev = document.createElement('span');
      crewChev.innerHTML = ptIcon(ICON_CHEVRON_BOTTOM, '');
      crewBtn.appendChild(crewChev.firstElementChild || crewChev);
      crewBtn.addEventListener('click', function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        threadUiState.crewMenuRootId = threadUiState.crewMenuRootId === rootId ? null : rootId;
        renderMountedThreadSlots(true);
      });
      crewMenu.appendChild(crewBtn);

      var popover = document.createElement('div');
      popover.className = 'pt-job-crew-popover';
      popover.setAttribute('data-pt-crew-popover', '1');
      if (!isOpen) popover.setAttribute('hidden', '');
      crewEntries.forEach(function (entry) {
        popover.appendChild(
          buildCrewMemberButtonDom(entry, uiState, function () {
            threadUiState.crewMenuRootId = null;
            renderMountedThreadSlots(true);
          })
        );
      });
      crewMenu.appendChild(popover);
      bar.appendChild(crewMenu);
    } else if (summary || tip) {
      var met = document.createElement('span');
      met.className = 'pt-job-metrics';
      met.textContent = summary;
      met.title = tip ? (summary ? summary + '\n' + tip : tip) : summary;
      bar.appendChild(met);
    }

    var swarmId = typeof job.swarm_id === 'string' && job.swarm_id.indexOf('swm_') === 0 ? job.swarm_id : '';
    var sessionId = typeof job.session_id === 'string' && job.session_id.indexOf('ses_') === 0 ? job.session_id : '';
    var busy = roomJobsInflight.has(roomId + '|' + rootId);
    var projRec = roomProjectsCache.get(roomId);
    var canAdminJob = !projRec || projRec.canPickFolder !== false;
    var vmLive = Boolean(
      vmInfo && vmInfo.state !== 'deleted' && vmInfo.state !== 'reaped' && vmInfo.state !== 'stopped'
    );
    var controls = document.createElement('div');
    controls.className = 'pt-job-controls';

    if (swarmId && (uiState === 'running' || uiState === 'waiting')) {
      var pauseBtn = document.createElement('button');
      pauseBtn.type = 'button';
      pauseBtn.className = 'pt-job-btn';
      pauseBtn.setAttribute('data-pt-job-action', 'pause');
      pauseBtn.disabled = busy;
      pauseBtn.textContent = 'Pause';
      pauseBtn.addEventListener('click', function () {
        sendJobControlAction(roomId, rootId, swarmId, 'pause');
      });
      controls.appendChild(pauseBtn);
    } else if (swarmId && uiState === 'paused') {
      var resBtn = document.createElement('button');
      resBtn.type = 'button';
      resBtn.className = 'pt-job-btn';
      resBtn.setAttribute('data-pt-job-action', 'resume');
      resBtn.disabled = busy;
      resBtn.textContent = 'Resume';
      resBtn.addEventListener('click', function () {
        sendJobControlAction(roomId, rootId, swarmId, 'resume');
      });
      controls.appendChild(resBtn);
    }

    if (sessionId && canAdminJob && uiState !== 'done' && (!job.vm || vmLive)) {
      if (!projRec) {
        loadJobsProjectsForRoom(roomId);
      }
      var rawJobBk = job && typeof job.backend === 'string' ? job.backend.trim().toLowerCase() : '';
      var curJobBk =
        rawJobBk === 'cc' || rawJobBk === 'claude-code'
          ? 'claude-code'
          : rawJobBk === 'agy' || rawJobBk === 'antigravity'
            ? 'agy'
            : 'native';
      var vmObjForBk = job && typeof job.vm === 'object' && job.vm ? job.vm : null;
      var vmInstalledAgent =
        vmObjForBk && typeof vmObjForBk.agent === 'string' ? vmObjForBk.agent.trim().toLowerCase() : null;
      var localSandboxedJob = Boolean(!job.vm && job.sandbox === true);
      var backendSel = document.createElement('select');
      backendSel.className = 'pt-job-select';
      backendSel.setAttribute('data-pt-job-action', 'backend');
      backendSel.setAttribute('aria-label', 'Job backend');
      backendSel.disabled = busy || uiState === 'running';
      backendSel.title =
        uiState === 'running'
          ? 'Wait for the current turn to end (or click Stop) before changing backend'
          : 'Switch agent harness backend';
      [
        { id: 'claude-code', label: 'Claude Code' },
        { id: 'agy', label: 'Antigravity' },
        { id: 'native', label: 'Native' },
      ].forEach(function (bOpt) {
        var bOptEl = document.createElement('option');
        bOptEl.value = bOpt.id;
        var blockedLocal = Boolean(localSandboxedJob && bOpt.id !== 'native' && bOpt.id !== curJobBk);
        var blockedVm = Boolean(
          vmInstalledAgent !== null && bOpt.id !== 'native' && bOpt.id !== curJobBk && bOpt.id !== vmInstalledAgent
        );
        bOptEl.textContent = blockedLocal
          ? bOpt.label + ' (VM / direct folder)'
          : blockedVm
            ? bOpt.label + ' (not on VM)'
            : bOpt.label;
        if (blockedLocal || blockedVm) bOptEl.disabled = true;
        if (bOpt.id === curJobBk) bOptEl.selected = true;
        backendSel.appendChild(bOptEl);
      });
      backendSel.value = curJobBk;
      backendSel.addEventListener('change', function (ev) {
        var nextBk = String((ev && ev.target && ev.target.value) || '').trim();
        if (!nextBk || nextBk === curJobBk) return;
        sendJobControlAction(roomId, rootId, sessionId, 'model', { backend: nextBk });
      });
      controls.appendChild(backendSel);

      var bkKeyForModels = curJobBk === 'claude-code' ? 'cc' : curJobBk === 'agy' ? 'agy' : 'native';
      var jobModelOpts = resolveBackendModelOptions(projRec, bkKeyForModels);
      var jobModels = jobModelOpts.models.slice();
      var curJobModel = job && typeof job.model === 'string' && job.model.trim() ? job.model.trim() : '';
      if (!curJobModel && jobModels.length > 0) {
        curJobModel = jobModels[0].id;
      }
      if (
        curJobModel &&
        !jobModels.some(function (m) {
          return m.id === curJobModel;
        })
      ) {
        jobModels.unshift({ id: curJobModel, label: curJobModel });
      }
      if (jobModels.length > 0) {
        var jobModelSel = document.createElement('select');
        jobModelSel.className = 'pt-job-select';
        jobModelSel.setAttribute('data-pt-job-action', 'model');
        jobModelSel.setAttribute('aria-label', 'Job model');
        jobModelSel.disabled = busy || uiState === 'running';
        jobModelSel.title =
          uiState === 'running'
            ? 'Wait for the current turn to end (or click Stop) before changing model'
            : 'Switch model for the next turn';
        for (var mi = 0; mi < jobModels.length; mi++) {
          var jm = jobModels[mi];
          var mOptEl = document.createElement('option');
          mOptEl.value = jm.id;
          mOptEl.textContent = jm.label || jm.id;
          if (jm.id === curJobModel) mOptEl.selected = true;
          jobModelSel.appendChild(mOptEl);
        }
        jobModelSel.value = curJobModel;
        jobModelSel.addEventListener('change', function (ev) {
          var nextModel = String((ev && ev.target && ev.target.value) || '').trim();
          if (!nextModel || nextModel === curJobModel) return;
          sendJobControlAction(roomId, rootId, sessionId, 'model', { model: nextModel });
        });
        controls.appendChild(jobModelSel);
      }
    }

    if (sessionId && vmLive && canAdminJob) {
      if (!projRec) {
        loadJobsProjectsForRoom(roomId);
      }
      var vmSleeping = Boolean(vmInfo && (vmInfo.state === 'sleeping' || vmInfo.state === 'asleep'));
      var curVmObj = job && typeof job.vm === 'object' && job.vm ? job.vm : {};
      var curVmType = typeof curVmObj.server_type === 'string' && curVmObj.server_type ? curVmObj.server_type : 'cx23';
      var sizeOpts =
        projRec && Array.isArray(projRec.vmSizes) && projRec.vmSizes.length > 0 ? projRec.vmSizes : FALLBACK_VM_SIZES;
      var resizeSel = document.createElement('select');
      resizeSel.className = 'pt-job-select';
      resizeSel.setAttribute('data-pt-job-action', 'resize');
      resizeSel.setAttribute('aria-label', 'Resize throwaway VM');
      resizeSel.disabled = busy || vmSleeping;
      resizeSel.title =
        inflightAction === 'resize'
          ? 'Resizing throwaway VM in place (~1–3 min)…'
          : vmSleeping
            ? 'VM is sleeping — send a message to wake it before resizing'
            : 'Resize throwaway VM in place (reboots VM, keeps disk & commits)';
      var hasCurType = false;
      for (var si = 0; si < sizeOpts.length; si++) {
        if (sizeOpts[si] && sizeOpts[si].id === curVmType) {
          hasCurType = true;
          break;
        }
      }
      if (!hasCurType) {
        var curOpt = document.createElement('option');
        curOpt.value = curVmType;
        curOpt.textContent = curVmType;
        curOpt.selected = true;
        resizeSel.appendChild(curOpt);
      }
      for (var sj = 0; sj < sizeOpts.length; sj++) {
        var sz = sizeOpts[sj];
        if (!sz || !sz.id) continue;
        var optEl = document.createElement('option');
        optEl.value = sz.id;
        var metaBits = [];
        if (typeof sz.vcpu === 'number' && sz.vcpu > 0) metaBits.push(sz.vcpu + 'c');
        if (typeof sz.ram_gb === 'number' && sz.ram_gb > 0) metaBits.push(sz.ram_gb + ' GB');
        optEl.textContent = metaBits.length > 0 ? sz.id + ' · ' + metaBits.join(' · ') : sz.id;
        if (sz.id === curVmType) optEl.selected = true;
        resizeSel.appendChild(optEl);
      }
      resizeSel.value = curVmType;
      resizeSel.addEventListener('change', function (ev) {
        var nextType = String((ev && ev.target && ev.target.value) || '').trim();
        if (!nextType || nextType === curVmType) return;
        sendJobControlAction(roomId, rootId, sessionId, 'resize', { server_type: nextType });
      });
      controls.appendChild(resizeSel);

      var finishBtn = document.createElement('button');
      finishBtn.type = 'button';
      finishBtn.className = 'pt-job-btn';
      finishBtn.setAttribute('data-pt-job-action', 'finish');
      finishBtn.disabled = busy || uiState === 'running';
      finishBtn.textContent = 'Finish VM';
      finishBtn.title =
        uiState === 'running'
          ? 'Wait for the current turn to end (or click Stop first) before pushing & deleting the VM'
          : vmSleeping
            ? 'Delete sleeping VM snapshot & finish job'
            : 'Push branch to GitHub & delete throwaway VM';
      finishBtn.addEventListener('click', function () {
        sendJobControlAction(roomId, rootId, sessionId, 'finish');
      });
      controls.appendChild(finishBtn);
    }

    var stopTarget = swarmId || sessionId;
    var showStop = Boolean(
      stopTarget &&
        (swarmId || !vmLive
          ? uiState === 'running' || uiState === 'waiting' || uiState === 'paused'
          : uiState === 'running')
    );
    if (showStop) {
      var stopBtn = document.createElement('button');
      stopBtn.type = 'button';
      stopBtn.className = 'pt-job-btn';
      stopBtn.setAttribute('data-pt-job-action', 'stop');
      stopBtn.setAttribute('data-danger', '1');
      stopBtn.disabled = busy;
      stopBtn.textContent = 'Stop';
      stopBtn.addEventListener('click', function () {
        sendJobControlAction(roomId, rootId, stopTarget, 'stop');
      });
      controls.appendChild(stopBtn);
    }

    if (controls.children.length > 0) {
      bar.appendChild(controls);
    }
    return bar;
  }

  function syncJobElapsedTicker() {
    if (threadUiState.jobTimerId) {
      clearInterval(threadUiState.jobTimerId);
      threadUiState.jobTimerId = null;
    }
    if (!threadUiState.open || threadUiState.mode !== 'thread' || !threadUiState.roomId || !threadUiState.rootId) {
      return;
    }
    var job = getJobStateForThread(threadUiState.roomId, threadUiState.rootId);
    var st = normalizedJobUiState(job);
    var vmLive = Boolean(
      job &&
        job.vm &&
        (job.vm === true ||
          (typeof job.vm === 'object' &&
            job.vm.state !== 'deleted' &&
            job.vm.state !== 'reaped' &&
            job.vm.state !== 'stopped'))
    );
    if (job && (st === 'running' || st === 'waiting' || vmLive) && typeof job.started_at === 'number') {
      var t = setInterval(function () {
        renderMountedThreadSlots(true);
      }, 15000);
      if (t && typeof t.unref === 'function') t.unref();
      threadUiState.jobTimerId = t;
    }
  }

  /* ---- Render React-owned `[data-pewter-{topbar,create,list}-slot]` -------- */

  function activeThreadTitleAndCount(roomId, rootId) {
    var autoTitle = '';
    var count = 0;
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    var th = room && typeof room.getThread === 'function' ? room.getThread(rootId) : null;
    if (th) {
      if (th.rootEvent) autoTitle = extractThreadTitle(th.rootEvent);
      if (typeof th.length === 'number') count = Math.max(0, th.length);
      else if (typeof th.replyCount === 'number') count = Math.max(0, th.replyCount);
    }
    var rec = roomThreadsCache.get(roomId);
    if (rec && rec.items) {
      for (var i = 0; i < rec.items.length; i += 1) {
        if (rec.items[i].rootId === rootId) {
          if (!autoTitle) autoTitle = rec.items[i].autoTitle || rec.items[i].title;
          count = Math.max(count, rec.items[i].count || 0);
          break;
        }
      }
    }
    if (!autoTitle && threadUiState.rootEvent) {
      autoTitle = extractThreadTitle(threadUiState.rootEvent);
    }
    var tMeta = getThreadMeta(roomId, rootId);
    var customTitle = (tMeta && tMeta.title) || '';
    var archived = Boolean(tMeta && tMeta.archived);
    var resolvedAuto = autoTitle || 'Thread';
    return {
      title: customTitle || resolvedAuto,
      autoTitle: resolvedAuto,
      customTitle: customTitle,
      archived: archived,
      count: count,
    };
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

  function rememberThreadPinIds(roomId, rootId, content) {
    if (!roomId || !rootId || rootId.charAt(0) !== '$') return;
    var m = roomThreadPinIdsCache.get(roomId);
    if (!m) {
      m = new Map();
      roomThreadPinIdsCache.set(roomId, m);
    }
    var list = Array.isArray(content && content.pinned)
      ? content.pinned.filter(function (x) {
          return typeof x === 'string' && x.charAt(0) === '$';
        })
      : [];
    m.set(rootId, list);
    roomThreadPinsFetched.add(roomId + '|' + rootId);
    var rec = roomThreadsCache.get(roomId);
    if (rec && rec.replyToRoot) {
      for (var i = 0; i < list.length; i += 1) {
        rec.replyToRoot.set(list[i], rootId);
      }
    }
  }

  function ensureThreadPinsForThread(roomId, rootId, force) {
    if (!roomId || !rootId || rootId.charAt(0) !== '$' || !storedAccessToken()) {
      return Promise.resolve([]);
    }
    var key = roomId + '|' + rootId;
    if (!force && roomThreadPinsInflight.has(key)) {
      return roomThreadPinsInflight.get(key);
    }
    var p = mxFetchJson(
      '/_matrix/client/v3/rooms/' +
        encodeURIComponent(roomId) +
        '/state/' +
        encodeURIComponent(THREAD_PINS_STATE_TYPE) +
        '/' +
        encodeURIComponent(rootId)
    )
      .catch(function () {
        return { pinned: [] };
      })
      .then(function (data) {
        rememberThreadPinIds(roomId, rootId, data);
        var rm = roomThreadPinIdsCache.get(roomId);
        var ids = (rm && rm.get(rootId)) || [];
        return Promise.all(
          ids.map(function (eid) {
            return fetchSingleEventCached(roomId, eid);
          })
        );
      })
      .then(function (evs) {
        roomThreadPinsInflight.delete(key);
        renderMountedThreadSlots(true);
        return evs;
      })
      .catch(function () {
        roomThreadPinsInflight.delete(key);
        return [];
      });
    roomThreadPinsInflight.set(key, p);
    return p;
  }

  function resolveThreadPinnedEvents(roomId, rootId, rec) {
    if (!roomId || !rootId) return [];
    var ids = null;
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room && room.currentState && typeof room.currentState.getStateEvents === 'function') {
      var stEv = room.currentState.getStateEvents(THREAD_PINS_STATE_TYPE, rootId);
      var stContent = stEv && typeof stEv.getContent === 'function' ? stEv.getContent() : null;
      if (stContent && Array.isArray(stContent.pinned)) {
        ids = stContent.pinned.filter(function (x) {
          return typeof x === 'string' && x.charAt(0) === '$';
        });
        rememberThreadPinIds(roomId, rootId, { pinned: ids });
      }
    }
    if (!ids) {
      var rm = roomThreadPinIdsCache.get(roomId);
      if (rm && rm.has(rootId)) {
        ids = rm.get(rootId) || [];
      }
    }
    var key = roomId + '|' + rootId;
    if (!ids && !roomThreadPinsFetched.has(key) && !roomThreadPinsInflight.has(key)) {
      ensureThreadPinsForThread(roomId, rootId, false);
    }

    var ordered = [];
    var seen = new Set();
    var missingIds = [];
    if (Array.isArray(ids)) {
      for (var i = ids.length - 1; i >= 0; i -= 1) {
        var eid = ids[i];
        if (!eid || seen.has(eid)) continue;
        seen.add(eid);
        var cachedEv = eventByIdCache.get(roomId + '|' + eid);
        var liveEv =
          !cachedEv && room && typeof room.findEventById === 'function'
            ? room.findEventById(eid)
            : null;
        if (cachedEv) {
          if (!(cachedEv.unsigned && cachedEv.unsigned.redacted_because)) {
            ordered.push(cachedEv);
          }
        } else if (liveEv) {
          ordered.push({
            event_id: eid,
            sender: typeof liveEv.getSender === 'function' ? liveEv.getSender() : liveEv.sender,
            origin_server_ts:
              typeof liveEv.getTs === 'function' ? liveEv.getTs() : liveEv.origin_server_ts,
            content: effectiveEventRecord(liveEv).content,
          });
        } else {
          missingIds.push(eid);
        }
      }
    }
    if (missingIds.length > 0 && !roomThreadPinsInflight.has(key)) {
      var mp = Promise.all(
        missingIds.map(function (eid) {
          return fetchSingleEventCached(roomId, eid);
        })
      ).then(function () {
        roomThreadPinsInflight.delete(key);
        renderMountedThreadSlots(true);
      });
      roomThreadPinsInflight.set(key, mp);
    }

    var legacy = (rec && rec.threadPinsByRoot && rec.threadPinsByRoot.get(rootId)) || [];
    for (var j = 0; j < legacy.length; j += 1) {
      var lev = legacy[j];
      if (lev && lev.event_id && !seen.has(lev.event_id)) {
        seen.add(lev.event_id);
        ordered.push(lev);
      }
    }
    return ordered;
  }

  function unpinThreadEvent(roomId, rootId, eventId) {
    if (!roomId || !rootId || !eventId) return;
    var statePath =
      '/_matrix/client/v3/rooms/' +
      encodeURIComponent(roomId) +
      '/state/' +
      encodeURIComponent(THREAD_PINS_STATE_TYPE) +
      '/' +
      encodeURIComponent(rootId);
    mxFetchJson(statePath)
      .catch(function () {
        return { pinned: [] };
      })
      .then(function (cur) {
        var list = Array.isArray(cur && cur.pinned) ? cur.pinned.slice() : [];
        var next = list.filter(function (x) {
          return x !== eventId;
        });
        if (next.length !== list.length) {
          rememberThreadPinIds(roomId, rootId, { pinned: next });
          return mxFetchJson(statePath, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ pinned: next }),
          });
        }
        return unpinRoomEvent(roomId, eventId);
      })
      .then(function () {
        threadUiState.error = '';
        renderMountedThreadSlots(true);
        invalidateRoomThreads(roomId, true);
      })
      .catch(function (err) {
        threadUiState.error =
          err && err.status === 403
            ? 'Moderator permission required to update thread pins.'
            : (err && err.message) || 'Could not unpin message.';
        renderMountedThreadSlots(true);
      });
  }

  function isThreadPinCollapsed(rootId) {
    try {
      return window.localStorage.getItem('pewter_thread_pin_collapsed:' + rootId) === '1';
    } catch (_e) {
      return false;
    }
  }

  function setThreadPinCollapsed(rootId, collapsed) {
    try {
      if (collapsed) {
        window.localStorage.setItem('pewter_thread_pin_collapsed:' + rootId, '1');
      } else {
        window.localStorage.removeItem('pewter_thread_pin_collapsed:' + rootId);
      }
    } catch (_e) {}
  }

  function livePinnedEventBody(roomId, pev) {
    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    var liveEv =
      room && pev && pev.event_id && typeof room.findEventById === 'function'
        ? room.findEventById(pev.event_id)
        : null;
    var eff = effectiveEventRecord(liveEv || pev).content;
    return stripFallbackQuotePlain(eff.body || '').trim();
  }

  function appendInlineMarkdownDom(parent, text) {
    var s = String(text || '');
    var tokenRe = /\*\*([^*]+)\*\*|`([^`]+)`/g;
    var last = 0;
    var m;
    while ((m = tokenRe.exec(s)) !== null) {
      if (m.index > last) {
        parent.appendChild(document.createTextNode(s.slice(last, m.index)));
      }
      if (m[1] !== undefined) {
        var strong = document.createElement('strong');
        strong.appendChild(document.createTextNode(m[1]));
        parent.appendChild(strong);
      } else if (m[2] !== undefined) {
        var code = document.createElement('code');
        code.appendChild(document.createTextNode(m[2]));
        parent.appendChild(code);
      }
      last = m.index + m[0].length;
    }
    if (last < s.length) {
      parent.appendChild(document.createTextNode(s.slice(last)));
    }
  }

  function unpinRoomEvent(roomId, eventId) {
    if (!roomId || !eventId) return;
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
        var next = list.filter(function (x) {
          return x !== eventId;
        });
        if (next.length === list.length) return null;
        return mxFetchJson(
          '/_matrix/client/v3/rooms/' +
            encodeURIComponent(roomId) +
            '/state/m.room.pinned_events/',
          {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ pinned: next }),
          }
        );
      })
      .then(function () {
        threadUiState.error = '';
        invalidateRoomThreads(roomId, true);
      })
      .catch(function (err) {
        threadUiState.error =
          err && err.status === 403
            ? 'Moderator permission required to update pinned messages.'
            : (err && err.message) || 'Could not unpin message.';
        renderMountedThreadSlots(true);
      });
  }

  function buildThreadPinsBarDom(roomId, rootId, threadPins) {
    var collapsed = isThreadPinCollapsed(rootId);
    var settings = cinnySettings();
    var bar = document.createElement('div');
    bar.className = 'pt-pin-bar';
    bar.setAttribute('data-pt-thread-pins', '1');

    var topEv = threadPins[0];
    var topBody = livePinnedEventBody(roomId, topEv);
    var firstLine = (topBody.split('\n')[0] || 'Pinned status')
      .replace(/^#{1,6}\s+/, '')
      .replace(/\*\*([^*]+)\*\*/g, '$1')
      .replace(/`([^`]+)`/g, '$1')
      .trim();

    // Collapsed: one line with the pin's first line. Expanded: the head only labels the banner
    // (the body already shows the text), so nothing is said twice.
    var single = threadPins.length === 1;
    bar.setAttribute('data-expanded', collapsed ? '0' : '1');
    var topWhen = formatLocalTime(topEv && topEv.origin_server_ts, settings);
    var topByline = senderLabel(roomId, topEv && topEv.sender) + (topWhen ? ' · ' + topWhen : '');

    var head = document.createElement('div');
    head.className = 'pt-pin-head';

    var ico = document.createElement('span');
    ico.className = 'pt-pin-ico';
    ico.setAttribute('aria-hidden', 'true');
    ico.innerHTML = ptIcon(ICON_PIN_FILLED, '');
    head.appendChild(ico);

    var lead = document.createElement('span');
    lead.className = 'pt-pin-lead';
    lead.setAttribute('data-pt-pin-lead', '1');
    if (collapsed) {
      lead.textContent = firstLine;
      lead.title = firstLine;
    } else {
      lead.textContent = single ? 'Pinned' : threadPins.length + ' pinned messages';
    }
    head.appendChild(lead);

    var meta = document.createElement('span');
    meta.className = 'pt-pin-meta';
    meta.textContent = single ? topByline : collapsed ? '+' + (threadPins.length - 1) + ' more' : '';
    head.appendChild(meta);

    var headActions = document.createElement('span');
    headActions.className = 'pt-pin-actions';
    var buildUnpinBtn = function (eventId) {
      var unpinBtn = document.createElement('button');
      unpinBtn.type = 'button';
      unpinBtn.className = 'pt-pin-unpin';
      unpinBtn.setAttribute('data-pt-unpin-event', eventId);
      unpinBtn.title = 'Unpin message';
      unpinBtn.textContent = 'Unpin';
      unpinBtn.addEventListener('click', function () {
        unpinThreadEvent(roomId, rootId, eventId);
      });
      return unpinBtn;
    };
    if (!collapsed && single && topEv && topEv.event_id) {
      headActions.appendChild(buildUnpinBtn(topEv.event_id));
    }

    var toggleBtn = document.createElement('button');
    toggleBtn.type = 'button';
    toggleBtn.className = 'pt-pin-toggle';
    toggleBtn.setAttribute('data-pt-pin-toggle', '1');
    toggleBtn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    toggleBtn.title = collapsed ? 'Show pinned status' : 'Hide pinned status';
    toggleBtn.textContent = collapsed ? 'Show' : 'Hide';
    var toggleIco = document.createElement('span');
    toggleIco.setAttribute('aria-hidden', 'true');
    toggleIco.innerHTML = ptIcon(ICON_CHEVRON_BOTTOM, '');
    toggleBtn.appendChild(toggleIco);
    toggleBtn.addEventListener('click', function () {
      setThreadPinCollapsed(rootId, !isThreadPinCollapsed(rootId));
      renderMountedThreadSlots(true);
    });
    headActions.appendChild(toggleBtn);
    head.appendChild(headActions);
    bar.appendChild(head);

    if (!collapsed) {
      var bodyWrap = document.createElement('div');
      bodyWrap.className = 'pt-pin-body';
      bodyWrap.setAttribute('data-pt-pin-body', '1');

      for (var i = 0; i < threadPins.length; i += 1) {
        (function (pev, idx) {
          var entry = document.createElement('div');
          entry.className = 'pt-pin-entry';
          entry.setAttribute('data-pt-pin-event', pev.event_id || '');

          if (!single) {
            var entryTop = document.createElement('div');
            entryTop.className = 'pt-pin-entry-top';
            var who = document.createElement('span');
            who.className = 'pt-pin-entry-who';
            var wTime = formatLocalTime(pev.origin_server_ts, settings);
            who.textContent = senderLabel(roomId, pev.sender) + (wTime ? ' · ' + wTime : '');
            entryTop.appendChild(who);
            if (pev.event_id) entryTop.appendChild(buildUnpinBtn(pev.event_id));
            entry.appendChild(entryTop);
          }

          var fullText = livePinnedEventBody(roomId, pev);
          var lines = fullText ? fullText.split('\n') : [];
          for (var li = 0; li < lines.length; li += 1) {
            var rawLine = lines[li];
            if (!rawLine.trim()) continue;
            var bulletM = rawLine.match(/^\s*[-*]\s+([\s\S]+)$/);
            var lineDiv = document.createElement('div');
            lineDiv.className = bulletM ? 'pt-pin-bullet' : 'pt-pin-line';
            appendInlineMarkdownDom(lineDiv, bulletM ? bulletM[1] : rawLine);
            entry.appendChild(lineDiv);
          }
          bodyWrap.appendChild(entry);
        })(threadPins[i], i);
      }
      bar.appendChild(bodyWrap);
    }

    return bar;
  }

  function renderTopbarSlot(slotEl, roomId, force) {
    if (!slotEl) return;
    if (!threadUiState.open || threadUiState.roomId !== roomId) {
      slotEl.innerHTML = '';
      return;
    }
    var mode = threadUiState.mode;
    var rootId = threadUiState.rootId || '';
    var roomLabel = roomDisplayLabel(roomId);
    var rec = roomThreadsCache.get(roomId);
    var isPinned = !!(mode === 'thread' && rec && rec.pinnedSet && rec.pinnedSet.has(rootId));
    var threadPins = mode === 'thread' ? resolveThreadPinnedEvents(roomId, rootId, rec) : [];
    var pinCollapsed = mode === 'thread' && rootId ? isThreadPinCollapsed(rootId) : false;
    var pinSig =
      threadPins
        .map(function (pev) {
          return (pev.event_id || '') + ':' + livePinnedEventBody(roomId, pev).length;
        })
        .join(',') + (pinCollapsed ? '|c1' : '|c0');
    var tc =
      mode === 'thread'
        ? activeThreadTitleAndCount(roomId, rootId)
        : { title: '', autoTitle: '', customTitle: '', archived: false, count: 0 };
    var isRenaming = !!(mode === 'thread' && rootId && threadUiState.renamingRootId === rootId);
    var job = mode === 'thread' ? getJobStateForThread(roomId, rootId) : null;
    if (job) loadJobsProjectsForRoom(roomId);
    var topProjRec = roomProjectsCache.get(roomId);
    var canAdminTop = !topProjRec || topProjRec.canPickFolder !== false;
    var jobUi = job ? normalizedJobUiState(job) : '';
    var jobMetrics = job ? formatJobMetricsSummary(job, jobUi) : '';
    var errMsg = threadUiState.error || threadUiState.jobError || '';
    var allItems = (rec && rec.items) || [];
    var listActiveTotal = 0;
    var listArchivedTotal = 0;
    for (var li = 0; li < allItems.length; li += 1) {
      if (allItems[li].archived) listArchivedTotal += 1;
      else listActiveTotal += 1;
    }
    var busyJob = job ? roomJobsInflight.has(roomId + '|' + rootId) : false;

    var jobFolder = job ? String(job.cwd || job.folder || job.path || '') : '';
    var jobVmInfo = job ? formatJobVmInfo(job) : null;
    var jobBackendInfo = job ? formatJobBackendInfo(job) : null;
    var jobModelId = job && typeof job.model === 'string' ? job.model : '';
    var jobCrewSig = job
      ? collectJobCrewEntries(job, jobUi)
          .map(function (c) {
            return [c.name, c.mxid, c.model, c.state].join(':');
          })
          .join(',')
      : '';
    var sig = [
      mode,
      roomId,
      rootId,
      roomLabel,
      isPinned ? 'p1' : 'p0',
      tc.archived ? 'ar1' : 'ar0',
      isRenaming ? 'rn1' : 'rn0',
      threadUiState.metaBusy ? 'mb1' : 'mb0',
      pinSig,
      tc.title,
      tc.customTitle,
      tc.count,
      listActiveTotal,
      listArchivedTotal,
      jobUi,
      jobMetrics,
      jobCrewSig,
      jobFolder,
      jobVmInfo ? jobVmInfo.sig : '',
      jobBackendInfo ? jobBackendInfo.id : '',
      jobModelId,
      topProjRec && topProjRec.loaded ? 'pl1' : 'pl0',
      canAdminTop ? 'adm1' : 'adm0',
      busyJob ? 'b1' : 'b0',
      errMsg,
    ].join('|');
    if (!force && threadUiState.topbarSig === sig && slotEl.children.length > 0) return;
    threadUiState.topbarSig = sig;
    var hadRenameFocus = !!(
      document.activeElement &&
      document.activeElement.getAttribute &&
      document.activeElement.getAttribute('data-pt-rename-input') === '1'
    );

    ensureThreadStyles();
    var wrap = document.createElement('div');
    wrap.className = 'pt-topbar-wrap';
    wrap.setAttribute('data-pewter-ui', '1');

    var head = document.createElement('div');
    head.className = 'pt-drawer-head';

    var backBtn = document.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'pt-icon-btn';
    backBtn.setAttribute('data-pt-back', '1');
    var backLabel = threadUiState.fromList && mode !== 'list' ? 'All threads' : 'Back to ' + roomLabel;
    backBtn.title = backLabel;
    backBtn.setAttribute('aria-label', backLabel);
    backBtn.innerHTML = ptIcon(ICON_ARROW_LEFT, '');
    backBtn.addEventListener('click', function () {
      if (threadUiState.fromList && mode !== 'list' && threadUiState.roomId) {
        openThreadListDrawer(threadUiState.roomId);
      } else {
        closeThreadDrawer();
      }
    });
    head.appendChild(backBtn);

    if (mode !== 'list') {
      var av = document.createElement('span');
      av.className = 'pt-avatar pt-head-avatar';
      av.setAttribute('aria-hidden', 'true');
      av.innerHTML = ptIcon(ICON_THREAD, 'pt-ico-100');
      head.appendChild(av);
    }

    var titles = document.createElement('div');
    titles.className = 'pt-drawer-titles';
    var titleEl = document.createElement('span');
    titleEl.className = 'pt-drawer-title';
    titleEl.setAttribute('data-pt-title', '1');
    var subEl = document.createElement('span');
    subEl.className = 'pt-drawer-sub';
    subEl.setAttribute('data-pt-sub', '1');
    var renameInputEl = null;

    var beginRename = function () {
      if (mode !== 'thread' || !rootId) return;
      threadUiState.renamingRootId = rootId;
      threadUiState.renameDraft = tc.customTitle || tc.title;
      threadUiState.renameFocusPending = true;
      renderMountedThreadSlots(true);
    };

    if (mode === 'list') {
      titleEl.textContent = 'Threads';
      var listSummary =
        listActiveTotal > 0 || listArchivedTotal > 0
          ? (listActiveTotal === 1 ? '1 active' : listActiveTotal + ' active') +
            (listArchivedTotal > 0 ? ' · ' + listArchivedTotal + ' archived' : '')
          : '';
      if (listArchivedTotal === 0 && listActiveTotal > 0) {
        listSummary = listActiveTotal === 1 ? '1 thread' : listActiveTotal + ' threads';
      }
      renderSubtitleBreadcrumb(subEl, roomLabel, listSummary);
      titles.appendChild(titleEl);
    } else if (mode === 'create') {
      titleEl.textContent = isJobsRoom(roomId) ? 'New job thread' : 'New thread';
      renderSubtitleBreadcrumb(subEl, roomLabel, '');
      titles.appendChild(titleEl);
    } else if (isRenaming) {
      var rForm = document.createElement('form');
      rForm.className = 'pt-rename-form';
      rForm.setAttribute('data-pt-rename-form', '1');
      var rInput = document.createElement('input');
      rInput.type = 'text';
      rInput.className = 'pt-rename-input';
      rInput.setAttribute('data-pt-rename-input', '1');
      rInput.setAttribute('maxlength', '160');
      rInput.setAttribute('aria-label', 'Thread title');
      rInput.placeholder = tc.autoTitle || 'Thread title';
      rInput.value = threadUiState.renameDraft;
      rInput.disabled = !!threadUiState.metaBusy;
      renameInputEl = rInput;

      var commitRename = function (nextVal) {
        var cleaned = String(nextVal || '').replace(/\s+/g, ' ').trim().slice(0, 160);
        if (!tc.customTitle && cleaned === tc.autoTitle) cleaned = '';
        threadUiState.renamingRootId = null;
        threadUiState.renameDraft = '';
        threadUiState.renameFocusPending = false;
        if (cleaned === (tc.customTitle || '')) {
          renderMountedThreadSlots(true);
          return;
        }
        putThreadMeta(roomId, rootId, { title: cleaned }).catch(function () {});
      };
      var cancelRename = function () {
        threadUiState.renamingRootId = null;
        threadUiState.renameDraft = '';
        threadUiState.renameFocusPending = false;
        renderMountedThreadSlots(true);
      };

      rInput.addEventListener('input', function () {
        threadUiState.renameDraft = rInput.value;
      });
      rInput.addEventListener('keydown', function (ev) {
        if (!ev) return;
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          cancelRename();
        } else if (ev.key === 'Enter') {
          ev.preventDefault();
          ev.stopPropagation();
          commitRename(rInput.value);
        }
      });
      rForm.addEventListener('submit', function (ev) {
        if (ev && ev.preventDefault) ev.preventDefault();
        commitRename(rInput.value);
      });

      var rSave = document.createElement('button');
      rSave.type = 'submit';
      rSave.className = 'pt-job-btn';
      rSave.setAttribute('data-pt-rename-save', '1');
      rSave.disabled = !!threadUiState.metaBusy;
      rSave.textContent = 'Save';

      rForm.appendChild(rInput);
      rForm.appendChild(rSave);
      if (tc.customTitle) {
        var rReset = document.createElement('button');
        rReset.type = 'button';
        rReset.className = 'pt-job-btn';
        rReset.setAttribute('data-pt-rename-reset', '1');
        rReset.disabled = !!threadUiState.metaBusy;
        rReset.title = 'Restore automatic title from first message';
        rReset.textContent = 'Reset';
        rReset.addEventListener('click', function () {
          commitRename('');
        });
        rForm.appendChild(rReset);
      }
      var rCancel = document.createElement('button');
      rCancel.type = 'button';
      rCancel.className = 'pt-job-btn';
      rCancel.setAttribute('data-pt-rename-cancel', '1');
      rCancel.disabled = !!threadUiState.metaBusy;
      rCancel.textContent = 'Cancel';
      rCancel.addEventListener('click', function () {
        cancelRename();
      });
      rForm.appendChild(rCancel);
      titles.appendChild(rForm);
      renderSubtitleBreadcrumb(
        subEl,
        roomLabel,
        (tc.archived ? 'Archived · ' : '') + replyCountLabel(tc.count)
      );
    } else {
      titleEl.textContent = tc.title;
      titleEl.title = 'Double-click to rename thread';
      titleEl.addEventListener('dblclick', function () {
        beginRename();
      });
      titles.appendChild(titleEl);
      renderSubtitleBreadcrumb(
        subEl,
        roomLabel,
        (tc.archived ? 'Archived · ' : '') + replyCountLabel(tc.count)
      );
      if (tc.archived) {
        var archPill = document.createElement('span');
        archPill.className = 'pt-archived-pill';
        archPill.setAttribute('data-pt-archived-badge', '1');
        archPill.textContent = 'Archived';
        subEl.appendChild(archPill);
      }
    }
    titles.appendChild(subEl);
    head.appendChild(titles);

    var actions = document.createElement('div');
    actions.className = 'pt-drawer-actions';

    if (mode !== 'list') {
      var allBtn = document.createElement('button');
      allBtn.type = 'button';
      allBtn.className = 'pt-icon-btn';
      allBtn.setAttribute('data-pt-list-btn', '1');
      allBtn.title = 'All threads';
      allBtn.setAttribute('aria-label', 'All threads');
      allBtn.innerHTML = ptIcon(ICON_THREAD, '');
      allBtn.addEventListener('click', function () {
        openThreadListDrawer(roomId);
      });
      actions.appendChild(allBtn);
    }

    if (mode === 'list') {
      var newBtn = document.createElement('button');
      newBtn.type = 'button';
      newBtn.className = 'pt-icon-btn';
      newBtn.setAttribute('data-pt-new', '1');
      newBtn.title = 'New thread';
      newBtn.setAttribute('aria-label', 'New thread');
      newBtn.innerHTML = ptIcon(ICON_THREAD_PLUS, '');
      newBtn.addEventListener('click', function () {
        openNewThreadCreator(roomId, null, true);
      });
      actions.appendChild(newBtn);
    }

    if (mode === 'thread') {
      var renameBtn = document.createElement('button');
      renameBtn.type = 'button';
      renameBtn.className = 'pt-icon-btn';
      renameBtn.setAttribute('data-pt-rename', '1');
      renameBtn.setAttribute('aria-pressed', isRenaming ? 'true' : 'false');
      renameBtn.title = 'Rename thread';
      renameBtn.setAttribute('aria-label', 'Rename thread');
      renameBtn.innerHTML = ptIcon(ICON_EDIT, '');
      renameBtn.addEventListener('click', function () {
        if (threadUiState.renamingRootId === rootId) {
          threadUiState.renamingRootId = null;
          threadUiState.renameDraft = '';
          threadUiState.renameFocusPending = false;
          renderMountedThreadSlots(true);
        } else {
          beginRename();
        }
      });
      actions.appendChild(renameBtn);

      var pinBtn = document.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'pt-icon-btn';
      pinBtn.setAttribute('data-pt-pin', '1');
      pinBtn.setAttribute('aria-pressed', isPinned ? 'true' : 'false');
      pinBtn.title = isPinned ? 'Unpin thread' : 'Pin thread';
      pinBtn.setAttribute('aria-label', pinBtn.title);
      pinBtn.innerHTML = ptIcon(isPinned ? ICON_PIN_FILLED : ICON_PIN, '');
      pinBtn.addEventListener('click', function () {
        toggleActiveThreadPin();
      });
      actions.appendChild(pinBtn);

      var archiveBtn = document.createElement('button');
      archiveBtn.type = 'button';
      archiveBtn.className = 'pt-icon-btn';
      archiveBtn.setAttribute('data-pt-archive', '1');
      archiveBtn.setAttribute('aria-pressed', tc.archived ? 'true' : 'false');
      archiveBtn.title = tc.archived ? 'Unarchive thread' : 'Archive thread';
      archiveBtn.setAttribute('aria-label', archiveBtn.title);
      archiveBtn.innerHTML = ptIcon(tc.archived ? ICON_UNARCHIVE : ICON_ARCHIVE, '');
      archiveBtn.addEventListener('click', function () {
        var nextArch = !tc.archived;
        var returnToList = nextArch && threadUiState.fromList;
        putThreadMeta(roomId, rootId, { archived: nextArch })
          .then(function () {
            if (nextArch) {
              if (returnToList) {
                openThreadListDrawer(roomId);
              } else if (threadUiState.open && threadUiState.rootId === rootId) {
                closeThreadDrawer();
              }
            }
          })
          .catch(function () {});
      });
      actions.appendChild(archiveBtn);
    }

    var closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'pt-icon-btn';
    closeBtn.setAttribute('data-pt-close', '1');
    closeBtn.title = 'Back to channel (Esc)';
    closeBtn.setAttribute('aria-label', 'Back to channel');
    closeBtn.innerHTML = ptIcon(ICON_CROSS, '');
    closeBtn.addEventListener('click', function () {
      closeThreadDrawer();
    });
    actions.appendChild(closeBtn);
    head.appendChild(actions);
    wrap.appendChild(head);

    if (job) {
      wrap.appendChild(buildJobHeaderBarDom(roomId, rootId, job));
    }

    if (threadPins.length > 0) {
      wrap.appendChild(buildThreadPinsBarDom(roomId, rootId, threadPins));
    }

    if (errMsg) {
      var errDiv = document.createElement('div');
      errDiv.className = 'pt-head-err';
      errDiv.textContent = errMsg;
      wrap.appendChild(errDiv);
    }

    slotEl.innerHTML = '';
    slotEl.appendChild(wrap);
    if (isRenaming && renameInputEl && (threadUiState.renameFocusPending || hadRenameFocus)) {
      var selectAll = threadUiState.renameFocusPending;
      threadUiState.renameFocusPending = false;
      if (typeof renameInputEl.focus === 'function') renameInputEl.focus();
      if (selectAll && typeof renameInputEl.select === 'function') renameInputEl.select();
    }
  }

  function renderCreateSlot(slotEl, roomId) {
    if (!slotEl) return;
    if (!threadUiState.open || threadUiState.mode !== 'create' || threadUiState.roomId !== roomId) {
      slotEl.innerHTML = '';
      return;
    }
    var roomLabel = roomDisplayLabel(roomId);
    var jobsRoom = isJobsRoom(roomId);
    if (jobsRoom) loadJobsProjectsForRoom(roomId);
    var projInfo = roomProjectsCache.get(roomId) || {
      projects: [{ name: 'ligand', folder: '~/src/ligand' }],
      canPickFolder: true,
    };
    var dirKey = roomId + '|' + threadUiState.folderBrowsePath;
    if (jobsRoom && threadUiState.folderBrowserOpen && projInfo.canPickFolder) {
      loadJobsDirsForRoom(roomId, threadUiState.folderBrowsePath);
    }
    var dirRec = roomDirsCache.get(dirKey);
    var sig = [
      roomId,
      roomLabel,
      jobsRoom ? 'jobs' : 'std',
      threadUiState.selectedFolder,
      threadUiState.selectedVm ? 'vm1' : 'vm0',
      threadUiState.selectedVmSize,
      threadUiState.selectedBackend,
      threadUiState.selectedModel,
      threadUiState.folderBrowserOpen ? 'fb1' : 'fb0',
      threadUiState.folderBrowsePath,
      JSON.stringify(projInfo.projects),
      JSON.stringify(projInfo.backends || null),
      JSON.stringify(projInfo.vmSizes || null),
      dirRec ? JSON.stringify(dirRec) : '',
    ].join('|');
    if (threadUiState.createSig === sig && slotEl.children.length > 0) return;
    threadUiState.createSig = sig;

    ensureThreadStyles();
    var wrap = document.createElement('div');
    wrap.className = 'pt-create-wrap';
    wrap.setAttribute('data-pewter-ui', '1');

    var card = document.createElement('div');
    card.className = 'pt-empty';
    if (jobsRoom) {
      // One flat card: a label column and a control column per row (no boxes inside boxes).
      card.className = 'pt-empty pt-job-form';
      var formHead = document.createElement('div');
      formHead.className = 'pt-form-head';
      var formTitle = document.createElement('span');
      formTitle.className = 'pt-empty-title';
      formTitle.textContent = 'Start a job in ' + roomLabel;
      var formSub = document.createElement('span');
      formSub.className = 'pt-form-sub';
      formSub.textContent = 'Choose how it runs, then write your prompt below.';
      formHead.appendChild(formTitle);
      formHead.appendChild(formSub);
      card.appendChild(formHead);

      var addFormRow = function (labelText, hookAttr) {
        var row = document.createElement('div');
        row.className = 'pt-form-row';
        row.setAttribute(hookAttr, '1');
        var rowLabel = document.createElement('span');
        rowLabel.className = 'pt-form-label';
        rowLabel.textContent = labelText;
        var ctl = document.createElement('div');
        ctl.className = 'pt-form-ctl';
        row.appendChild(rowLabel);
        row.appendChild(ctl);
        card.appendChild(row);
        return ctl;
      };
      var addFormHint = function (ctl, text) {
        var hint = document.createElement('span');
        hint.className = 'pt-form-hint';
        hint.textContent = text;
        ctl.appendChild(hint);
        return hint;
      };
      var addChipGroup = function (ctl) {
        var group = document.createElement('div');
        group.className = 'pt-starter-chips';
        ctl.appendChild(group);
        return group;
      };

      var projCtl = addFormRow('Project', 'data-pt-project-picker');
      var chips = addChipGroup(projCtl);
      (projInfo.projects || []).forEach(function (item) {
        var proj = typeof item === 'string' ? item : String((item && item.name) || 'ligand');
        var pFolder = item && typeof item === 'object' && item.folder ? String(item.folder) : '';
        var chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'pt-starter-chip pt-proj-chip';
        chip.setAttribute('data-pt-starter-project', proj);
        chip.title = 'Insert @ligand:' + proj + ' into your message';
        var chipName = document.createElement('span');
        chipName.textContent = '@ligand:' + proj;
        chip.appendChild(chipName);
        if (pFolder) {
          var chipFolder = document.createElement('span');
          chipFolder.className = 'pt-chip-sub';
          chipFolder.textContent = pFolder;
          chip.appendChild(chipFolder);
        }
        chip.addEventListener('click', function () {
          var suffix = threadUiState.selectedBackend ? ' ' + threadUiState.selectedBackend + ' ' : ' ';
          insertDictatedText('@ligand:' + proj + suffix, { submit: false });
        });
        chips.appendChild(chip);
      });

      var defaultProjObj =
        projInfo && Array.isArray(projInfo.projects) && projInfo.projects[0] && typeof projInfo.projects[0] === 'object'
          ? projInfo.projects[0]
          : null;
      var projSandboxed = Boolean(defaultProjObj && defaultProjObj.sandbox === true);
      var projCanVm = Boolean(!defaultProjObj || defaultProjObj.has_vm !== false);
      var bkChips = addChipGroup(addFormRow('Backend', 'data-pt-backend-picker'));
      var sandboxLocked = Boolean(threadUiState.selectedFolder || (projSandboxed && !projCanVm));
      var sandboxLockReason = threadUiState.selectedFolder
        ? 'Claude Code & Antigravity cannot combine with a custom ~/ folder sandbox'
        : 'This sandboxed project requires Throwaway VM for Claude Code & Antigravity';
      [
        { id: '', label: 'Default' },
        { id: 'cc', label: 'Claude Code', unsandboxedOnly: true },
        { id: 'agy', label: 'Antigravity', unsandboxedOnly: true },
        { id: 'native', label: 'Native' },
      ].forEach(function (opt) {
        var bBtn = document.createElement('button');
        bBtn.type = 'button';
        bBtn.className = 'pt-starter-chip';
        bBtn.setAttribute('data-pt-backend-choice', opt.id || 'default');
        var active = threadUiState.selectedBackend === opt.id;
        bBtn.setAttribute('aria-pressed', active ? 'true' : 'false');
        bBtn.textContent = opt.label;
        if (opt.unsandboxedOnly && sandboxLocked) {
          bBtn.disabled = true;
          bBtn.title = sandboxLockReason;
        }
        bBtn.addEventListener('click', function () {
          if (threadUiState.selectedBackend !== opt.id) {
            threadUiState.selectedBackend = opt.id;
            threadUiState.selectedModel = '';
          }
          if (opt.unsandboxedOnly && projSandboxed && projCanVm && !threadUiState.selectedVm) {
            threadUiState.selectedVm = true;
            threadUiState.selectedFolder = '';
            threadUiState.folderBrowserOpen = false;
          }
          renderMountedThreadSlots(true);
        });
        bkChips.appendChild(bBtn);
      });
      if (sandboxLocked) {
        // Say why two options are greyed out instead of leaving it to a hover tooltip.
        addFormHint(
          bkChips.parentNode,
          threadUiState.selectedFolder
            ? 'Claude Code and Antigravity need the project default folder or a Throwaway VM.'
            : 'Claude Code and Antigravity are unavailable for this sandboxed project.'
        ).setAttribute('data-pt-backend-lock-hint', '1');
      }

      var modelOpts = resolveBackendModelOptions(projInfo, threadUiState.selectedBackend);
      if (modelOpts.models.length > 0) {
        var mdRowCtl = addFormRow('Model', 'data-pt-model-picker');
        var mdSel = document.createElement('select');
        mdSel.className = 'pt-form-select';
        mdSel.setAttribute('data-pt-model-select', '1');
        mdSel.setAttribute('aria-label', 'Model');
        var restModels = modelOpts.defaultId
          ? modelOpts.models.filter(function (m) {
              return m.id !== modelOpts.defaultId;
            })
          : modelOpts.models;
        var defaultText = modelOpts.defaultLabel ? 'Default (' + modelOpts.defaultLabel + ')' : 'Default';
        var mdChoices = [{ id: '', label: defaultText }].concat(restModels);
        mdChoices.forEach(function (mOpt) {
          var mOptEl = document.createElement('option');
          mOptEl.value = mOpt.id;
          mOptEl.setAttribute('data-pt-model-choice', mOpt.id || 'default');
          mOptEl.textContent = mOpt.label;
          if ((threadUiState.selectedModel || '') === mOpt.id) {
            mOptEl.selected = true;
          }
          mdSel.appendChild(mOptEl);
        });
        mdSel.value = threadUiState.selectedModel || '';
        mdSel.addEventListener('change', function (ev) {
          threadUiState.selectedModel = String((ev && ev.target && ev.target.value) || '');
          renderMountedThreadSlots(true);
        });
        mdRowCtl.appendChild(mdSel);
      }

      var vmCtl = addFormRow('Runs on', 'data-pt-vm-picker');
      var vmChips = addChipGroup(vmCtl);
      [
        { vm: false, label: 'Local sandbox' },
        { vm: true, label: 'Throwaway VM' },
      ].forEach(function (opt) {
        var vmBtn = document.createElement('button');
        vmBtn.type = 'button';
        vmBtn.className = 'pt-starter-chip';
        vmBtn.setAttribute('data-pt-vm-choice', opt.vm ? 'vm' : 'local');
        if (opt.vm) vmBtn.setAttribute('data-pt-vm-toggle', '1');
        vmBtn.setAttribute('aria-pressed', threadUiState.selectedVm === opt.vm ? 'true' : 'false');
        vmBtn.textContent = opt.label;
        vmBtn.addEventListener('click', function () {
          if (threadUiState.selectedVm === opt.vm) return;
          threadUiState.selectedVm = opt.vm;
          if (threadUiState.selectedVm) {
            threadUiState.selectedFolder = '';
            threadUiState.folderBrowserOpen = false;
          } else {
            threadUiState.selectedVmSize = '';
            if (
              projSandboxed &&
              (threadUiState.selectedBackend === 'cc' || threadUiState.selectedBackend === 'agy')
            ) {
              threadUiState.selectedBackend = '';
              threadUiState.selectedModel = '';
            }
          }
          renderMountedThreadSlots(true);
        });
        vmChips.appendChild(vmBtn);
      });
      var vmHint = addFormHint(
        vmCtl,
        threadUiState.selectedVm
          ? 'Fresh cloud VM, zero-secret Git clone. Pushes to a ligand/* branch.'
          : 'Runs in the local worker sandbox.'
      );
      if (threadUiState.selectedVm) vmHint.setAttribute('data-pt-selected-vm', '1');

      if (threadUiState.selectedVm) {
        var vmSizeOpts = resolveVmSizeOptions(projInfo);
        if (vmSizeOpts.items.length > 0) {
          var szChips = addChipGroup(addFormRow('VM size', 'data-pt-vm-size-picker'));
          var activeSz = threadUiState.selectedVmSize || vmSizeOpts.defaultId;
          vmSizeOpts.items.forEach(function (sz) {
            var szBtn = document.createElement('button');
            szBtn.type = 'button';
            szBtn.className = 'pt-starter-chip';
            szBtn.setAttribute('data-pt-vm-size-choice', sz.id);
            var isPressed = activeSz === sz.id;
            szBtn.setAttribute('aria-pressed', isPressed ? 'true' : 'false');
            var szName = document.createElement('span');
            szName.textContent = sz.id;
            szBtn.appendChild(szName);
            if (sz.sub) {
              var szSub = document.createElement('span');
              szSub.className = 'pt-chip-sub';
              szSub.textContent = sz.sub;
              szBtn.appendChild(szSub);
            }
            if (sz.tooltip) szBtn.title = sz.tooltip;
            szBtn.addEventListener('click', function () {
              threadUiState.selectedVmSize = sz.id === vmSizeOpts.defaultId ? '' : sz.id;
              renderMountedThreadSlots(true);
            });
            szChips.appendChild(szBtn);
          });
        }
      }

      if (projInfo.canPickFolder && !threadUiState.selectedVm) {
        var fCtl = addFormRow('Folder', 'data-pt-folder-picker');
        if (threadUiState.selectedFolder) {
          var badge = document.createElement('span');
          badge.className = 'pt-folder-active';
          badge.setAttribute('data-pt-selected-folder', threadUiState.selectedFolder);
          badge.textContent = '~/' + threadUiState.selectedFolder;
          badge.title = 'Sandboxed to ~/' + threadUiState.selectedFolder;
          fCtl.appendChild(badge);
        } else {
          var dflt = document.createElement('span');
          dflt.className = 'pt-form-value';
          dflt.textContent = 'Project default';
          fCtl.appendChild(dflt);
        }

        var fActions = addChipGroup(fCtl);
        var toggleBtn = document.createElement('button');
        toggleBtn.type = 'button';
        toggleBtn.className = 'pt-starter-chip';
        toggleBtn.setAttribute('data-pt-folder-toggle', '1');
        toggleBtn.setAttribute('aria-expanded', threadUiState.folderBrowserOpen ? 'true' : 'false');
        toggleBtn.textContent = threadUiState.folderBrowserOpen
          ? 'Done'
          : threadUiState.selectedFolder
            ? 'Change…'
            : 'Choose folder…';
        toggleBtn.title = 'Sandbox this job to a folder under ~/';
        toggleBtn.addEventListener('click', function () {
          threadUiState.folderBrowserOpen = !threadUiState.folderBrowserOpen;
          renderMountedThreadSlots(true);
        });
        fActions.appendChild(toggleBtn);
        if (threadUiState.selectedFolder) {
          var clrBtn = document.createElement('button');
          clrBtn.type = 'button';
          clrBtn.className = 'pt-starter-chip';
          clrBtn.setAttribute('data-pt-folder-clear', '1');
          clrBtn.textContent = 'Use project default';
          clrBtn.addEventListener('click', function () {
            threadUiState.selectedFolder = '';
            renderMountedThreadSlots(true);
          });
          fActions.appendChild(clrBtn);
        }

        if (threadUiState.folderBrowserOpen) {
          var browser = document.createElement('div');
          browser.className = 'pt-folder-browser';
          var inRow = document.createElement('div');
          inRow.className = 'pt-folder-input-row';
          var field = document.createElement('label');
          field.className = 'pt-folder-field';
          var prefix = document.createElement('span');
          prefix.className = 'pt-folder-prefix';
          prefix.textContent = '~/';
          var fInput = document.createElement('input');
          fInput.type = 'text';
          fInput.className = 'pt-folder-input';
          fInput.placeholder = 'src/bio-pipeline';
          fInput.setAttribute('aria-label', 'Folder relative to ~/');
          fInput.setAttribute('spellcheck', 'false');
          fInput.value = threadUiState.selectedFolder || threadUiState.folderBrowsePath || '';
          field.appendChild(prefix);
          field.appendChild(fInput);
          var useBtn = document.createElement('button');
          useBtn.type = 'button';
          useBtn.className = 'pt-starter-chip';
          useBtn.setAttribute('data-pt-folder-apply', '1');
          useBtn.textContent = 'Use folder';
          var applyTypedFolder = function () {
            var cleaned = cleanClientRelFolder(fInput.value);
            if (cleaned) {
              threadUiState.selectedFolder = cleaned;
              if (threadUiState.selectedBackend === 'cc' || threadUiState.selectedBackend === 'agy') {
                threadUiState.selectedBackend = '';
                threadUiState.selectedModel = '';
              }
              renderMountedThreadSlots(true);
            }
          };
          useBtn.addEventListener('click', applyTypedFolder);
          fInput.addEventListener('keydown', function (ev) {
            if (ev && ev.key === 'Enter') {
              ev.preventDefault();
              applyTypedFolder();
            }
          });
          inRow.appendChild(field);
          inRow.appendChild(useBtn);
          browser.appendChild(inRow);

          var dirsRow = document.createElement('div');
          dirsRow.className = 'pt-folder-dirs';
          if (threadUiState.folderBrowsePath) {
            var upParts = threadUiState.folderBrowsePath.split('/');
            upParts.pop();
            var parentRel = upParts.join('/');
            var upBtn = document.createElement('button');
            upBtn.type = 'button';
            upBtn.className = 'pt-starter-chip';
            upBtn.setAttribute('data-pt-dir-up', '1');
            upBtn.textContent = '↑ ~/' + parentRel;
            upBtn.title = 'Up to ~/' + parentRel;
            upBtn.addEventListener('click', function () {
              threadUiState.folderBrowsePath = parentRel;
              renderMountedThreadSlots(true);
            });
            dirsRow.appendChild(upBtn);

            if (threadUiState.selectedFolder !== threadUiState.folderBrowsePath) {
              var pickCurBtn = document.createElement('button');
              pickCurBtn.type = 'button';
              pickCurBtn.className = 'pt-starter-chip';
              pickCurBtn.textContent = '✓ Use ~/' + threadUiState.folderBrowsePath;
              pickCurBtn.addEventListener('click', function () {
                threadUiState.selectedFolder = threadUiState.folderBrowsePath;
                if (threadUiState.selectedBackend === 'cc' || threadUiState.selectedBackend === 'agy') {
                  threadUiState.selectedBackend = '';
                  threadUiState.selectedModel = '';
                }
                renderMountedThreadSlots(true);
              });
              dirsRow.appendChild(pickCurBtn);
            }
          }
          if (dirRec && Array.isArray(dirRec.dirs)) {
            dirRec.dirs.forEach(function (d) {
              var dRel = cleanClientRelFolder(typeof d === 'string' ? d : (d && (d.path || d.name)) || '');
              if (!dRel) return;
              var dLabel = (d && d.name) || dRel.split('/').pop();
              var dBtn = document.createElement('button');
              dBtn.type = 'button';
              dBtn.className = 'pt-starter-chip';
              dBtn.setAttribute('data-pt-dir-entry', dRel);
              dBtn.textContent = dLabel + '/';
              dBtn.addEventListener('click', function () {
                threadUiState.folderBrowsePath = dRel;
                threadUiState.selectedFolder = dRel;
                if (threadUiState.selectedBackend === 'cc' || threadUiState.selectedBackend === 'agy') {
                  threadUiState.selectedBackend = '';
                  threadUiState.selectedModel = '';
                }
                renderMountedThreadSlots(true);
              });
              dirsRow.appendChild(dBtn);
            });
          } else if (dirRec && dirRec.error) {
            var eSpan = document.createElement('span');
            eSpan.className = 'pt-folder-err';
            eSpan.textContent = dirRec.error;
            dirsRow.appendChild(eSpan);
          }
          browser.appendChild(dirsRow);
          fCtl.appendChild(browser);
        }
      }
    } else {
      card.innerHTML =
        '<span class="pt-empty-title">Start a thread in ' +
        escapeHtml(roomLabel) +
        '</span>' +
        '<span>The first line becomes its name in the sidebar. Lead with a bold title, ' +
        'for example <code>🧭 **Topic**</code>, and send your message or attachment below.</span>';
    }
    wrap.appendChild(card);
    slotEl.innerHTML = '';
    slotEl.appendChild(wrap);
  }

  function threadListSignature(roomId, items) {
    var seenMap = loadSeenMap();
    return (
      roomId +
      '|arch=' +
      (threadUiState.showArchived ? '1' : '0') +
      '|' +
      items
        .map(function (it) {
          var j = getJobStateForThread(roomId, it.rootId);
          var jVm = j ? formatJobVmInfo(j) : null;
          var jBk = j ? formatJobBackendInfo(j) : null;
          return (
            it.rootId +
            ':' +
            (it.archived ? 'a' : 'v') +
            ':' +
            it.count +
            ':' +
            it.latestTs +
            ':' +
            (Number(seenMap[it.rootId] || 0) >= it.latestTs ? 's' : 'u') +
            ':' +
            (j ? normalizedJobUiState(j) : '') +
            ':' +
            (jVm ? jVm.sig : '') +
            ':' +
            (jBk ? jBk.id : '') +
            ':' +
            it.title
          );
        })
        .join(',')
    );
  }

  function renderListSlot(slotEl, roomId, force) {
    if (!slotEl) return;
    if (!threadUiState.open || threadUiState.mode !== 'list' || threadUiState.roomId !== roomId) {
      slotEl.innerHTML = '';
      return;
    }
    var rec = roomThreadsCache.get(roomId);
    var items = rec && rec.items ? sortRoomThreadItems(roomId, rec.items) : [];
    var sig = rec ? threadListSignature(roomId, items) : 'loading|' + roomId;
    if (!force && threadUiState.listSig === sig && slotEl.children.length > 0) return;
    threadUiState.listSig = sig;

    ensureThreadStyles();
    var settings = cinnySettings();
    var seenMap = loadSeenMap();
    var me = detectStoredUserId();
    var listEl = document.createElement('div');
    listEl.className = 'pt-slot-body';
    listEl.setAttribute('data-pewter-ui', '1');

    if (!rec) {
      var loading = document.createElement('div');
      loading.className = 'pt-note';
      loading.textContent = 'Loading threads…';
      listEl.appendChild(loading);
      slotEl.innerHTML = '';
      slotEl.appendChild(listEl);
      return;
    }

    var activeItems = [];
    var archivedItems = [];
    for (var ai = 0; ai < items.length; ai += 1) {
      if (items[ai].archived) archivedItems.push(items[ai]);
      else activeItems.push(items[ai]);
    }

    if (items.length === 0) {
      var empty = document.createElement('div');
      empty.className = 'pt-empty';
      empty.innerHTML =
        '<span class="pt-empty-title">No threads yet</span>' +
        '<span>Threads reuse the channel layout so topics, attachments, and job runs stay organized cleanly.</span>';
      var startBtn = document.createElement('button');
      startBtn.type = 'button';
      startBtn.className = 'pt-text-btn';
      startBtn.textContent = isJobsRoom(roomId) ? 'New job thread' : 'New thread';
      startBtn.addEventListener('click', function () {
        openNewThreadCreator(roomId, null, true);
      });
      empty.appendChild(startBtn);
      listEl.appendChild(empty);
      slotEl.innerHTML = '';
      slotEl.appendChild(listEl);
      return;
    }

    if (archivedItems.length > 0 || threadUiState.showArchived) {
      var filters = document.createElement('div');
      filters.className = 'pt-list-filters';
      filters.setAttribute('data-pt-list-filters', '1');

      var actChip = document.createElement('button');
      actChip.type = 'button';
      actChip.className = 'pt-starter-chip';
      actChip.setAttribute('data-pt-filter', 'active');
      actChip.setAttribute('aria-pressed', threadUiState.showArchived ? 'false' : 'true');
      actChip.textContent = 'Active (' + activeItems.length + ')';
      actChip.addEventListener('click', function () {
        if (threadUiState.showArchived) {
          threadUiState.showArchived = false;
          renderMountedThreadSlots(true);
        }
      });

      var archChip = document.createElement('button');
      archChip.type = 'button';
      archChip.className = 'pt-starter-chip';
      archChip.setAttribute('data-pt-filter', 'archived');
      archChip.setAttribute('aria-pressed', threadUiState.showArchived ? 'true' : 'false');
      archChip.textContent = 'Archived (' + archivedItems.length + ')';
      archChip.addEventListener('click', function () {
        if (!threadUiState.showArchived) {
          threadUiState.showArchived = true;
          renderMountedThreadSlots(true);
        }
      });

      filters.appendChild(actChip);
      filters.appendChild(archChip);
      listEl.appendChild(filters);
    }

    var shownItems = threadUiState.showArchived ? archivedItems : activeItems;
    if (shownItems.length === 0) {
      var noneCard = document.createElement('div');
      noneCard.className = 'pt-empty';
      if (threadUiState.showArchived) {
        noneCard.innerHTML =
          '<span class="pt-empty-title">No archived threads</span>' +
          '<span>Archived threads stay searchable and tucked out of the room sidebar until unarchived.</span>';
      } else {
        noneCard.innerHTML =
          '<span class="pt-empty-title">All threads are archived</span>' +
          '<span>Switch to Archived above to view or unarchive an older thread, or start a new one.</span>';
        var newFromEmpty = document.createElement('button');
        newFromEmpty.type = 'button';
        newFromEmpty.className = 'pt-text-btn';
        newFromEmpty.textContent = isJobsRoom(roomId) ? 'New job thread' : 'New thread';
        newFromEmpty.addEventListener('click', function () {
          openNewThreadCreator(roomId, null, true);
        });
        noneCard.appendChild(newFromEmpty);
      }
      listEl.appendChild(noneCard);
      slotEl.innerHTML = '';
      slotEl.appendChild(listEl);
      return;
    }

    for (var i = 0; i < shownItems.length; i += 1) {
      (function (item) {
        var rootSender = (item.rootEvent && item.rootEvent.sender) || '';
        var isUnread =
          item.count > 0 &&
          item.latestTs > Number(seenMap[item.rootId] || 0) &&
          item.latestSender !== me;
        var job = getJobStateForThread(roomId, item.rootId);
        var jobUi = job ? normalizedJobUiState(job) : '';
        var jobVm = job ? formatJobVmInfo(job) : null;
        var jobBk = job ? formatJobBackendInfo(job) : null;

        var rowWrap = document.createElement('div');
        rowWrap.className = 'pt-trow-wrap';

        var row = document.createElement('button');
        row.type = 'button';
        row.className = 'pt-trow';
        row.setAttribute('data-pt-thread', item.rootId);
        if (item.archived) row.setAttribute('data-archived', '1');
        if (isUnread) row.setAttribute('data-unread', '1');
        row.appendChild(buildUserAvatarDom(roomId, rootSender));

        var main = document.createElement('span');
        main.className = 'pt-trow-main';
        var title = document.createElement('span');
        title.className = 'pt-trow-title';
        title.textContent = item.title;
        var metaBits = [
          senderLabel(roomId, rootSender),
          item.count > 0 ? replyCountLabel(item.count) : 'No replies yet',
        ];
        if (jobBk) metaBits.push(jobBk.barLabel);
        if (jobVm) metaBits.push(jobVm.compact);
        metaBits.push(formatLocalTime(item.latestTs || item.rootTs, settings));
        var meta = document.createElement('span');
        meta.className = 'pt-trow-meta';
        meta.textContent = metaBits.join(' · ');
        main.appendChild(title);
        main.appendChild(meta);
        row.appendChild(main);

        if (jobUi) {
          var jStatus = document.createElement('span');
          jStatus.className = 'pt-trow-status';
          jStatus.setAttribute('data-pt-row-status', jobUi);
          jStatus.setAttribute('data-state', jobUi);
          var jDot = document.createElement('span');
          jDot.className = 'pewter-job-dot';
          jDot.setAttribute('data-state', jobUi);
          var jLabel = document.createElement('span');
          jLabel.textContent = jobStatusLabel(jobUi);
          jStatus.appendChild(jDot);
          jStatus.appendChild(jLabel);
          row.appendChild(jStatus);
        }
        if (isUnread) {
          var dot = document.createElement('span');
          dot.className = 'pewter-thread-dot';
          dot.setAttribute('aria-label', 'Unread replies');
          row.appendChild(dot);
        }
        row.addEventListener('click', function () {
          openThreadDrawer(roomId, item.rootId, null, true);
        });

        var rowArchBtn = document.createElement('button');
        rowArchBtn.type = 'button';
        rowArchBtn.className = 'pt-icon-btn pt-trow-action';
        rowArchBtn.setAttribute('data-pt-row-archive', item.rootId);
        rowArchBtn.title = item.archived ? 'Unarchive thread' : 'Archive thread';
        rowArchBtn.setAttribute('aria-label', rowArchBtn.title);
        rowArchBtn.innerHTML = ptIcon(item.archived ? ICON_UNARCHIVE : ICON_ARCHIVE, 'pt-ico-100');
        rowArchBtn.addEventListener('click', function (ev) {
          if (ev && ev.stopPropagation) ev.stopPropagation();
          putThreadMeta(roomId, item.rootId, { archived: !item.archived }).catch(function () {});
        });

        rowWrap.appendChild(row);
        rowWrap.appendChild(rowArchBtn);
        listEl.appendChild(rowWrap);
      })(shownItems[i]);
    }
    slotEl.innerHTML = '';
    slotEl.appendChild(listEl);
  }

  function renderMountedThreadSlots(force) {
    var topSlot = document.querySelector('[data-pewter-topbar-slot]');
    if (topSlot) {
      renderTopbarSlot(topSlot, topSlot.getAttribute('data-pewter-topbar-slot') || threadUiState.roomId, !!force);
    }
    var createSlot = document.querySelector('[data-pewter-create-slot]');
    if (createSlot) {
      renderCreateSlot(createSlot, createSlot.getAttribute('data-pewter-create-slot') || threadUiState.roomId);
    }
    var listSlot = document.querySelector('[data-pewter-list-slot]');
    if (listSlot) {
      renderListSlot(listSlot, listSlot.getAttribute('data-pewter-list-slot') || threadUiState.roomId, !!force);
    }
    var membersSlot = document.querySelector('[data-pewter-members-slot]');
    if (membersSlot) {
      renderMembersSlot(
        membersSlot,
        membersSlot.getAttribute('data-pewter-members-slot') || threadUiState.roomId,
        !!force
      );
    }
  }

  /* ---- Navigation actions (open thread, new thread, list, pin, close) ------ */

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

  function focusNativeRoomInput() {
    setTimeout(function () {
      var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
      if (ed && typeof ed.focus === 'function') ed.focus();
    }, 30);
  }

  function openThreadDrawer(roomId, rootId, sidebarAnchor, viaList) {
    if (!roomId || !rootId) return;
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
    if (threadUiState.rootId !== rootId) {
      threadUiState.renamingRootId = null;
      threadUiState.renameDraft = '';
      threadUiState.renameFocusPending = false;
      threadUiState.crewMenuRootId = null;
    }
    threadUiState.open = true;
    threadUiState.openedAt = Date.now();
    threadUiState.mode = 'thread';
    threadUiState.fromList = !!viaList;
    threadUiState.roomId = roomId;
    threadUiState.rootId = rootId;
    threadUiState.rootEvent = (hit && hit.rootEvent) || eventByIdCache.get(roomId + '|' + rootId) || null;
    threadUiState.error = '';
    threadUiState.jobError = '';
    markThreadSeen(rootId, (hit && hit.latestTs) || Date.now());

    var cli = window.__pewterMatrixClient;
    var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
    if (room) ensureSdkThread(room, rootId);

    if (!threadUiState.rootEvent) {
      fetchSingleEventCached(roomId, rootId).then(function (ev) {
        if (ev && threadUiState.open && threadUiState.rootId === rootId) {
          threadUiState.rootEvent = ev;
          renderMountedThreadSlots(true);
        }
      });
    }

    notifyCinnyThreadChange();
    scheduleThreadsUiSync();
    focusNativeRoomInput();
  }

  function openNewThreadCreator(roomId, sidebarAnchor, viaList) {
    if (!roomId) return;
    navigateSidebarToRoomIfNeeded(roomId, sidebarAnchor);
    threadUiState.renamingRootId = null;
    threadUiState.renameDraft = '';
    threadUiState.renameFocusPending = false;
    threadUiState.open = true;
    threadUiState.openedAt = Date.now();
    threadUiState.mode = 'create';
    threadUiState.fromList = !!viaList;
    threadUiState.roomId = roomId;
    threadUiState.rootId = null;
    threadUiState.rootEvent = null;
    threadUiState.error = '';
    threadUiState.jobError = '';
    notifyCinnyThreadChange();
    scheduleThreadsUiSync();
    focusNativeRoomInput();
  }

  function openThreadListDrawer(roomId) {
    if (!roomId) return;
    if (threadUiState.roomId !== roomId) {
      threadUiState.showArchived = false;
    }
    threadUiState.renamingRootId = null;
    threadUiState.renameDraft = '';
    threadUiState.renameFocusPending = false;
    threadUiState.open = true;
    threadUiState.openedAt = Date.now();
    threadUiState.mode = 'list';
    threadUiState.fromList = false;
    threadUiState.roomId = roomId;
    threadUiState.rootId = null;
    threadUiState.rootEvent = null;
    threadUiState.error = '';
    threadUiState.jobError = '';
    notifyCinnyThreadChange();
    Promise.all([ensureRoomMembers(roomId), fetchRoomThreads(roomId, false)]).then(function () {
      if (threadUiState.open && threadUiState.mode === 'list' && threadUiState.roomId === roomId) {
        renderMountedThreadSlots(true);
      }
    });
    scheduleThreadsUiSync();
  }

  function closeThreadDrawer() {
    var wasOpen = threadUiState.open;
    threadUiState.open = false;
    threadUiState.fromList = false;
    threadUiState.rootId = null;
    threadUiState.rootEvent = null;
    threadUiState.renamingRootId = null;
    threadUiState.renameDraft = '';
    threadUiState.renameFocusPending = false;
    threadUiState.crewMenuRootId = null;
    threadUiState.showArchived = false;
    threadUiState.error = '';
    threadUiState.jobError = '';
    if (wasOpen) {
      notifyCinnyThreadChange();
    }
    scheduleThreadsUiSync();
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
        threadUiState.error = '';
        invalidateRoomThreads(roomId, true);
      })
      .catch(function (err) {
        threadUiState.error =
          err && err.status === 403
            ? 'Moderator permission required to pin/unpin thread cards.'
            : (err && err.message) || 'Could not update pins.';
        renderMountedThreadSlots(true);
      });
  }

  /* ---- Sidebar Thread Tree & Main-Channel Root Pills ----------------------- */

  // Structure contract (web/test_web.py): tree.children = [head, .pewter-thread-cards],
  // and every .pewter-thread-card's first child is its title span.
  function buildSidebarThreadTreeDom(roomId, record, roomAnchor) {
    var items = sortRoomThreadItems(
      roomId,
      ((record && record.items) || []).filter(function (it) {
        return !it.archived;
      })
    );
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
          var job = getJobStateForThread(roomId, item.rootId);
          var jobUi = job ? normalizedJobUiState(job) : '';
          var jobVm = job ? formatJobVmInfo(job) : null;
          var jobBk = job ? formatJobBackendInfo(job) : null;

          var btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'pewter-thread-card';
          if (isActive) {
            btn.setAttribute('data-active', '1');
            btn.setAttribute('aria-current', 'true');
          }
          if (isUnread) btn.setAttribute('data-unread', '1');
          btn.title =
            item.title +
            (jobUi ? ' · ' + jobStatusLabel(jobUi) : '') +
            (jobBk ? ' · ' + jobBk.compact : '') +
            (jobVm ? ' · ' + jobVm.compact : '') +
            (item.count > 0 ? ' · ' + replyCountLabel(item.count) : '') +
            (isUnread ? ' · unread' : '');

          var titleSpan = document.createElement('span');
          titleSpan.className = 'pewter-thread-card-title';
          titleSpan.textContent = item.title;
          btn.appendChild(titleSpan);

          if (jobVm) {
            var vmChip = document.createElement('span');
            vmChip.className = 'pewter-job-vm-chip';
            vmChip.setAttribute('data-pt-sidebar-vm', jobVm.state);
            if (
              jobVm.state !== 'deleted' &&
              jobVm.state !== 'reaped' &&
              jobVm.state !== 'stopped' &&
              jobVm.state !== 'failed' &&
              jobVm.state !== 'error'
            ) {
              vmChip.setAttribute('data-live', '1');
            }
            vmChip.textContent = 'VM';
            btn.appendChild(vmChip);
          }

          if (jobUi) {
            var jDot = document.createElement('span');
            jDot.className = 'pewter-job-dot';
            jDot.setAttribute('data-state', jobUi);
            btn.appendChild(jDot);
          }
          if (item.count > 0) {
            var cnt = document.createElement('span');
            cnt.className = 'pewter-thread-count';
            if (isUnread) cnt.setAttribute('data-unread', '1');
            cnt.textContent = item.count > 999 ? '999+' : String(item.count);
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
            var items = sortRoomThreadItems(
              roomId,
              ((rec && rec.items) || []).filter(function (it) {
                return !it.archived;
              })
            );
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
                  var j = getJobStateForThread(roomId, it.rootId);
                  var jVmState = j && j.vm ? (typeof j.vm === 'object' ? String(j.vm.state || '') : 'on') : '';
                  return (
                    it.rootId +
                    ':' +
                    it.count +
                    ':' +
                    it.latestTs +
                    ':' +
                    (Number(seenMap[it.rootId] || 0) >= it.latestTs ? 's' : 'u') +
                    ':' +
                    (j ? normalizedJobUiState(j) : '') +
                    ':' +
                    jVmState +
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

  function findMainRoomColumn() {
    var topSlot = document.querySelector('[data-pewter-topbar-slot]');
    if (topSlot && topSlot.parentElement) return topSlot.parentElement;
    var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
    var cur = ed;
    while (cur && cur.parentElement && cur !== document.body) {
      var rcs = window.getComputedStyle(cur);
      if (rcs.display === 'flex' && rcs.flexDirection === 'column' && cur.children.length >= 2) {
        var hRect = cur.firstElementChild.getBoundingClientRect
          ? cur.firstElementChild.getBoundingClientRect()
          : null;
        var bRect = cur.lastElementChild.getBoundingClientRect
          ? cur.lastElementChild.getBoundingClientRect()
          : null;
        if (hRect && bRect && hRect.height >= 36 && hRect.height <= 90 && bRect.height > 200) {
          return cur;
        }
      }
      cur = cur.parentElement;
    }
    return null;
  }

  function resolveMessageLigandMeta(roomId, eventId) {
    if (!roomId || !eventId) return null;
    var raw = eventByIdCache.get(roomId + '|' + eventId) || null;
    var sender = raw && raw.sender;
    var content = raw && raw.content;
    if (!content) {
      var cli = window.__pewterMatrixClient;
      var room = cli && typeof cli.getRoom === 'function' ? cli.getRoom(roomId) : null;
      var mxEv = room && typeof room.findEventById === 'function' ? room.findEventById(eventId) : null;
      if (!mxEv && room && threadUiState.open && threadUiState.rootId && typeof room.getThread === 'function') {
        var th = room.getThread(threadUiState.rootId);
        if (th && typeof th.findEventById === 'function') mxEv = th.findEventById(eventId);
      }
      if (mxEv) {
        sender = typeof mxEv.getSender === 'function' ? mxEv.getSender() : mxEv.sender;
        content = typeof mxEv.getContent === 'function' ? mxEv.getContent() : mxEv.content;
      }
    }
    if (sender && !isLigandOrJobSenderId(sender)) return null;
    var lig = content && content['net.intentiondense.ligand'];
    if (!lig || typeof lig !== 'object') return null;
    var handle = typeof lig.handle === 'string' ? lig.handle.trim() : '';
    var model = typeof lig.model === 'string' ? lig.model.trim() : '';
    if (!handle && !model) return null;
    var jobAccount = Boolean(sender && isJobAccountId(sender));
    return {
      sender: sender || '',
      isJobAccount: jobAccount,
      handle: handle,
      model: model,
      session: typeof lig.session === 'string' ? lig.session.trim() : '',
      label: jobAccount ? model || handle : handle && model ? handle + ' · ' + model : handle || model,
    };
  }

  function findMessageContentColumn(msgEl) {
    var cands = msgEl.querySelectorAll('div[style*="max-width: 100%"]');
    for (var i = 0; i < cands.length; i += 1) {
      if (!cands[i].closest('[data-pewter-ui]')) return cands[i];
    }
    return null;
  }

  function syncHeaderThreadsButton(roomId, threadCount) {
    var roomCol = findMainRoomColumn();
    if (!roomCol) return;
    // With `[data-pewter-topbar-slot]` at children[0] and Cinny's `<cte/>` wrapper at children[1]:
    var headerEl =
      roomCol.firstElementChild && roomCol.firstElementChild.hasAttribute && roomCol.firstElementChild.hasAttribute('data-pewter-topbar-slot')
        ? roomCol.children[1]
        : roomCol.firstElementChild;
    if (!headerEl) return;
    var innerHdr =
      headerEl.children.length === 1 && headerEl.firstElementChild
        ? headerEl.firstElementChild
        : headerEl;
    var headerRow =
      innerHdr.children.length === 1 && innerHdr.firstElementChild
        ? innerHdr.firstElementChild
        : innerHdr;
    var rightBox = headerRow && (headerRow.lastElementChild || headerRow);
    if (!rightBox) return;

    var pressed = !!(threadUiState.open && threadUiState.roomId === roomId);
    var sig = threadCount + '|' + (pressed ? '1' : '0');
    var btn = headerEl.querySelector('[data-pewter-new-thread-hdr]');
    if (!btn) {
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
      if (
        threadUiState.open &&
        threadUiState.roomId &&
        threadUiState.roomId !== roomId &&
        !threadUiState.navigatingToRoom &&
        Date.now() - (threadUiState.openedAt || 0) > 800
      ) {
        closeThreadDrawer();
      }
      renderMountedThreadSlots(false);

      fetchRoomThreads(roomId, false).then(function (rec) {
        if (currentActiveRoomKey() !== roomKey) return;
        var items = (rec && rec.items) || [];
        var byRoot = new Map();
        var activeCount = 0;
        for (var i = 0; i < items.length; i += 1) {
          byRoot.set(items[i].rootId, items[i]);
          if (!items[i].archived) activeCount += 1;
        }
        var settings = cinnySettings();

        syncHeaderThreadsButton(roomId, activeCount);
        renderMountedThreadSlots(false);

        var inThreadView = !!(
          threadUiState.open &&
          threadUiState.mode === 'thread' &&
          threadUiState.roomId === roomId
        );

        var msgNodes = document.querySelectorAll('[data-message-id]');
        var prevLigandSig = '';
        for (var m = 0; m < msgNodes.length; m += 1) {
          (function (msgEl) {
            var mid = msgEl.getAttribute('data-message-id');
            if (!mid) return;

            // Render per-peer / per-session `handle · model` chip on @ligand posts (including compact grouped rows when peer changes).
            var ligMeta = resolveMessageLigandMeta(roomId, mid);
            var existingLigTag = msgEl.querySelector('[data-pewter-ligand-meta]');
            if (!ligMeta) {
              prevLigandSig = '';
              if (existingLigTag) existingLigTag.remove();
            } else {
              var ligSig = (ligMeta.sender || '') + '|' + (ligMeta.handle || '') + '|' + (ligMeta.model || '');
              var timeEl = msgEl.querySelector('time');
              var hdrHost = timeEl && timeEl.parentNode ? timeEl.parentNode : null;
              var hdrShowsModel = false;
              if (hdrHost && ligMeta.isJobAccount && ligMeta.model) {
                var hdrText = '';
                var hKids = hdrHost.childNodes || [];
                for (var hk = 0; hk < hKids.length; hk += 1) {
                  var hn = hKids[hk];
                  if (hn === timeEl) continue;
                  if (hn && hn.getAttribute && hn.getAttribute('data-pewter-ligand-meta') === '1') continue;
                  hdrText += ' ' + String((hn && hn.textContent) || '');
                }
                var normModel = ligMeta.model.toLowerCase();
                if (hdrText.toLowerCase().indexOf(normModel) !== -1) {
                  hdrShowsModel = true;
                } else {
                  var parenMatch = hdrText.match(/\(([^()]+)\)\s*$/);
                  if (parenMatch) {
                    var pWords = parenMatch[1].toLowerCase().match(/[a-z0-9]+/g) || [];
                    if (
                      pWords.length > 0 &&
                      pWords.every(function (w) {
                        return normModel.indexOf(w) !== -1;
                      })
                    ) {
                      hdrShowsModel = true;
                    }
                  }
                }
              }
              var needTag = hdrHost ? !hdrShowsModel : ligSig !== prevLigandSig;
              prevLigandSig = ligSig;
              if (!needTag) {
                if (existingLigTag) existingLigTag.remove();
              } else {
                var fullLigSig = (hdrHost ? 'hdr:' : 'cmp:') + ligMeta.label;
                if (!existingLigTag || existingLigTag.dataset.pewterSig !== fullLigSig) {
                  if (existingLigTag) existingLigTag.remove();
                  var ligTag = document.createElement('span');
                  ligTag.className = 'pt-ligand-tag';
                  ligTag.setAttribute('data-pewter-ui', '1');
                  ligTag.setAttribute('data-pewter-ligand-meta', '1');
                  if (!hdrHost) ligTag.setAttribute('data-compact', '1');
                  ligTag.dataset.pewterSig = fullLigSig;
                  ligTag.textContent = ligMeta.label;
                  if (ligMeta.session) ligTag.title = ligMeta.label + ' (' + ligMeta.session + ')';
                  if (hdrHost) {
                    hdrHost.appendChild(ligTag);
                  } else {
                    var cMount = findMessageContentColumn(msgEl) || msgEl;
                    cMount.insertBefore(ligTag, cMount.firstChild);
                  }
                }
              }
            }

            var existingBadge = msgEl.querySelector('[data-pewter-msg-thread]');

            // Inside an open thread's native timeline, don't repeat the "N replies" pill under its root.
            if (inThreadView) {
              if (existingBadge) existingBadge.remove();
              return;
            }

            var rootInfo = byRoot.get(mid);
            if (!rootInfo) {
              if (existingBadge) existingBadge.remove();
              return;
            }

            var job = getJobStateForThread(roomId, rootInfo.rootId);
            var jobUi = job ? normalizedJobUiState(job) : '';
            var jobVm = job ? formatJobVmInfo(job) : null;
            var jobBk = job ? formatJobBackendInfo(job) : null;
            var pillMeta =
              rootInfo.count > 0 && rootInfo.latestTs
                ? 'Last reply ' + formatLocalTime(rootInfo.latestTs, settings)
                : '';
            if (jobVm) {
              pillMeta = jobVm.compact + (pillMeta ? ' · ' + pillMeta : '');
            }
            if (jobBk) {
              pillMeta = jobBk.compact + (pillMeta ? ' · ' + pillMeta : '');
            }
            if (jobUi) {
              pillMeta = jobStatusLabel(jobUi) + (pillMeta ? ' · ' + pillMeta : '');
            }
            if (rootInfo.archived) {
              pillMeta = 'Archived' + (pillMeta ? ' · ' + pillMeta : '');
            }
            if (rootInfo.customTitle) {
              pillMeta = rootInfo.customTitle + (pillMeta ? ' · ' + pillMeta : '');
            }
            var sig = 'root:' + rootInfo.rootId + ':' + rootInfo.count + ':' + pillMeta;
            if (existingBadge && existingBadge.dataset.pewterSig === sig) {
              var holder = existingBadge.parentNode;
              if (holder && holder.lastElementChild !== existingBadge) holder.appendChild(existingBadge);
              return;
            }
            if (existingBadge) existingBadge.remove();

            var badge = document.createElement('button');
            badge.type = 'button';
            badge.className = 'pewter-timeline-pill';
            badge.setAttribute('data-pewter-ui', '1');
            badge.setAttribute('data-pewter-msg-thread', '1');
            badge.dataset.pewterSig = sig;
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
      renderMountedThreadSlots(false);
      syncSidebarThreadCards(false);
      syncRoomHeaderAndTimelineThreads();
    };
    if (typeof window.requestAnimationFrame === 'function') {
      window.requestAnimationFrame(run);
    } else {
      setTimeout(run, 16);
    }
  }

  window.addEventListener('popstate', function () {
    scheduleThreadsUiSync();
  });

  if (document && typeof document.addEventListener === 'function') {
    document.addEventListener('click', function (ev) {
      if (!threadUiState.crewMenuRootId) return;
      var t = ev && ev.target;
      if (t && t.closest && t.closest('[data-pt-job-crew]')) return;
      threadUiState.crewMenuRootId = null;
      renderMountedThreadSlots(true);
    });
  }

  window.addEventListener(
    'keydown',
    function (ev) {
      if (!ev || ev.key !== 'Escape' || voiceState.mode === 'recording') return;
      if (!threadUiState.open) return;
      if (threadUiState.renamingRootId) {
        ev.preventDefault();
        threadUiState.renamingRootId = null;
        threadUiState.renameDraft = '';
        threadUiState.renameFocusPending = false;
        renderMountedThreadSlots(true);
        return;
      }
      // Don't close thread view if an overlay modal/popover is open or RoomInput has active reply/autocomplete
      var portal = document.getElementById('portalContainer');
      if (portal && portal.children && portal.children.length > 0) return;
      var active = document.activeElement;
      if (
        active &&
        active.getAttribute &&
        active.getAttribute('data-editable-name') === 'RoomInput' &&
        readActiveComposerText().trim().length > 0
      ) {
        return;
      }
      ev.preventDefault();
      closeThreadDrawer();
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
