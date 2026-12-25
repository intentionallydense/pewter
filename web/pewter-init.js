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

  function applyAll() {
    applyPewterBranding();
    renderPewterMath();
    mountPewterVoiceButton();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', applyAll);
  } else {
    applyAll();
  }

  var obs = new MutationObserver(function () {
    applyAll();
  });
  obs.observe(document.documentElement, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['data-mx-maths'],
  });
})();
