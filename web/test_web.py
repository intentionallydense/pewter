from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent
SERVER_DIR = WEB_DIR.parent / "server"
sys.path.insert(0, str(WEB_DIR))
sys.path.insert(0, str(SERVER_DIR))

import build_pewter_web as bpw  # noqa: E402
from waker.matrix import pewter_room_defaults  # noqa: E402


FAKE_SILVER_BLOCK = ";".join(
    f"--v{i}: {val}"
    for i, val in enumerate([
        "#DEDEDE", "#D3D3D3", "#C7C7C7", "#BBBBBB", "#000000",
        "#EAEAEA", "#DEDEDE", "#D3D3D3", "#C7C7C7", "#000000",
        "#DEDEDE", "#D3D3D3", "#C7C7C7", "#BBBBBB", "#000000",
        "#1245A8", "#103E97", "#0F3B8F", "#0E3786", "#FFFFFF",
        "#C4D0E9", "#B8C7E5", "#ACBEE1", "#A0B5DC", "#0D3076",
        "#000000", "#171717", "#232323", "#2F2F2F", "#EAEAEA",
        "#C7C7C7", "#BBBBBB", "#AFAFAF", "#A4A4A4", "#0C0C0C",
        "#017343", "#01683C", "#016239", "#015C36", "#FFFFFF",
        "#BFDCD0", "#B3D5C7", "#A6CEBD", "#99C7B4", "#01512F",
        "#864300", "#793C00", "#723900", "#6B3600", "#FFFFFF",
        "#E1D0BF", "#DBC7B2", "#D5BDA6", "#CFB499", "#5E2F00",
        "#9D0F0F", "#8D0E0E", "#850D0D", "#7E0C0C", "#FFFFFF",
        "#E7C3C3", "#E2B7B7", "#DDABAB", "#D89F9F", "#6E0B0B",
        "rgba(0 0 0 / 50%)", "rgba(0 0 0 / 20%)", "rgba(0 0 0 / 50%)",
    ])
)


class PewterWebTests(unittest.TestCase):
    def test_config_json_locked_to_pewter(self):
        cfg = json.loads((WEB_DIR / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["defaultHomeserver"], 0)
        self.assertEqual(cfg["homeserverList"], ["pewter.intentiondense.net"])
        self.assertFalse(cfg["allowCustomHomeservers"])
        for bucket in ("spaces", "rooms", "servers"):
            for item in cfg["featuredCommunities"][bucket]:
                self.assertIn("pewter.intentiondense.net", item)

    def test_extract_and_build_removes_inline_script(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cinny = root / "cinny"
            (cinny / "assets").mkdir(parents=True)
            (cinny / "assets" / "index-abc.css").write_text(f"._silver{{{FAKE_SILVER_BLOCK}}}", encoding="utf-8")
            (cinny / "assets" / "index-abc.js").write_text("console.log('ok');", encoding="utf-8")
            (cinny / "index.html").write_text(
                '<!DOCTYPE html><html><head><title>Cinny</title>'
                '<meta name="theme-color" content="#000000" />'
                '<link id="favicon" rel="shortcut icon" href="/assets/fav.ico" />'
                '<script type="module" crossorigin src="/assets/index-abc.js"></script>'
                '<link rel="stylesheet" crossorigin href="/assets/index-abc.css">'
                '</head><body id="appBody"><script>\n  window.global ||= window;\n</script>'
                '<div id="root"></div></body></html>',
                encoding="utf-8",
            )
            out = root / "out"
            sys_argv = sys.argv
            try:
                sys.argv = [
                    "build_pewter_web.py",
                    "--cinny-dist", str(cinny),
                    "--config", str(WEB_DIR / "config.json"),
                    "--manifest", str(WEB_DIR / "manifest.json"),
                    "--favicon", str(WEB_DIR / "favicon.svg"),
                    "--init-js", str(WEB_DIR / "pewter-init.js"),
                    "--out", str(out),
                ]
                bpw.main()
            finally:
                sys.argv = sys_argv

            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("<title>Pewter</title>", html)
            self.assertIn('src="/pewter-init.js"', html)
            self.assertIn('href="/pewter-theme.css"', html)
            self.assertNotIn("<script>", html)

            theme_css = (out / "pewter-theme.css").read_text(encoding="utf-8")
            self.assertIn("--v0: #EAE7DF;", theme_css)
            self.assertIn("--v15: #2E5275;", theme_css)
            self.assertIn("--v0: #141619;", theme_css)
            self.assertIn("--v15: #9BB9DA;", theme_css)

    def test_katex_bundle_extraction_and_head_tags(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cinny = root / "cinny"
            (cinny / "assets").mkdir(parents=True)
            (cinny / "assets" / "index-abc.css").write_text(f"._silver{{{FAKE_SILVER_BLOCK}}}", encoding="utf-8")
            (cinny / "assets" / "index-abc.js").write_text("console.log('ok');", encoding="utf-8")
            (cinny / "index.html").write_text(
                "<!DOCTYPE html><html><head><title>Cinny</title></head>"
                '<body id="appBody"><script>window.global ||= window;</script></body></html>',
                encoding="utf-8",
            )
            ktar = root / "katex.tar.gz"
            with tarfile.open(ktar, "w:gz") as tf:
                for name, body in [
                    ("katex/katex.min.js", b"window.katex={};"),
                    ("katex/katex.min.css", b".katex{}"),
                    ("katex/fonts/KaTeX_Main-Regular.woff2", b"WOFF2"),
                ]:
                    info = tarfile.TarInfo(name=name)
                    info.size = len(body)
                    tf.addfile(info, BytesIO(body))

            out = root / "out"
            sys_argv = sys.argv
            try:
                sys.argv = [
                    "build_pewter_web.py",
                    "--cinny-dist", str(cinny),
                    "--config", str(WEB_DIR / "config.json"),
                    "--manifest", str(WEB_DIR / "manifest.json"),
                    "--favicon", str(WEB_DIR / "favicon.svg"),
                    "--init-js", str(WEB_DIR / "pewter-init.js"),
                    "--katex-tarball", str(ktar),
                    "--out", str(out),
                ]
                bpw.main()
            finally:
                sys.argv = sys_argv

            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="/katex/katex.min.css"', html)
            self.assertIn('src="/katex/katex.min.js"', html)
            self.assertNotIn("<script>", html)
            self.assertTrue((out / "katex" / "katex.min.js").is_file())
            self.assertTrue((out / "katex" / "katex.min.css").is_file())
            self.assertTrue((out / "katex" / "fonts" / "KaTeX_Main-Regular.woff2").is_file())

    def test_init_js_power_levels_match_waker_defaults(self):
        sn = "pewter.intentiondense.net"
        expected = pewter_room_defaults(f"@admin:{sn}", [f"@weft:{sn}", f"@mica:{sn}"])[
            "power_level_content_override"
        ]
        init_js = (WEB_DIR / "pewter-init.js").read_text(encoding="utf-8")
        for ev_type, level in expected["events"].items():
            self.assertIn(f"'{ev_type}': {level}", init_js)
        self.assertIn("notifications: { room: 50 }", init_js)
        self.assertIn("fetchAuthenticatedBlobUrl", init_js)
        self.assertIn("hasAuthorizationHeader", init_js)
        self.assertIn("withBearerHeader", init_js)
        self.assertIn("requestSession", init_js)
        self.assertIn("syncSwSession", init_js)
        self.assertIn("mountPewterVoiceButton", init_js)
        self.assertIn("ensurePewterDictatePoller", init_js)
        self.assertIn("/_pewter/dictate/events", init_js)
        self.assertIn("/_pewter/transcribe", init_js)
        self.assertIn("syncSidebarThreadCards", init_js)
        self.assertIn("pewter-thread-drawer", init_js)
        self.assertIn("syncThreadPaneGeometry", init_js)
        self.assertIn("openThreadListDrawer", init_js)
        self.assertIn("sampleTimelineNameColors", init_js)
        self.assertIn("/relations/", init_js)
        self.assertIn("?dir=b&limit=100", init_js)
        self.assertIn("sanitizeMatrixHtml", init_js)

        nginx_nix = (WEB_DIR / "nginx.nix").read_text(encoding="utf-8")
        self.assertIn('^~ /_pewter/transcribe', nginx_nix)

    @unittest.skipUnless(shutil.which("node"), "node required for JS syntax/runtime check")
    def test_init_js_valid_syntax_and_thread_title_extraction(self):
        init_path = WEB_DIR / "pewter-init.js"
        chk = subprocess.run(["node", "--check", str(init_path)], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        # Verify sidebar thread card rendering & MSC3440 send payload in a minimal DOM stub
        script = f"""
        const fs = require('fs');
        const code = fs.readFileSync({json.dumps(str(init_path))}, 'utf8');
        const sent = [];
        global.window = global;
        window.location = {{ origin: 'https://pewter.intentiondense.net', host: 'pewter.intentiondense.net', pathname: '/home/%23research%3Apewter.intentiondense.net/' }};
        const store = new Map([
          ['cinny_access_token', 'tok123'],
          ['cinny_user_id', '@mica:pewter.intentiondense.net'],
          ['cinny_hs_base_url', 'https://pewter.intentiondense.net'],
        ]);
        window.localStorage = {{
          get length() {{ return store.size; }},
          key: (i) => Array.from(store.keys())[i],
          getItem: (k) => store.has(k) ? store.get(k) : null,
          setItem: (k, v) => store.set(k, String(v)),
          removeItem: (k) => store.delete(k),
        }};
        window.navigator = {{}};
        window.addEventListener = () => {{}};
        window.getComputedStyle = () => ({{ display: 'block', flexDirection: 'row' }});
        window.MutationObserver = class {{ observe() {{}} }};
        window.DOMParser = class {{
          parseFromString(s) {{
            return {{ body: {{ firstElementChild: {{ childNodes: [] }}, childNodes: [] }} }};
          }}
        }};
        window.fetch = async (url, init) => {{
          sent.push({{ url, init }});
          if (url.includes('/directory/room/')) return {{ ok: true, json: async () => ({{ room_id: '!r:pewter.intentiondense.net' }}) }};
          if (url.includes('/threads')) return {{ ok: true, json: async () => ({{ chunk: [{{
            event_id: '$root1', sender: '@weft:pewter.intentiondense.net', origin_server_ts: 1000, type: 'm.room.message',
            content: {{ msgtype: 'm.text', body: '🧠 **Introspection** (few-shot readout)' }},
            unsigned: {{ 'm.relations': {{ 'm.thread': {{ count: 2, latest_event: {{ event_id: '$rep2', origin_server_ts: 2000, sender: '@weft:pewter.intentiondense.net' }} }} }} }}
          }}] }}) }};
          if (url.includes('/m.room.pinned_events')) return {{ ok: true, json: async () => ({{ pinned: ['$root1', '$pin2'] }}) }};
          if (url.includes('/event/%24pin2')) return {{ ok: true, json: async () => ({{
            event_id: '$pin2', sender: '@mica:pewter.intentiondense.net', origin_server_ts: 1500, type: 'm.room.message',
            content: {{ msgtype: 'm.text', body: '🕰️ **Clock ring** (Qwen3-8B)' }}
          }}) }};
          return {{ ok: true, json: async () => ({{}}) }};
        }};
        const mkEl = (tag) => ({{
          tagName: tag.toUpperCase(),
          children: [],
          childNodes: [],
          style: {{}},
          dataset: {{}},
          classList: {{ add() {{}}, remove() {{}} }},
          attributes: new Map(),
          setAttribute(k, v) {{ this.attributes.set(k, String(v)); }},
          getAttribute(k) {{ return this.attributes.get(k) || null; }},
          hasAttribute(k) {{ return this.attributes.has(k); }},
          appendChild(c) {{ c.parentElement = this; this.children.push(c); this.childNodes.push(c); return c; }},
          replaceChild(n, o) {{ const i = this.children.indexOf(o); if (i >= 0) this.children[i] = n; n.parentElement = this; }},
          insertBefore(n) {{ return this.appendChild(n); }},
          remove() {{}},
          addEventListener() {{}},
          querySelector() {{ return null; }},
          querySelectorAll() {{ return []; }},
          get lastElementChild() {{ return this.children[this.children.length - 1] || null; }},
          get firstElementChild() {{ return this.children[0] || null; }},
        }});
        const qa = mkEl('div');
        qa.setAttribute('data-index', '0');
        const anchor = mkEl('a');
        anchor.setAttribute('href', '/home/%23research%3Apewter.intentiondense.net');
        anchor.textContent = 'research';
        anchor.closest = () => qa;
        qa.querySelector = (sel) => sel === 'a[href]' ? anchor : (qa.children[1] || null);
        qa.appendChild(anchor);
        global.document = {{
          readyState: 'complete',
          title: 'Cinny',
          head: mkEl('head'),
          body: Object.assign(mkEl('body'), {{ contains: () => true }}),
          documentElement: mkEl('html'),
          createElement: mkEl,
          createTextNode: (t) => ({{ nodeType: 3, nodeValue: t }}),
          createDocumentFragment: () => mkEl('frag'),
          getElementById: () => null,
          querySelector: () => null,
          querySelectorAll: (sel) => sel === '[data-index] a[href]' ? [anchor] : [],
          addEventListener: () => {{}},
        }};
        eval(code);
        (async () => {{
          // Verify direct Authorization: Bearer injection on same-homeserver v1 media download (Dc video/audio bug fix)
          await window.fetch('https://pewter.intentiondense.net/_matrix/client/v1/media/download/pewter.intentiondense.net/vid123', {{ method: 'GET' }});
          const mediaCall = sent.find(x => x.url.includes('/_matrix/client/v1/media/download/pewter.intentiondense.net/vid123'));
          if (!mediaCall || !mediaCall.init || !mediaCall.init.headers || mediaCall.init.headers.Authorization !== 'Bearer tok123') {{
            console.error('MISSING_MEDIA_BEARER', mediaCall);
            process.exit(3);
          }}
          // Verify cross-origin URLs NEVER receive our Matrix Bearer token
          await window.fetch('https://example.org/_matrix/client/v1/media/download/example.org/other', {{ method: 'GET' }});
          const foreignCall = sent.find(x => x.url.includes('https://example.org/'));
          if (!foreignCall || (foreignCall.init && foreignCall.init.headers && foreignCall.init.headers.Authorization)) {{
            console.error('LEAKED_BEARER_TO_FOREIGN_ORIGIN', foreignCall);
            process.exit(4);
          }}
        }})();
        setTimeout(() => {{
          const tree = qa.children[1];
          const cardList = tree && tree.children[1];
          const titles = cardList ? cardList.children.map(b => b.children[0].textContent) : [];
          if (titles.length !== 2 || !titles[0].includes('Introspection') || !titles[1].includes('Clock ring')) {{
            console.error('BAD_TITLES', titles);
            process.exit(2);
          }}
          console.log('EVAL_OK', JSON.stringify(titles));
        }}, 50);
        """
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("EVAL_OK", res.stdout)

    @unittest.skipUnless(shutil.which("node"), "node required for JS runtime check")
    def test_dictate_events_feed_auto_insert_chip_and_dedup(self):
        init_path = WEB_DIR / "pewter-init.js"
        script = f"""
        const fs = require('fs');
        const code = fs.readFileSync({json.dumps(str(init_path))}, 'utf8');
        global.window = global;
        window.location = {{ origin: 'https://pewter.intentiondense.net', host: 'pewter.intentiondense.net', pathname: '/home/%23suggestions%3Apewter.intentiondense.net/' }};
        const store = new Map([
          ['cinny_access_token', 'tok_dict'],
          ['cinny_user_id', '@sylvia:pewter.intentiondense.net'],
          ['cinny_hs_base_url', 'https://pewter.intentiondense.net'],
        ]);
        window.localStorage = {{
          get length() {{ return store.size; }},
          key: (i) => Array.from(store.keys())[i],
          getItem: (k) => store.has(k) ? store.get(k) : null,
          setItem: (k, v) => store.set(k, String(v)),
          removeItem: (k) => store.delete(k),
        }};
        window.navigator = {{ userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)', maxTouchPoints: 0 }};
        window.addEventListener = () => {{}};
        window.getComputedStyle = () => ({{ display: 'block', flexDirection: 'row' }});
        let mutCb = null;
        window.MutationObserver = class {{
          constructor(cb) {{ mutCb = cb; }}
          observe() {{}}
        }};
        window.DOMParser = class {{
          parseFromString() {{ return {{ body: {{ firstElementChild: {{ childNodes: [] }}, childNodes: [] }} }}; }}
        }};
        const mkEl = (tag) => ({{
          tagName: tag.toUpperCase(),
          nodeType: 1,
          children: [],
          childNodes: [],
          listeners: {{}},
          style: {{ setProperty() {{}} }},
          dataset: {{}},
          classList: {{ add() {{}}, remove() {{}} }},
          attributes: new Map(),
          setAttribute(k, v) {{ this.attributes.set(k, String(v)); }},
          getAttribute(k) {{ return this.attributes.get(k) || null; }},
          hasAttribute(k) {{ return this.attributes.has(k); }},
          removeAttribute(k) {{ this.attributes.delete(k); }},
          appendChild(c) {{ c.parentElement = this; c.parentNode = this; this.children.push(c); this.childNodes.push(c); return c; }},
          insertBefore(n, ref) {{
            n.parentElement = this; n.parentNode = this;
            const i = ref ? this.children.indexOf(ref) : -1;
            if (i >= 0) this.children.splice(i, 0, n); else this.children.unshift(n);
            this.childNodes = this.children.slice();
            return n;
          }},
          remove() {{
            if (this.parentElement) {{
              const idx = this.parentElement.children.indexOf(this);
              if (idx >= 0) this.parentElement.children.splice(idx, 1);
            }}
          }},
          addEventListener(ev, fn) {{ (this.listeners[ev] = this.listeners[ev] || []).push(fn); }},
          dispatchEvent(ev) {{
            const list = this.listeners[ev.type] || [];
            list.forEach(fn => fn(ev));
            return true;
          }},
          focus() {{}},
          setSelectionRange() {{}},
          closest() {{ return null; }},
          querySelector(sel) {{
            for (const c of this.children) {{
              if (sel === '[data-pt-input]' && c.hasAttribute('data-pt-input')) return c;
              if (sel === '.pt-drawer-foot' && c.className === 'pt-drawer-foot') return c;
              const hit = c.querySelector && c.querySelector(sel);
              if (hit) return hit;
            }}
            return null;
          }},
          querySelectorAll(sel) {{
            const out = [];
            const walk = (n) => {{
              for (const c of n.children || []) {{
                if (sel === '[data-slate-string]' && c.hasAttribute('data-slate-string')) out.push(c);
                if (sel === '[data-pewter-dictate-bar]' && c.hasAttribute('data-pewter-dictate-bar')) out.push(c);
                walk(c);
              }}
            }};
            walk(this);
            return out;
          }},
          get firstChild() {{ return this.children[0] || null; }},
          get lastElementChild() {{ return this.children[this.children.length - 1] || null; }},
          get firstElementChild() {{ return this.children[0] || null; }},
        }});

        // Build RoomInput host hierarchy: host -> bar -> wrap -> ed -> slateLeaf
        const host = mkEl('div');
        const bar = mkEl('div');
        const leftBox = mkEl('div');
        const wrap = mkEl('div');
        const rightBox = mkEl('div');
        const ed = mkEl('div');
        ed.setAttribute('data-editable-name', 'RoomInput');
        ed.setAttribute('data-slate-editor', 'true');
        const slateLeaf = mkEl('span');
        slateLeaf.setAttribute('data-slate-string', 'true');
        slateLeaf.textContent = '';
        ed.appendChild(slateLeaf);
        wrap.appendChild(ed);
        bar.appendChild(leftBox);
        bar.appendChild(wrap);
        bar.appendChild(rightBox);
        host.appendChild(bar);

        const body = Object.assign(mkEl('body'), {{ contains: () => true }});
        body.appendChild(host);

        const nowSec = Date.now() / 1000;
        let pollStep = 0;
        const pollUrls = [];
        window.fetch = async (url, init) => {{
          if (url.startsWith('/_pewter/dictate/events')) {{
            pollUrls.push(url);
            pollStep += 1;
            if (pollStep === 1) {{
              // Initial sync omits after, sets cursor to 10
              return {{ ok: true, status: 200, json: async () => ({{ epoch: 'ep1', items: [], next: 10 }}) }};
            }}
            if (pollStep === 2) {{
              // Desktop default: should render 1-click Insert chip (since composer doesn't have it)
              return {{ ok: true, status: 200, json: async () => ({{
                epoch: 'ep1',
                items: [{{ id: 'd1', seq: 11, text: 'whispered from wrist', source: 'watch', ts: nowSec }}],
                next: 11,
              }}) }};
            }}
            if (pollStep === 3) {{
              // Simulate germanium-paster having pasted AND pressed Return (so composer was already cleared,
              // leaving only the capture-phase 'paste' event in recentLocal)!
              docListeners['paste'].forEach(fn => fn({{ clipboardData: {{ getData: () => 'already pasted and sent by mac' }} }}));
              slateLeaf.textContent = '';
              return {{ ok: true, status: 200, json: async () => ({{
                epoch: 'ep1',
                items: [{{ id: 'd2', seq: 12, text: 'already pasted and sent by mac', source: 'watch', ts: nowSec }}],
                next: 12,
              }}) }};
            }}
            return new Promise(() => {{}}); // park long-poll cleanly
          }}
          return {{ ok: true, status: 200, json: async () => ({{}}) }};
        }};

        const docListeners = {{}};
        global.document = {{
          readyState: 'complete',
          visibilityState: 'visible',
          title: 'Pewter',
          head: mkEl('head'),
          body,
          documentElement: mkEl('html'),
          createElement: mkEl,
          createTextNode: (t) => ({{ nodeType: 3, nodeValue: t }}),
          createDocumentFragment: () => mkEl('frag'),
          getElementById: () => null,
          querySelector: (sel) => {{
            if (sel.includes('RoomInput')) return ed;
            return body.querySelector(sel);
          }},
          querySelectorAll: (sel) => body.querySelectorAll(sel),
          addEventListener: (ev, fn) => {{ (docListeners[ev] = docListeners[ev] || []).push(fn); }},
          dispatchEvent: () => true,
        }};

        eval(code);

        setTimeout(() => {{
          if (pollUrls[0] !== '/_pewter/dictate/events?wait=0') {{
            console.error('BAD_INITIAL_SYNC', pollUrls);
            process.exit(2);
          }}
          if (pollUrls[1] !== '/_pewter/dictate/events?after=10&wait=25') {{
            console.error('BAD_SECOND_POLL', pollUrls);
            process.exit(3);
          }}
          // Step 2 delivered d1 ('whispered from wrist') -> desktop chip existed until step 3's already-pasted-and-sent item cleared banners & did NOT show a ghost chip for d2!
          const bars = body.querySelectorAll('[data-pewter-dictate-bar]');
          if (bars.length !== 0) {{
            console.error('EXPECTED_DEDUP_TO_SUPPRESS_CHIP', bars.length);
            process.exit(4);
          }}
          console.log('DICTATE_FEED_OK', JSON.stringify(pollUrls.slice(0, 3)));
          process.exit(0);
        }}, 650);
        """
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("DICTATE_FEED_OK", res.stdout)

    def test_main_bundle_thread_reply_filter_and_cache_busted_filename(self):
        sample_js = (
            'const Cn={Annotation:"m.annotation",Replace:"m.replace",Thread:"m.thread"},'
            'Wn={RoomMessage:"m.room.message"},Fr={Text:"m.text",Emote:"m.emote",Notice:"m.notice"},'
            'N5=(t,e)=>{var i;const n=e.getContent(),r=(i=n["m.relates_to"])==null?void 0:i.rel_type;'
            'return e.getSender()===t.getUserId()&&(!r||r===Cn.Thread)&&e.getType()===Wn.RoomMessage&&'
            '(n.msgtype===Fr.Text||n.msgtype===Fr.Emote||n.msgtype===Fr.Notice)},'
            'Qq=t=>{var e,n;return((e=t.getRelation())==null?void 0:e.rel_type)===Cn.Annotation||'
            '((n=t.getRelation())==null?void 0:n.rel_type)===Cn.Replace};'
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cinny = root / "cinny"
            (cinny / "assets").mkdir(parents=True)
            (cinny / "assets" / "index-abc.css").write_text(f"._silver{{{FAKE_SILVER_BLOCK}}}", encoding="utf-8")
            (cinny / "assets" / "index-abc.js").write_text(sample_js, encoding="utf-8")
            (cinny / "assets" / "chunk-xyz.js").write_text("export const x=1;", encoding="utf-8")
            (cinny / "index.html").write_text(
                '<!DOCTYPE html><html><head><title>Cinny</title>'
                '<script type="module" crossorigin src="/assets/index-abc.js"></script>'
                '<link rel="stylesheet" crossorigin href="/assets/index-abc.css">'
                '</head><body id="appBody"><script>window.global ||= window;</script></body></html>',
                encoding="utf-8",
            )
            out = root / "out"
            sys_argv = sys.argv
            try:
                sys.argv = [
                    "build_pewter_web.py",
                    "--cinny-dist", str(cinny),
                    "--config", str(WEB_DIR / "config.json"),
                    "--manifest", str(WEB_DIR / "manifest.json"),
                    "--favicon", str(WEB_DIR / "favicon.svg"),
                    "--init-js", str(WEB_DIR / "pewter-init.js"),
                    "--out", str(out),
                    "--symlink",
                ]
                bpw.main()
            finally:
                sys.argv = sys_argv

            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertNotIn("/assets/index-abc.js", html)
            patched_files = list((out / "assets").glob("index-abc-pewter-*.js"))
            self.assertEqual(len(patched_files), 1)
            self.assertFalse(patched_files[0].is_symlink())
            self.assertTrue((out / "assets" / "chunk-xyz.js").is_symlink())
            self.assertIn(f'/assets/{patched_files[0].name}', html)

            if shutil.which("node"):
                check_js = (
                    patched_files[0].read_text(encoding="utf-8")
                    + "\nconst mkEv=(rel)=>({getSender:()=>'@s:p',getType:()=>'m.room.message',"
                    + "getContent:()=>({msgtype:'m.text',...(rel?{'m.relates_to':{rel_type:rel}}:{} )}),"
                    + "getRelation:()=>rel?{rel_type:rel}:null});"
                    + "const cli={getUserId:()=>'@s:p'};"
                    + "if(Qq(mkEv(null))!==false) process.exit(2);"
                    + "if(Qq(mkEv('m.thread'))!==true) process.exit(3);"
                    + "if(Qq(mkEv('m.annotation'))!==true) process.exit(4);"
                    + "if(N5(cli, mkEv(null))!==true) process.exit(5);"
                    + "if(N5(cli, mkEv('m.thread'))!==false) process.exit(6);"
                )
                r = subprocess.run(["node", "-e", check_js], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
