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
      if (tag !== 'IMG' && tag !== 'AUDIO' && tag !== 'VIDEO') return;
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
    var host = ed && ed.parentElement && ed.parentElement.parentElement && ed.parentElement.parentElement.parentElement;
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

  function updateVoiceButtonUi() {
    var btn = voiceState.btn;
    if (!btn) return;
    var sc = voiceState.svgCls ? ' class="' + escapeHtml(voiceState.svgCls) + '"' : '';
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

  function insertDictatedText(text) {
    var trimmed = String(text || '').trim();
    if (!trimmed) return;
    var ed = document.querySelector('[data-editable-name="RoomInput"][data-slate-editor="true"]');
    if (!ed) return;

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

    setTimeout(function () {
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
    }, 55);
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
                insertDictatedText(data.text);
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

  /* ==========================================================================
   * Discord-style Sidebar Thread Cards & Docked Thread Drawer (MSC3440 + Pins)
   *
   * Upstream Cinny v4.12.8 initializes matrix-js-sdk with `threadSupport: false`,
   * rendering `m.thread` replies flat in the room timeline with no sidebar cards
   * or dedicated thread pane. Pewter bridges Continuwuity's live `/threads` and
   * `/relations/{rootId}/m.thread` endpoints (plus `m.room.pinned_events` so
   * 0-reply topic roots in `#research` appear immediately as cards):
   *   1. Appends collapsible thread cards inside each sidebar virtual row (`[data-index]`),
   *      where `@tanstack/react-virtual`'s `ResizeObserver` (`measureElement`)
   *      automatically shifts subsequent channels without overlap.
   *   2. Mounts `#pewter-thread-drawer` on `document.body` (outside `#root` so
   *      React Fiber reconciliation is untouched) and narrows `#root` on wide
   *      viewports (`>= 960px`) for a native side-by-side split view.
   *   3. Renders timeline thread pills on root messages and reply chips on inline
   *      thread replies, plus a `+` button to start new threads from the web UI.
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
    mode: 'thread', // 'thread' | 'create'
    roomId: null,
    rootId: null,
    loading: false,
    sending: false,
    error: '',
    rootEvent: null,
    replies: [],
    drawerEl: null,
    backdropEl: null,
    lastUrl: '',
    syncScheduled: false,
  };

  function ensureThreadStyles() {
    if (document.getElementById('pewter-threads-style')) return;
    var st = document.createElement('style');
    st.id = 'pewter-threads-style';
    st.textContent =
      'body#appBody{' +
      '--pt-bg:#EAE7DF;--pt-surface:#F5F3EE;--pt-surface2:#E6E2D8;--pt-hover:rgba(25,25,24,0.065);' +
      '--pt-active:rgba(46,82,117,0.14);--pt-line:rgba(25,25,24,0.14);--pt-spine:rgba(25,25,24,0.22);' +
      '--pt-text:#191918;--pt-muted:rgba(25,25,24,0.64);--pt-accent:#2E5275;--pt-on-accent:#FFFFFF;' +
      '}' +
      'body#appBody.dark-theme{' +
      '--pt-bg:#141619;--pt-surface:#1B1E23;--pt-surface2:#252930;--pt-hover:rgba(236,234,228,0.07);' +
      '--pt-active:rgba(155,185,218,0.16);--pt-line:rgba(236,234,228,0.12);--pt-spine:rgba(236,234,228,0.22);' +
      '--pt-text:#ECEAE4;--pt-muted:rgba(236,234,228,0.62);--pt-accent:#9BB9DA;--pt-on-accent:#152333;' +
      '}' +
      'body#appBody.silver-theme{' +
      '--pt-bg:#DEDEDE;--pt-surface:#EAEAEA;--pt-surface2:#D6D6D6;--pt-hover:rgba(0,0,0,0.06);' +
      '--pt-active:rgba(18,69,168,0.13);--pt-line:rgba(0,0,0,0.13);--pt-spine:rgba(0,0,0,0.22);' +
      '--pt-text:#0C0C0C;--pt-muted:rgba(0,0,0,0.62);--pt-accent:#1245A8;--pt-on-accent:#FFFFFF;' +
      '}' +
      'body#appBody.butter-theme{' +
      '--pt-bg:#F0E7D5;--pt-surface:#F7F1E3;--pt-surface2:#E6DCC6;--pt-hover:rgba(30,24,14,0.065);' +
      '--pt-active:rgba(125,84,22,0.14);--pt-line:rgba(30,24,14,0.14);--pt-spine:rgba(30,24,14,0.22);' +
      '--pt-text:#1F1A12;--pt-muted:rgba(31,26,18,0.64);--pt-accent:#7D5416;--pt-on-accent:#FFFFFF;' +
      '}' +
      '@media (min-width: 960px){' +
      'body.pewter-thread-drawer-open #root{width:calc(100% - 392px) !important;}' +
      '}' +
      '.pewter-thread-tree{margin:1px 8px 6px 20px;padding:0;user-select:none;font-family:inherit;}' +
      '.pewter-thread-tree-head{display:flex;align-items:center;justify-content:space-between;padding:2px 6px 2px 4px;font-size:11px;font-weight:600;letter-spacing:0.02em;color:var(--pt-muted);border-radius:5px;}' +
      '.pewter-thread-toggle{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:4px;padding:1px 4px;border-radius:4px;color:var(--pt-muted);}' +
      '.pewter-thread-toggle:hover{color:var(--pt-text);background:var(--pt-hover);}' +
      '.pewter-thread-add{all:unset;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:4px;font-size:13px;line-height:1;color:var(--pt-muted);}' +
      '.pewter-thread-add:hover{color:var(--pt-text);background:var(--pt-hover);}' +
      '.pewter-thread-cards{position:relative;margin-left:6px;padding-left:10px;border-left:1.5px solid var(--pt-spine);display:flex;flex-direction:column;gap:2px;}' +
      '.pewter-thread-card{all:unset;box-sizing:border-box;position:relative;cursor:pointer;display:flex;align-items:center;gap:6px;width:100%;min-height:27px;padding:3px 7px;border-radius:6px;font-size:12.5px;line-height:1.25;color:var(--pt-muted);transition:background 0.12s ease,color 0.12s ease;}' +
      '.pewter-thread-card::before{content:"";position:absolute;left:-10px;top:50%;width:8px;height:1.5px;background:var(--pt-spine);}' +
      '.pewter-thread-card:hover{background:var(--pt-hover);color:var(--pt-text);}' +
      '.pewter-thread-card[data-active="1"]{background:var(--pt-active);color:var(--pt-text);font-weight:600;}' +
      '.pewter-thread-card[data-unread="1"]{color:var(--pt-text);font-weight:600;}' +
      '.pewter-thread-card-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}' +
      '.pewter-thread-dot{width:6px;height:6px;border-radius:999px;background:var(--pt-accent);flex:none;}' +
      '.pewter-thread-count{font-size:11px;font-variant-numeric:tabular-nums;padding:0 5px;border-radius:999px;background:var(--pt-surface2);color:var(--pt-muted);flex:none;line-height:1.45;}' +
      '.pewter-thread-card[data-active="1"] .pewter-thread-count{background:var(--pt-accent);color:var(--pt-on-accent);}' +
      '.pewter-timeline-pill{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:6px;margin:5px 0 2px 0;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:500;line-height:1.35;background:var(--pt-active);color:var(--pt-accent);border:1px solid var(--pt-line);}' +
      '.pewter-timeline-pill:hover{filter:brightness(1.06);}' +
      '.pewter-timeline-chip{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:4px;margin:2px 0 2px 0;padding:1px 7px;border-radius:999px;font-size:11px;line-height:1.35;background:var(--pt-surface2);color:var(--pt-muted);}' +
      '.pewter-timeline-chip:hover{color:var(--pt-text);background:var(--pt-active);}' +
      '.pewter-header-threads-btn{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:5px;padding:4px 9px;margin-right:4px;border-radius:7px;font-size:12px;font-weight:550;white-space:nowrap;flex-shrink:0;color:var(--pt-muted);border:1px solid var(--pt-line);background:var(--pt-surface);}' +
      '.pewter-header-threads-btn:hover{color:var(--pt-text);background:var(--pt-hover);}' +
      '#pewter-thread-backdrop{position:fixed;inset:0;background:rgba(10,12,15,0.45);z-index:88;display:none;}' +
      '@media (max-width: 959px){body.pewter-thread-drawer-open #pewter-thread-backdrop{display:block;}}' +
      '#pewter-thread-drawer{position:fixed;top:0;right:0;bottom:0;width:min(392px,100vw);z-index:89;display:none;flex-direction:column;background:var(--pt-surface);color:var(--pt-text);border-left:1px solid var(--pt-line);box-shadow:-4px 0 20px rgba(0,0,0,0.12);font:14px/1.45 inherit;}' +
      'body.pewter-thread-drawer-open #pewter-thread-drawer{display:flex;}' +
      '.pt-drawer-head{display:flex;align-items:center;gap:8px;min-height:54px;padding:8px 12px;border-bottom:1px solid var(--pt-line);background:var(--pt-bg);}' +
      '.pt-drawer-titles{flex:1;min-width:0;display:flex;flex-direction:column;}' +
      '.pt-drawer-title{font-size:14px;font-weight:650;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}' +
      '.pt-drawer-sub{font-size:11.5px;color:var(--pt-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}' +
      '.pt-icon-btn{all:unset;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;min-width:28px;height:28px;padding:0 6px;border-radius:6px;color:var(--pt-muted);font-size:13px;}' +
      '.pt-icon-btn:hover{background:var(--pt-hover);color:var(--pt-text);}' +
      '.pt-icon-btn[data-pinned="1"]{color:var(--pt-accent);background:var(--pt-active);}' +
      '.pt-drawer-list{flex:1;overflow-y:auto;padding:12px 14px;display:flex;flex-direction:column;gap:10px;}' +
      '.pt-msg{display:flex;flex-direction:column;gap:3px;padding:8px 10px;border-radius:9px;background:var(--pt-bg);border:1px solid var(--pt-line);}' +
      '.pt-msg-root{border-left:3px solid var(--pt-accent);}' +
      '.pt-msg-meta{display:flex;align-items:baseline;justify-content:space-between;gap:8px;font-size:12px;}' +
      '.pt-msg-sender{font-weight:650;color:var(--pt-accent);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}' +
      '.pt-msg-time{font-size:11px;color:var(--pt-muted);font-variant-numeric:tabular-nums;flex:none;}' +
      '.pt-msg-body{font-size:13.5px;line-height:1.48;word-break:break-word;overflow-wrap:anywhere;}' +
      '.pt-msg-body p{margin:0 0 6px 0;}.pt-msg-body p:last-child{margin-bottom:0;}' +
      '.pt-msg-body pre{margin:6px 0;padding:8px 10px;border-radius:6px;background:var(--pt-surface2);overflow-x:auto;font-size:12px;}' +
      '.pt-msg-body code{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:12px;padding:1px 4px;border-radius:4px;background:var(--pt-surface2);}' +
      '.pt-msg-body pre code{padding:0;background:transparent;}' +
      '.pt-msg-body blockquote{margin:4px 0;padding:2px 8px;border-left:2.5px solid var(--pt-spine);color:var(--pt-muted);}' +
      '.pt-msg-body a{color:var(--pt-accent);text-decoration:underline;}' +
      '.pt-msg-body img{max-width:100%;border-radius:6px;margin-top:4px;}' +
      '.pt-msg-body ul,.pt-msg-body ol{margin:4px 0;padding-left:20px;}' +
      '.pt-divider{display:flex;align-items:center;gap:8px;font-size:11.5px;color:var(--pt-muted);margin:2px 0;}' +
      '.pt-divider::before,.pt-divider::after{content:"";flex:1;height:1px;background:var(--pt-line);}' +
      '.pt-drawer-foot{padding:10px 12px;border-top:1px solid var(--pt-line);background:var(--pt-bg);display:flex;flex-direction:column;gap:6px;}' +
      '.pt-drawer-err{font-size:12px;color:#D03B3B;}' +
      '.pt-composer-row{display:flex;align-items:flex-end;gap:8px;}' +
      '.pt-composer-input{flex:1;min-height:38px;max-height:150px;resize:vertical;box-sizing:border-box;padding:8px 10px;border-radius:8px;border:1px solid var(--pt-line);background:var(--pt-surface);color:var(--pt-text);font:13.5px/1.4 inherit;outline:none;}' +
      '.pt-composer-input:focus{border-color:var(--pt-accent);}' +
      '.pt-send-btn{all:unset;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;height:36px;padding:0 13px;border-radius:8px;font-size:13px;font-weight:600;background:var(--pt-accent);color:var(--pt-on-accent);flex:none;}' +
      '.pt-send-btn:disabled{opacity:0.5;cursor:default;}';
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

  function rememberMember(roomId, userId, displayName) {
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
  }

  function ensureRoomMembers(roomId) {
    if (!roomId) return Promise.resolve(new Map());
    var existing = roomMembersCache.get(roomId);
    if (existing && existing.size > 1) return Promise.resolve(existing);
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
          rememberMember(roomId, uid, info.display_name || '');
        }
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

  function extractThreadTitle(ev) {
    var c = (ev && ev.content) || {};
    var body = stripFallbackQuotePlain(
      (c['m.new_content'] && c['m.new_content'].body) || c.body || ''
    ).trim();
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
          rememberMember(rid, ev.state_key, ev.content.displayname || '');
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
              threadUiState.open &&
              threadUiState.roomId === rid &&
              threadUiState.rootId === rel.event_id
            ) {
              roomDirty = true;
            }
          }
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

  function formatUtcTime(ts) {
    if (!ts) return '';
    var d = new Date(Number(ts));
    if (isNaN(d.getTime())) return '';
    var now = new Date();
    var hh = String(d.getUTCHours()).padStart(2, '0');
    var mm = String(d.getUTCMinutes()).padStart(2, '0');
    var sameDay =
      d.getUTCFullYear() === now.getUTCFullYear() &&
      d.getUTCMonth() === now.getUTCMonth() &&
      d.getUTCDate() === now.getUTCDate();
    if (sameDay) return hh + ':' + mm + ' UTC';
    var mo = String(d.getUTCMonth() + 1).padStart(2, '0');
    var da = String(d.getUTCDate()).padStart(2, '0');
    return mo + '-' + da + ' ' + hh + ':' + mm + ' UTC';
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
        var s = escapeHtml(tok.value);
        s = s.replace(
          /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
          '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
        );
        s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
        s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
        s = s.replace(/\n/g, '<br />');
        parts.push(s);
      }
    }
    return parts.join('');
  }

  function markdownToMatrixHtml(body) {
    var codeRe = /```[\s\S]*?```|`[^`\n]+`/g;
    var out = [];
    var last = 0;
    var m;
    while ((m = codeRe.exec(body)) !== null) {
      if (m.index > last) {
        out.push(formatInlineMarkdownAndMath(body.slice(last, m.index)));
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
      out.push(formatInlineMarkdownAndMath(body.slice(last)));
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

  function buildMessageBodyDom(ev) {
    var c = (ev && ev.content) || {};
    var eff = (c['m.new_content'] && typeof c['m.new_content'] === 'object') ? c['m.new_content'] : c;
    if (eff.msgtype === 'm.image' && eff.url) {
      var wrap = document.createElement('div');
      var imgUrl = eff.url.indexOf('mxc://') === 0 ? mxcToHttpUrl(eff.url) : eff.url;
      if (imgUrl) {
        var img = document.createElement('img');
        img.setAttribute('src', imgUrl);
        img.setAttribute('alt', eff.body || 'image');
        wrap.appendChild(img);
      }
      return wrap;
    }
    if (typeof eff.formatted_body === 'string' && eff.format === 'org.matrix.custom.html') {
      var htmlStr = eff.formatted_body;
      if (htmlStr.indexOf('$') !== -1 && htmlStr.indexOf('data-mx-maths') === -1) {
        var up = upgradeHtmlMath(htmlStr);
        if (up !== null) htmlStr = up;
      }
      var dom = sanitizeMatrixHtml(htmlStr);
      renderMathInContainer(dom);
      return dom;
    }
    var plain = stripFallbackQuotePlain(eff.body || '');
    var genHtml = markdownToMatrixHtml(plain);
    var plainDom = sanitizeMatrixHtml(genHtml);
    renderMathInContainer(plainDom);
    return plainDom;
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

  var THREAD_ICON_SVG =
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="flex:none;">' +
    '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>' +
    '<path d="M8 9h8M8 13h5"/>' +
    '</svg>';
  var PIN_ICON_SVG =
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="flex:none;">' +
    '<line x1="12" y1="17" x2="12" y2="22"/>' +
    '<path d="M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z"/>' +
    '</svg>';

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
    drawer.setAttribute('aria-label', 'Thread');
    drawer.innerHTML =
      '<div class="pt-drawer-head">' +
      '  <span style="display:inline-flex;color:var(--pt-accent);flex:none;">' +
      THREAD_ICON_SVG +
      '</span>' +
      '  <div class="pt-drawer-titles">' +
      '    <div class="pt-drawer-title" data-pt-title>Thread</div>' +
      '    <div class="pt-drawer-sub" data-pt-sub></div>' +
      '  </div>' +
      '  <button type="button" class="pt-icon-btn" data-pt-pin title="Pin/unpin thread card in sidebar">' +
      PIN_ICON_SVG +
      '</button>' +
      '  <button type="button" class="pt-icon-btn" data-pt-close title="Close thread (Esc)" aria-label="Close thread">✕</button>' +
      '</div>' +
      '<div class="pt-drawer-list" data-pt-list></div>' +
      '<div class="pt-drawer-foot">' +
      '  <div class="pt-drawer-err" data-pt-err style="display:none;"></div>' +
      '  <div class="pt-composer-row">' +
      '    <textarea class="pt-composer-input" data-pt-input rows="2" placeholder="Reply in thread… (Enter to send, Shift+Enter for newline)"></textarea>' +
      '    <button type="button" class="pt-send-btn" data-pt-send>Send</button>' +
      '  </div>' +
      '</div>';

    drawer.querySelector('[data-pt-close]').addEventListener('click', function () {
      closeThreadDrawer();
    });
    drawer.querySelector('[data-pt-pin]').addEventListener('click', function () {
      toggleActiveThreadPin();
    });
    var inputEl = drawer.querySelector('[data-pt-input]');
    var sendBtn = drawer.querySelector('[data-pt-send]');
    sendBtn.addEventListener('click', function () {
      submitThreadComposer();
    });
    inputEl.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        submitThreadComposer();
      } else if (ev.key === 'Escape') {
        ev.preventDefault();
        closeThreadDrawer();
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
    threadUiState.rootId = null;
    threadUiState.error = '';
    document.body.classList.remove('pewter-thread-drawer-open');
    scheduleThreadsUiSync();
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

    if (!threadUiState.open) {
      document.body.classList.remove('pewter-thread-drawer-open');
      return;
    }
    document.body.classList.add('pewter-thread-drawer-open');

    var roomLabel = roomDisplayLabel(threadUiState.roomId || '');
    if (threadUiState.error) {
      errEl.style.display = 'block';
      errEl.textContent = threadUiState.error;
    } else {
      errEl.style.display = 'none';
      errEl.textContent = '';
    }
    sendBtn.disabled = !!threadUiState.sending;

    if (threadUiState.mode === 'create') {
      titleEl.textContent = 'New thread';
      subEl.textContent = roomLabel + ' · Creates a pinned thread card';
      pinBtn.style.display = 'none';
      inputEl.placeholder = 'Thread starter (e.g. 🧭 **Topic** — summary)…';
      sendBtn.textContent = threadUiState.sending ? 'Creating…' : 'Create';
      listEl.innerHTML =
        '<div style="color:var(--pt-muted);font-size:13px;padding:8px 4px;">' +
        'Start a new thread in <strong>' +
        escapeHtml(roomLabel) +
        '</strong>. Tip: lead with <code>**Title**</code> (optionally with an emoji) to set a crisp sidebar card label.' +
        '</div>';
      return;
    }

    pinBtn.style.display = 'inline-flex';
    var roomRec = roomThreadsCache.get(threadUiState.roomId || '');
    var isPinned = !!(roomRec && roomRec.pinnedSet && roomRec.pinnedSet.has(threadUiState.rootId));
    pinBtn.setAttribute('data-pinned', isPinned ? '1' : '0');
    pinBtn.title = isPinned ? 'Pinned in sidebar (click to unpin)' : 'Pin thread card in sidebar';
    inputEl.placeholder = 'Reply in thread… (Enter to send, Shift+Enter for newline)';
    sendBtn.textContent = threadUiState.sending ? 'Sending…' : 'Send';

    var rootEv = threadUiState.rootEvent;
    titleEl.textContent = rootEv ? extractThreadTitle(rootEv) : 'Thread';
    var replyCount = threadUiState.replies.length;
    subEl.textContent =
      roomLabel +
      ' · ' +
      (replyCount === 1 ? '1 reply' : replyCount + ' replies');

    listEl.innerHTML = '';
    if (threadUiState.loading && !rootEv) {
      var loadDiv = document.createElement('div');
      loadDiv.style.cssText = 'color:var(--pt-muted);font-size:13px;padding:10px 4px;';
      loadDiv.textContent = 'Loading thread…';
      listEl.appendChild(loadDiv);
      return;
    }

    function appendEventCard(ev, isRoot) {
      if (!ev) return;
      var card = document.createElement('div');
      card.className = 'pt-msg' + (isRoot ? ' pt-msg-root' : '');
      var meta = document.createElement('div');
      meta.className = 'pt-msg-meta';
      var sEl = document.createElement('span');
      sEl.className = 'pt-msg-sender';
      sEl.textContent = senderLabel(threadUiState.roomId, ev.sender);
      var tEl = document.createElement('span');
      tEl.className = 'pt-msg-time';
      tEl.textContent = formatUtcTime(ev.origin_server_ts);
      meta.appendChild(sEl);
      meta.appendChild(tEl);

      var bodyWrap = document.createElement('div');
      bodyWrap.className = 'pt-msg-body';
      bodyWrap.appendChild(buildMessageBodyDom(ev));

      card.appendChild(meta);
      card.appendChild(bodyWrap);
      listEl.appendChild(card);
    }

    if (rootEv) {
      appendEventCard(rootEv, true);
    }

    var divLine = document.createElement('div');
    divLine.className = 'pt-divider';
    divLine.textContent =
      replyCount === 0
        ? 'No replies yet'
        : replyCount === 1
          ? '1 reply'
          : replyCount + ' replies';
    listEl.appendChild(divLine);

    for (var i = 0; i < threadUiState.replies.length; i += 1) {
      appendEventCard(threadUiState.replies[i], false);
    }
    listEl.scrollTop = listEl.scrollHeight;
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

  function openThreadDrawer(roomId, rootId, sidebarAnchor) {
    if (!roomId || !rootId) return;
    navigateSidebarToRoomIfNeeded(roomId, sidebarAnchor);
    collapseCinnySideDrawerIfTight();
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

  function openNewThreadCreator(roomId, sidebarAnchor) {
    if (!roomId) return;
    navigateSidebarToRoomIfNeeded(roomId, sidebarAnchor);
    collapseCinnySideDrawerIfTight();
    threadUiState.open = true;
    threadUiState.mode = 'create';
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

  function submitThreadComposer() {
    if (threadUiState.sending || !threadUiState.open || !threadUiState.roomId) return;
    var drawer = ensureThreadDrawerDom();
    var inputEl = drawer.querySelector('[data-pt-input]');
    var body = String((inputEl && inputEl.value) || '').trim();
    if (!body) return;

    var roomId = threadUiState.roomId;
    var isCreate = threadUiState.mode === 'create';
    var rootId = threadUiState.rootId;
    threadUiState.sending = true;
    threadUiState.error = '';
    renderThreadDrawerContents();

    ensureRoomMembers(roomId)
      .then(function () {
        var txnId = 'pt' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
        var formatted = markdownToMatrixHtml(body);
        var payload = {
          msgtype: 'm.text',
          body: body,
          format: 'org.matrix.custom.html',
          formatted_body: formatted,
          'm.mentions': computeMentionsForRoom(roomId, body),
        };
        if (!isCreate && rootId) {
          var lastReply =
            threadUiState.replies.length > 0
              ? threadUiState.replies[threadUiState.replies.length - 1].event_id
              : rootId;
          payload['m.relates_to'] = {
            rel_type: 'm.thread',
            event_id: rootId,
            is_falling_back: true,
            'm.in_reply_to': { event_id: lastReply || rootId },
          };
        }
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
      })
      .then(function (sent) {
        var newEid = sent && sent.event_id;
        if (inputEl) inputEl.value = '';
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

  function buildSidebarThreadTreeDom(roomId, record, roomAnchor) {
    var items = (record && record.items) || [];
    var collapsed = isRoomThreadsCollapsed(roomId);
    var seenMap = loadSeenMap();
    var me = detectStoredUserId();

    var wrap = document.createElement('div');
    wrap.className = 'pewter-thread-tree';
    wrap.setAttribute('data-pewter-ui', '1');

    var head = document.createElement('div');
    head.className = 'pewter-thread-tree-head';

    var toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'pewter-thread-toggle';
    toggle.textContent =
      (collapsed ? '▸ ' : '▾ ') +
      (items.length === 1 ? '1 thread' : items.length + ' threads');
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
    addBtn.textContent = '+';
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
          if (isActive) btn.setAttribute('data-active', '1');
          if (isUnread) btn.setAttribute('data-unread', '1');
          btn.title = item.title + (item.count > 0 ? ' (' + item.count + ' replies)' : '');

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
            var activeKey =
              threadUiState.open && threadUiState.roomId === roomId
                ? threadUiState.rootId || threadUiState.mode
                : '';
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

  function syncRoomHeaderAndTimelineThreads() {
    if (!storedAccessToken()) return;
    var roomKey = currentActiveRoomKey();
    if (!roomKey) return;

    resolveRoomKeyToId(roomKey).then(function (roomId) {
      if (!roomId || currentActiveRoomKey() !== roomKey) return;
      fetchRoomThreads(roomId, false).then(function (rec) {
        if (currentActiveRoomKey() !== roomKey) return;
        var items = (rec && rec.items) || [];
        var byRoot = new Map();
        for (var i = 0; i < items.length; i += 1) {
          byRoot.set(items[i].rootId, items[i]);
        }
        var replyToRoot = (rec && rec.replyToRoot) || new Map();

        // Mount "+ Thread" button in room header's right-hand action cluster (before Search/Pins/Members)
        var roomCol = findMainRoomColumn();
        var headerEl = roomCol && roomCol.firstElementChild;
        if (headerEl) {
          var existingHdrBtn = headerEl.querySelector('[data-pewter-new-thread-hdr]');
          var hdrCountStr = items.length > 0 ? '+ Thread (' + items.length + ')' : '+ Thread';
          if (!existingHdrBtn) {
            var headerRow =
              headerEl.children.length === 1 && headerEl.firstElementChild
                ? headerEl.firstElementChild
                : headerEl;
            var rightBox = headerRow.lastElementChild || headerRow;
            var hbtn = document.createElement('button');
            hbtn.type = 'button';
            hbtn.className = 'pewter-header-threads-btn';
            hbtn.setAttribute('data-pewter-ui', '1');
            hbtn.setAttribute('data-pewter-new-thread-hdr', '1');
            hbtn.title = 'Start a new thread in this channel';
            hbtn.dataset.pewterRoomId = roomId;
            hbtn.dataset.pewterLabel = hdrCountStr;
            hbtn.innerHTML = THREAD_ICON_SVG + '<span>' + escapeHtml(hdrCountStr) + '</span>';
            hbtn.addEventListener('click', function (ev) {
              ev.preventDefault();
              ev.stopPropagation();
              openNewThreadCreator(hbtn.dataset.pewterRoomId || roomId, null);
            });
            rightBox.insertBefore(hbtn, rightBox.firstChild);
          } else {
            existingHdrBtn.dataset.pewterRoomId = roomId;
            if (existingHdrBtn.dataset.pewterLabel !== hdrCountStr) {
              existingHdrBtn.dataset.pewterLabel = hdrCountStr;
              existingHdrBtn.innerHTML =
                THREAD_ICON_SVG + '<span>' + escapeHtml(hdrCountStr) + '</span>';
            }
          }
        }

        // Annotate root messages and known thread replies in main timeline
        var msgNodes = document.querySelectorAll('[data-message-id]');
        for (var m = 0; m < msgNodes.length; m += 1) {
          (function (msgEl) {
            var mid = msgEl.getAttribute('data-message-id');
            if (!mid) return;
            var rootInfo = byRoot.get(mid);
            var parentRootId = !rootInfo ? replyToRoot.get(mid) : null;
            var parentInfo = parentRootId ? byRoot.get(parentRootId) : null;
            var existingBadge = msgEl.querySelector('[data-pewter-msg-thread]');

            if (!rootInfo && !parentRootId) {
              if (existingBadge) existingBadge.remove();
              return;
            }

            var sig = rootInfo
              ? 'root:' + rootInfo.rootId + ':' + rootInfo.count
              : 'reply:' + parentRootId + ':' + ((parentInfo && parentInfo.title) || '');
            if (existingBadge && existingBadge.dataset.pewterSig === sig) return;
            if (existingBadge) existingBadge.remove();

            var badge = document.createElement('button');
            badge.type = 'button';
            badge.setAttribute('data-pewter-ui', '1');
            badge.setAttribute('data-pewter-msg-thread', '1');
            badge.dataset.pewterSig = sig;

            if (rootInfo) {
              badge.className = 'pewter-timeline-pill';
              var pillLabel =
                rootInfo.count > 0
                  ? (rootInfo.count === 1 ? '1 reply' : rootInfo.count + ' replies') +
                    ' · View thread'
                  : 'Open thread';
              badge.innerHTML = THREAD_ICON_SVG + '<span>' + escapeHtml(pillLabel) + '</span>';
              badge.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                openThreadDrawer(roomId, rootInfo.rootId, null);
              });
            } else if (parentRootId) {
              badge.className = 'pewter-timeline-chip';
              var chipLabel = '↪ in ' + ((parentInfo && parentInfo.title) || 'thread');
              badge.innerHTML = THREAD_ICON_SVG + '<span>' + escapeHtml(chipLabel) + '</span>';
              badge.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                openThreadDrawer(roomId, parentRootId, null);
              });
            }

            msgEl.appendChild(badge);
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
        threadUiState.lastUrl = window.location.pathname;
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

  window.addEventListener(
    'keydown',
    function (ev) {
      if (
        ev &&
        ev.key === 'Escape' &&
        voiceState.mode !== 'recording' &&
        threadUiState.open
      ) {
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
