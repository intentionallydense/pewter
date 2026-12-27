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
            'const __vite__mapDeps=(i,m=__vite__mapDeps,d=(m.f||(m.f=["assets/ReactPrism-p123.js","assets/ReactPrism-p123.css"])))=>i.map(i=>d[i]);'
            'let qR;'
            'const Cn={Annotation:"m.annotation",Replace:"m.replace",Thread:"m.thread"},'
            'Wn={RoomMessage:"m.room.message"},Fr={Text:"m.text",Emote:"m.emote",Notice:"m.notice"},'
            'N5=(t,e)=>{var i;const n=e.getContent(),r=(i=n["m.relates_to"])==null?void 0:i.rel_type;'
            'return e.getSender()===t.getUserId()&&(!r||r===Cn.Thread)&&e.getType()===Wn.RoomMessage&&'
            '(n.msgtype===Fr.Text||n.msgtype===Fr.Emote||n.msgtype===Fr.Notice)},'
            'Qq=t=>{var e,n;return((e=t.getRelation())==null?void 0:e.rel_type)===Cn.Annotation||'
            '((n=t.getRelation())==null?void 0:n.rel_type)===Cn.Replace};'
            'const CKe=(async()=>{qR={Sas:"m.sas.v1"};})();'
            'export async function bootCrypto(){await CKe;const m=await import("./index-crypto1.js");'
            'const p=await import("./ReactPrism-p123.js");const d=await import("./pdf-d456.js");'
            'return {sas:m.initRustCrypto(),prism:p.default,pdf:await d.loadLeaf(),deps:__vite__mapDeps([0,1])};}'
            'export{qR as V,CKe as __tla,Qq,N5};'
        )
        crypto_chunk = (
            'import{V as W}from"./index-abc.js";'
            'var rs={[W.Sas]:0};'
            'export function initRustCrypto(){return rs["m.sas.v1"]===0?W.Sas:"bad";}'
        )
        prism_chunk = 'import{V}from"./index-abc.js";export default V.Sas;'
        pdf_chunk = (
            'const __vite__mapDeps=(i,m=__vite__mapDeps,d=(m.f||(m.f=["assets/index-abc.js","assets/index-abc.css"])))=>i.map(i=>d[i]);'
            'import{V}from"./index-abc.js";'
            'export async function loadLeaf(){const m=await import("./index-abc.js");'
            'const lf=await import("./index-leaf9.js");return [V.Sas,m.V.Sas,lf.leaf,__vite__mapDeps([0])[0]];}'
        )
        leaf_chunk = 'export const leaf="leaf-ok";'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cinny = root / "cinny"
            (cinny / "assets").mkdir(parents=True)
            (cinny / "assets" / "index-abc.css").write_text(f"._silver{{{FAKE_SILVER_BLOCK}}}", encoding="utf-8")
            (cinny / "assets" / "index-abc.js").write_text(sample_js, encoding="utf-8")
            (cinny / "assets" / "index-crypto1.js").write_text(crypto_chunk, encoding="utf-8")
            (cinny / "assets" / "ReactPrism-p123.js").write_text(prism_chunk, encoding="utf-8")
            (cinny / "assets" / "pdf-d456.js").write_text(pdf_chunk, encoding="utf-8")
            (cinny / "assets" / "index-leaf9.js").write_text(leaf_chunk, encoding="utf-8")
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
            crypto_files = list((out / "assets").glob("index-crypto1-pewter-*.js"))
            prism_files = list((out / "assets").glob("ReactPrism-p123-pewter-*.js"))
            pdf_files = list((out / "assets").glob("pdf-d456-pewter-*.js"))
            self.assertEqual(len(patched_files), 1)
            self.assertEqual(len(crypto_files), 1)
            self.assertEqual(len(prism_files), 1)
            self.assertEqual(len(pdf_files), 1)
            self.assertFalse(patched_files[0].is_symlink())
            self.assertFalse(crypto_files[0].is_symlink())
            # Unrelated leaf chunk with zero references to dirty chunks stays an unchanged symlink:
            self.assertTrue((out / "assets" / "index-leaf9.js").is_symlink())
            self.assertFalse((out / "assets" / "index-abc.js").exists())
            self.assertFalse((out / "assets" / "index-crypto1.js").exists())
            self.assertIn(f'/assets/{patched_files[0].name}', html)

            if shutil.which("node"):
                esm_runner = (
                    f"import {{ pathToFileURL }} from 'node:url';\n"
                    f"const mod = await import(pathToFileURL({json.dumps(str(patched_files[0]))}).href);\n"
                    "await mod.__tla;\n"
                    "const res = await mod.bootCrypto();\n"
                    "if (res.sas !== 'm.sas.v1' || res.prism !== 'm.sas.v1') process.exit(7);\n"
                    "if (res.pdf[0] !== 'm.sas.v1' || res.pdf[1] !== 'm.sas.v1' || res.pdf[2] !== 'leaf-ok') process.exit(8);\n"
                    f"if (res.pdf[3] !== 'assets/{patched_files[0].name}') process.exit(9);\n"
                    f"if (res.deps[0] !== 'assets/{prism_files[0].name}') process.exit(10);\n"
                    "const mkEv=(rel)=>({getSender:()=>'@s:p',getType:()=>'m.room.message',"
                    "getContent:()=>({msgtype:'m.text',...(rel?{'m.relates_to':{rel_type:rel}}:{} )}),"
                    "getRelation:()=>rel?{rel_type:rel}:null});\n"
                    "const cli={getUserId:()=>'@s:p'};\n"
                    "if(mod.Qq(mkEv(null))!==false) process.exit(2);\n"
                    "if(mod.Qq(mkEv('m.thread'))!==true) process.exit(3);\n"
                    "if(mod.Qq(mkEv('m.annotation'))!==true) process.exit(4);\n"
                    "if(mod.N5(cli, mkEv(null))!==true) process.exit(5);\n"
                    "if(mod.N5(cli, mkEv('m.thread'))!==false) process.exit(6);\n"
                )
                r = subprocess.run(["node", "--input-type=module", "-e", esm_runner], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(shutil.which("node"), "node required for JS runtime check")
    def test_thread_media_captions_file_cards_and_composer_parity(self):
        init_path = WEB_DIR / "pewter-init.js"
        script = r"""
        const fs = require('fs');
        const code = fs.readFileSync(__INIT_PATH__, 'utf8');
        global.window = global;
        window.location = { origin: 'https://pewter.intentiondense.net', host: 'pewter.intentiondense.net', pathname: '/home/%23research%3Apewter.intentiondense.net/' };
        const store = new Map([
          ['cinny_access_token', 'tok_thread'],
          ['cinny_user_id', '@sylvia:pewter.intentiondense.net'],
          ['cinny_hs_base_url', 'https://pewter.intentiondense.net'],
        ]);
        window.localStorage = {
          get length() { return store.size; },
          key: (i) => Array.from(store.keys())[i],
          getItem: (k) => store.has(k) ? store.get(k) : null,
          setItem: (k, v) => store.set(k, String(v)),
          removeItem: (k) => store.delete(k),
        };
        window.navigator = { userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0; rv:133.0) Gecko/20100101 Firefox/133.0', maxTouchPoints: 0 };
        global.URL.createObjectURL = () => 'blob:https://pewter.intentiondense.net/fake-blob';
        global.URL.revokeObjectURL = () => {};
        window.Image = class {
          set src(_v) {
            this.naturalWidth = 1200;
            this.naturalHeight = 800;
            if (this.onload) setTimeout(() => this.onload(), 1);
          }
        };
        window.addEventListener = () => {};
        window.getComputedStyle = () => ({ display: 'block', flexDirection: 'row' });
        window.MutationObserver = class { observe() {} };

        function parseSimpleHtml(htmlStr, mkEl, mkText) {
          const root = mkEl('div');
          const stack = [root];
          const tagRe = /<!--[\s\S]*?-->|<\/([A-Za-z0-9-]+)\s*>|<([A-Za-z0-9-]+)([^>]*?)(\/?)>|([^<]+)/g;
          let m;
          const voidTags = new Set(['INPUT', 'IMG', 'BR', 'HR', 'LINK', 'META', 'PATH', 'RECT', 'CIRCLE']);
          while ((m = tagRe.exec(String(htmlStr || ''))) !== null) {
            if (m[1]) {
              const closeTag = m[1].toUpperCase();
              while (stack.length > 1 && stack[stack.length - 1].tagName !== closeTag) stack.pop();
              if (stack.length > 1) stack.pop();
            } else if (m[2]) {
              const el = mkEl(m[2]);
              const attrStr = m[3] || '';
              const attrRe = /([A-Za-z0-9_:-]+)(?:="([^"]*)")?/g;
              let am;
              while ((am = attrRe.exec(attrStr)) !== null) {
                const k = am[1];
                const v = am[2] !== undefined ? am[2] : '';
                if (k === 'class') el.className = v;
                else if (k === 'id') el.id = v;
                else el.setAttribute(k, v);
              }
              stack[stack.length - 1].appendChild(el);
              if (!m[4] && !voidTags.has(el.tagName)) stack.push(el);
            } else if (m[5]) {
              stack[stack.length - 1].appendChild(mkText(m[5]));
            }
          }
          return root;
        }

        function matchesSel(el, sel, scopeRoot) {
          if (!el || el.nodeType !== 1) return false;
          sel = sel.trim();
          if (sel.startsWith(':scope >')) {
            if (el.parentElement !== scopeRoot) return false;
            sel = sel.slice(8).trim();
          }
          if (sel.startsWith('#')) return el.id === sel.slice(1);
          if (sel.startsWith('.')) return (el.className || '').split(/\s+/).includes(sel.slice(1));
          const tagAttrM = sel.match(/^([A-Za-z0-9-]+)?\[([A-Za-z0-9_:-]+)(?:="([^"]*)")?\]$/);
          if (tagAttrM) {
            if (tagAttrM[1] && el.tagName !== tagAttrM[1].toUpperCase()) return false;
            if (!el.hasAttribute(tagAttrM[2])) return false;
            return tagAttrM[3] === undefined ? true : el.getAttribute(tagAttrM[2]) === tagAttrM[3];
          }
          return el.tagName === sel.toUpperCase();
        }

        const mkText = (t) => ({ nodeType: 3, nodeValue: String(t), get textContent() { return this.nodeValue; } });
        const mkEl = (tag) => {
          const el = {
            tagName: tag.toUpperCase(),
            nodeType: 1,
            id: '',
            className: '',
            value: '',
            disabled: false,
            scrollTop: 0,
            scrollHeight: 48,
            clientHeight: 400,
            children: [],
            childNodes: [],
            listeners: {},
            style: { setProperty() {} },
            dataset: {},
            classList: {
              add(c) { const s = new Set((el.className || '').split(/\s+/).filter(Boolean)); s.add(c); el.className = Array.from(s).join(' '); },
              remove(c) { el.className = (el.className || '').split(/\s+/).filter(x => x && x !== c).join(' '); },
            },
            attributes: new Map(),
            setAttribute(k, v) {
              if (k === 'id') this.id = String(v);
              if (k === 'class') this.className = String(v);
              this.attributes.set(k, String(v));
            },
            getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; },
            hasAttribute(k) { return this.attributes.has(k); },
            removeAttribute(k) { this.attributes.delete(k); },
            appendChild(c) {
              if (!c) return c;
              if (c.tagName === 'FRAG') {
                for (const ch of c.childNodes.slice()) this.appendChild(ch);
                return c;
              }
              c.parentElement = this;
              c.parentNode = this;
              this.childNodes.push(c);
              if (c.nodeType === 1) this.children.push(c);
              return c;
            },
            insertBefore(n) { return this.appendChild(n); },
            replaceChild(n, o) {
              const ci = this.children.indexOf(o);
              if (ci >= 0) this.children[ci] = n;
              const ni = this.childNodes.indexOf(o);
              if (ni >= 0) this.childNodes[ni] = n;
              n.parentElement = this;
              n.parentNode = this;
            },
            removeChild(c) {
              this.children = this.children.filter(x => x !== c);
              this.childNodes = this.childNodes.filter(x => x !== c);
            },
            remove() { if (this.parentNode && this.parentNode.removeChild) this.parentNode.removeChild(this); },
            contains(target) {
              let cur = target;
              while (cur) { if (cur === this) return true; cur = cur.parentNode; }
              return false;
            },
            closest(sel) {
              let cur = this;
              while (cur && cur.nodeType === 1) {
                if (matchesSel(cur, sel, cur.parentElement)) return cur;
                cur = cur.parentElement;
              }
              return null;
            },
            addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
            dispatchEvent(ev) { (this.listeners[ev.type] || []).forEach(fn => fn(ev)); return !ev.defaultPrevented; },
            click() { this.dispatchEvent({ type: 'click', target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} }); },
            focus() {},
            setSelectionRange(s, e) { this.selectionStart = s; this.selectionEnd = e; },
            querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
            querySelectorAll(sel) {
              const parts = sel.split(',').map(s => s.trim()).filter(Boolean);
              const out = [];
              const walk = (n) => {
                for (const c of n.children || []) {
                  if (parts.some(p => matchesSel(c, p, this))) out.push(c);
                  walk(c);
                }
              };
              walk(this);
              return out;
            },
            get textContent() {
              return this.childNodes.map(c => c.textContent || '').join('');
            },
            set textContent(v) {
              this.children = [];
              this.childNodes = [mkText(v)];
            },
            set innerHTML(h) {
              this.children = [];
              this.childNodes = [];
              if (!h) return;
              const parsed = parseSimpleHtml(h, mkEl, mkText);
              for (const ch of parsed.childNodes.slice()) this.appendChild(ch);
            },
            get innerHTML() { return ''; },
            get firstElementChild() { return this.children[0] || null; },
            get lastElementChild() { return this.children[this.children.length - 1] || null; },
            get firstChild() { return this.childNodes[0] || null; },
          };
          return el;
        };

        window.DOMParser = class {
          parseFromString(s) {
            return { body: parseSimpleHtml(s, mkEl, mkText) };
          }
        };

        const sentRequests = [];
        window.fetch = async (url, init) => {
          sentRequests.push({ url, init });
          if (url.includes('/_pewter/dictate/events')) return new Promise(() => {});
          if (url.includes('/directory/room/')) return { ok: true, status: 200, json: async () => ({ room_id: '!res:pewter.intentiondense.net' }) };
          if (url.includes('/joined_members')) return {
            ok: true, status: 200,
            json: async () => ({
              joined: {
                '@sylvia:pewter.intentiondense.net': { display_name: 'sylvia' },
                '@weft:pewter.intentiondense.net': { display_name: 'Weft' },
                '@mica:pewter.intentiondense.net': { display_name: 'Mica' },
              }
            })
          };
          if (url.includes('/m.room.pinned_events')) return { ok: true, status: 200, json: async () => ({ pinned: ['$root1'] }) };
          if (url.includes('/threads')) return {
            ok: true, status: 200,
            json: async () => ({
              chunk: [{
                event_id: '$root1', sender: '@mica:pewter.intentiondense.net', origin_server_ts: 1000, type: 'm.room.message',
                content: { msgtype: 'm.text', body: '🕰️ **Clock ring**' },
                unsigned: { 'm.relations': { 'm.thread': { count: 3, latest_event: { event_id: '$rep3', origin_server_ts: 4000, sender: '@sylvia:pewter.intentiondense.net' } } } }
              }]
            })
          };
          if (url.includes('/event/%24root1')) return {
            ok: true, status: 200,
            json: async () => ({
              event_id: '$root1', sender: '@mica:pewter.intentiondense.net', origin_server_ts: 1000, type: 'm.room.message',
              content: { msgtype: 'm.text', body: '🕰️ **Clock ring**' }
            })
          };
          if (url.includes('/relations/%24root1/m.thread')) return {
            ok: true, status: 200,
            json: async () => ({
              chunk: [
                {
                  event_id: '$rep1', sender: '@mica:pewter.intentiondense.net', origin_server_ts: 2000, type: 'm.room.message',
                  content: {
                    msgtype: 'm.image',
                    filename: 'c29_03_summary.png',
                    body: 'Simplified **plain-English** chart summary',
                    format: 'org.matrix.custom.html',
                    formatted_body: '<p>Simplified <strong>plain-English</strong> chart summary</p>',
                    url: 'mxc://pewter.intentiondense.net/img999',
                    info: { mimetype: 'image/png', size: 2300000, w: 3024, h: 1964 },
                    'm.relates_to': { rel_type: 'm.thread', event_id: '$root1' }
                  }
                },
                {
                  event_id: '$rep2', sender: '@mica:pewter.intentiondense.net', origin_server_ts: 3000, type: 'm.room.message',
                  content: {
                    msgtype: 'm.file',
                    filename: 'c29_03_report.md',
                    body: 'c29_03_report.md',
                    url: 'mxc://pewter.intentiondense.net/doc888',
                    info: { mimetype: 'text/markdown', size: 14336 },
                    'm.relates_to': { rel_type: 'm.thread', event_id: '$root1' }
                  }
                },
                {
                  event_id: '$rep3', sender: '@sylvia:pewter.intentiondense.net', origin_server_ts: 4000, type: 'm.room.message',
                  content: {
                    msgtype: 'm.text',
                    body: 'my earlier reply',
                    'm.relates_to': { rel_type: 'm.thread', event_id: '$root1' }
                  }
                }
              ]
            })
          };
          if (url.includes('/_matrix/client/v1/media/thumbnail/')) {
            return { ok: true, status: 200, blob: async () => ({ size: 100 }) };
          }
          if (url.includes('/_matrix/client/v1/media/download/pewter.intentiondense.net/doc888')) {
            return { ok: true, status: 200, text: async () => '# Report Heading\n\nAll clean!', blob: async () => ({ size: 32 }) };
          }
          if (url.includes('/_matrix/media/v3/upload')) {
            return { ok: true, status: 200, json: async () => ({ content_uri: 'mxc://pewter.intentiondense.net/uploaded123' }) };
          }
          if (url.includes('/send/m.room.message/')) {
            return { ok: true, status: 200, json: async () => ({ event_id: '$newSent1' }) };
          }
          return { ok: true, status: 200, json: async () => ({}), blob: async () => ({ size: 10 }) };
        };

        const qa = mkEl('div');
        qa.setAttribute('data-index', '0');
        const anchor = mkEl('a');
        anchor.setAttribute('href', '/home/%23research%3Apewter.intentiondense.net');
        anchor.textContent = 'research';
        qa.appendChild(anchor);
        const body = mkEl('body');
        body.appendChild(qa);

        global.document = {
          readyState: 'complete',
          visibilityState: 'hidden',
          title: 'Pewter',
          head: mkEl('head'),
          body,
          documentElement: mkEl('html'),
          createElement: mkEl,
          createTextNode: mkText,
          createDocumentFragment: () => mkEl('frag'),
          getElementById: (id) => body.querySelector('#' + id) || document.head.querySelector('#' + id),
          querySelector: (sel) => body.querySelector(sel),
          querySelectorAll: (sel) => sel === '[data-index] a[href]' ? [anchor] : body.querySelectorAll(sel),
          addEventListener: () => {},
        };

        eval(code);

        setTimeout(async () => {
          const cardBtn = qa.querySelector('.pewter-thread-card');
          if (!cardBtn) { console.error('NO_THREAD_CARD'); process.exit(2); }
          cardBtn.click();
          await new Promise(r => setTimeout(r, 40));

          const drawer = document.getElementById('pewter-thread-drawer');
          // 1. Verify caption on m.image is preserved & thumbnail endpoint used + bounded width
          const cap = drawer.querySelector('.pt-media-caption');
          if (!cap || !cap.textContent.includes('Simplified plain-English chart summary')) {
            console.error('MISSING_IMAGE_CAPTION', cap && cap.textContent);
            process.exit(3);
          }
          const imgBtn = drawer.querySelector('.pt-img-btn');
          const imgEl = imgBtn && imgBtn.querySelector('img');
          if (!imgEl || imgEl.style.width !== '542px' || imgEl.style.aspectRatio !== '3024 / 1964') {
            console.error('UNBOUNDED_IMAGE_WIDTH', imgEl && imgEl.style);
            process.exit(4);
          }
          const thumbCall = sentRequests.find(x => x.url.includes('/_matrix/client/v1/media/thumbnail/pewter.intentiondense.net/img999?width=1100&height=800&method=scale'));
          if (!thumbCall) {
            console.error('MISSING_SCALED_THUMBNAIL_FETCH');
            process.exit(5);
          }

          // 2. Verify m.file renders as a card with View & Save buttons + Markdown preview works
          const fileCard = drawer.querySelector('.pt-file-card');
          const viewBtn = fileCard && fileCard.querySelector('[data-pt-file-view]');
          const dlBtn = fileCard && fileCard.querySelector('[data-pt-file-dl]');
          if (!fileCard || !fileCard.textContent.includes('c29_03_report.md') || !fileCard.textContent.includes('14 KB') || !viewBtn || !dlBtn) {
            console.error('BAD_FILE_CARD', fileCard && fileCard.textContent);
            process.exit(6);
          }
          viewBtn.click();
          await new Promise(r => setTimeout(r, 25));
          const lb = document.getElementById('pewter-lightbox');
          if (!lb || lb.getAttribute('data-open') !== '1' || !lb.textContent.includes('Report Heading')) {
            console.error('BAD_MD_LIGHTBOX_PREVIEW', lb && lb.textContent);
            process.exit(7);
          }

          // 3. Verify composer parity: [+] attach, [mic] voice, @mention autocomplete, Cmd+B bold, ArrowUp edit, and captioned paste upload!
          const attachBtn = drawer.querySelector('[data-pt-attach]');
          const micBtn = drawer.querySelector('[data-pt-mic]');
          const inputEl = drawer.querySelector('[data-pt-input]');
          if (!attachBtn || !micBtn || !inputEl) {
            console.error('MISSING_COMPOSER_CONTROLS');
            process.exit(8);
          }

          // ArrowUp on empty composer loads own last reply ('$rep3') into edit mode
          inputEl.value = '';
          inputEl.dispatchEvent({ type: 'keydown', key: 'ArrowUp', preventDefault() { this.defaultPrevented = true; } });
          if (inputEl.value !== 'my earlier reply') {
            console.error('ARROW_UP_EDIT_FAILED', inputEl.value);
            process.exit(9);
          }
          // Escape cancels edit mode without closing thread drawer
          inputEl.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {}, stopPropagation() {} });
          if (inputEl.value !== '' || !document.body.className.includes('pewter-thread-drawer-open')) {
            console.error('ESC_CANCEL_EDIT_FAILED', inputEl.value, document.body.className);
            process.exit(10);
          }

          // @mention autocomplete (@we + Tab -> @weft ) & Cmd+B bold
          inputEl.value = 'Hey @we';
          inputEl.selectionStart = inputEl.selectionEnd = 7;
          inputEl.dispatchEvent({ type: 'input' });
          inputEl.dispatchEvent({ type: 'keydown', key: 'Tab', preventDefault() { this.defaultPrevented = true; } });
          if (inputEl.value !== 'Hey @weft ') {
            console.error('MENTION_AUTOCOMPLETE_FAILED', inputEl.value);
            process.exit(11);
          }
          inputEl.value = 'Hey @weft nice';
          inputEl.selectionStart = 10;
          inputEl.selectionEnd = 14;
          let cmdBPrevented = false;
          inputEl.dispatchEvent({ type: 'keydown', key: 'b', metaKey: true, preventDefault() { cmdBPrevented = true; } });
          if (!cmdBPrevented || inputEl.value !== 'Hey @weft **nice**') {
            console.error('CMD_B_BOLD_FAILED', cmdBPrevented, inputEl.value);
            process.exit(12);
          }

          // Paste an image into composer -> queues attachment chip -> Enter sends MSC2530 captioned m.image in thread!
          const fakeFile = { name: 'image.png', size: 4096, type: 'image/png' };
          inputEl.dispatchEvent({
            type: 'paste',
            clipboardData: { items: [{ kind: 'file', getAsFile: () => fakeFile }] },
            preventDefault() {}
          });
          const chip = drawer.querySelector('.pt-attach-chip');
          if (!chip || !chip.textContent.includes('4 KB')) {
            console.error('MISSING_ATTACH_CHIP', chip && chip.textContent);
            process.exit(13);
          }
          inputEl.dispatchEvent({ type: 'keydown', key: 'Enter', preventDefault() {} });
          await new Promise(r => setTimeout(r, 40));

          const uploadCall = sentRequests.find(x => x.url.includes('/_matrix/media/v3/upload?filename=paste-'));
          const msgCall = sentRequests.find(x => x.url.includes('/send/m.room.message/'));
          if (!uploadCall || !msgCall) {
            console.error('MISSING_UPLOAD_OR_SEND', !!uploadCall, !!msgCall);
            process.exit(14);
          }
          const sentBody = JSON.parse(msgCall.init.body);
          if (
            sentBody.msgtype !== 'm.image' ||
            sentBody.body !== 'Hey @weft **nice**' ||
            !sentBody.filename.startsWith('paste-') ||
            !sentBody.formatted_body.includes('<strong>nice</strong>') ||
            !sentBody['m.mentions'].user_ids.includes('@weft:pewter.intentiondense.net') ||
            sentBody['m.relates_to'].rel_type !== 'm.thread' ||
            sentBody['m.relates_to'].event_id !== '$root1' ||
            sentBody.info.w !== 1200 ||
            sentBody.info.h !== 800
          ) {
            console.error('BAD_MSC2530_PAYLOAD', sentBody);
            process.exit(15);
          }

          console.log('THREAD_MEDIA_AND_COMPOSER_OK');
          process.exit(0);
        }, 60);
        """.replace("__INIT_PATH__", json.dumps(str(init_path)))
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("THREAD_MEDIA_AND_COMPOSER_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
