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
        self.assertIn("__pewterActiveTS", init_js)
        self.assertIn("__pewterSendThreadId", init_js)
        self.assertIn("__pewterAfterSend", init_js)
        self.assertIn("openThreadListDrawer", init_js)
        self.assertIn("buildJobHeaderBarDom", init_js)
        self.assertIn("net.intentiondense.pewter.job", init_js)
        self.assertIn("net.intentiondense.pewter.vm", init_js)
        self.assertIn("/_pewter/jobs/", init_js)
        self.assertNotIn("pewter-thread-drawer", init_js)

        nginx_nix = (WEB_DIR / "nginx.nix").read_text(encoding="utf-8")
        self.assertIn('^~ /_pewter/transcribe', nginx_nix)
        self.assertIn('^~ /_pewter/dictate', nginx_nix)
        self.assertIn('^~ /_pewter/jobs/', nginx_nix)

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
                    "globalThis.window = globalThis;\n"
                    "const mkEv=(rel)=>({getSender:()=>'@s:p',getType:()=>'m.room.message',"
                    "getContent:()=>({msgtype:'m.text',...(rel?{'m.relates_to':{rel_type:rel}}:{} )}),"
                    "getRelation:()=>rel?{rel_type:rel}:null});\n"
                    "const cli={getUserId:()=>'@s:p'};\n"
                    "if(mod.Qq(mkEv(null))!==false) process.exit(2);\n"
                    "if(mod.Qq(mkEv('m.thread'))!==true) process.exit(3);\n"
                    "window.__pewterInThread=(ev)=>!!(ev.getRelation()&&ev.getRelation().rel_type==='m.thread');\n"
                    "if(mod.Qq(mkEv('m.thread'))!==false) process.exit(11);\n"
                    "window.__pewterInThread=null;\n"
                    "if(mod.Qq(mkEv('m.annotation'))!==true) process.exit(4);\n"
                    "if(mod.N5(cli, mkEv(null))!==true) process.exit(5);\n"
                    "if(mod.N5(cli, mkEv('m.thread'))!==true) process.exit(6);\n"
                )
                r = subprocess.run(["node", "--input-type=module", "-e", esm_runner], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(shutil.which("node"), "node required for JS runtime check")
    def test_native_channel_thread_hooks_and_jobs_header_controls(self):
        init_path = WEB_DIR / "pewter-init.js"
        script = r"""
        const fs = require('fs');
        const code = fs.readFileSync(__INIT_PATH__, 'utf8');
        global.window = global;
        window.location = { origin: 'https://pewter.intentiondense.net', host: 'pewter.intentiondense.net', pathname: '/home/%23jobs%3Apewter.intentiondense.net/' };
        const store = new Map([
          ['cinny_access_token', 'tok_jobs'],
          ['cinny_user_id', '@sylvia:pewter.intentiondense.net'],
          ['cinny_hs_base_url', 'https://pewter.intentiondense.net'],
          // A non-empty seen map (returning user) so $root1's newer @ligand reply counts as unread.
          ['pewter_thread_seen_v1:@sylvia:pewter.intentiondense.net', JSON.stringify({ '$olderThread': 1 })],
        ]);
        window.localStorage = {
          get length() { return store.size; },
          key: (i) => Array.from(store.keys())[i],
          getItem: (k) => store.has(k) ? store.get(k) : null,
          setItem: (k, v) => store.set(k, String(v)),
          removeItem: (k) => store.delete(k),
        };
        window.navigator = { userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)', maxTouchPoints: 0 };
        const winListeners = {};
        window.addEventListener = (ev, fn) => { (winListeners[ev] = winListeners[ev] || []).push(fn); };
        window.dispatchEvent = (ev) => { (winListeners[ev.type] || []).forEach(fn => fn(ev)); return true; };
        window.getComputedStyle = () => ({ display: 'flex', flexDirection: 'column' });
        window.MutationObserver = class { observe() {} };

        const mkText = (t) => ({ nodeType: 3, nodeValue: String(t), get textContent() { return this.nodeValue; } });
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
        const mkEl = (tag) => {
          const el = {
            tagName: tag.toUpperCase(),
            nodeType: 1,
            id: '',
            className: '',
            disabled: false,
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
            setAttribute(k, v) { if (k === 'id') this.id = String(v); if (k === 'class') this.className = String(v); this.attributes.set(k, String(v)); },
            getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; },
            hasAttribute(k) { return this.attributes.has(k); },
            removeAttribute(k) { this.attributes.delete(k); },
            appendChild(c) {
              if (!c) return c;
              c.parentElement = this; c.parentNode = this;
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
              n.parentElement = this; n.parentNode = this;
            },
            removeChild(c) { this.children = this.children.filter(x => x !== c); this.childNodes = this.childNodes.filter(x => x !== c); },
            remove() { if (this.parentNode && this.parentNode.removeChild) this.parentNode.removeChild(this); },
            contains(target) { let cur = target; while (cur) { if (cur === this) return true; cur = cur.parentNode; } return false; },
            closest(sel) { let cur = this; while (cur && cur.nodeType === 1) { if (matchesSel(cur, sel, cur.parentElement)) return cur; cur = cur.parentElement; } return null; },
            addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
            dispatchEvent(ev) { (this.listeners[ev.type] || []).forEach(fn => fn(ev)); return !ev.defaultPrevented; },
            click() { this.dispatchEvent({ type: 'click', target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} }); },
            focus() {},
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
            get textContent() { return this.childNodes.map(c => c.textContent || '').join(''); },
            set textContent(v) { this.children = []; this.childNodes = [mkText(v)]; },
            set innerHTML(h) { this.children = []; this.childNodes = []; if (h) this.childNodes.push(mkText(String(h).replace(/<[^>]+>/g, ''))); },
            get innerHTML() { return ''; },
            get firstElementChild() { return this.children[0] || null; },
            get lastElementChild() { return this.children[this.children.length - 1] || null; },
            get firstChild() { return this.childNodes[0] || null; },
          };
          return el;
        };

        const ROOM_ID = '!jobs:pewter.intentiondense.net';
        const fakeThreads = new Map();
        const fakeJobState = {
          swarm_id: 'swm_alpha1',
          session_id: 'ses_vm1',
          project: 'ligand',
          backend: 'claude-code',
          state: 'running',
          waiting_for_human: true,
          active_agents: 2,
          total_agents: 4,
          tokens_used: 1200000,
          token_budget: 5000000,
          elapsed_s: 2460,
          wall_budget_s: 14400,
          vm: { state: 'running', server_type: 'cx22', cost_eur: '0.002', branch: 'refs/heads/ligand/job-alpha1' },
          members: [{ name: 'lead', model: 'deepseek-v4-pro', state: 'working', tokens: 640000 }],
        };
        const fakeRoom = {
          roomId: ROOM_ID,
          name: 'jobs',
          getCanonicalAlias: () => '#jobs:pewter.intentiondense.net',
          currentState: {
            getStateEvents: (type, sk) => (type === 'net.intentiondense.pewter.job' && sk === '$root1') ? { getContent: () => fakeJobState } : null,
          },
          findEventById: () => undefined,
          getThread: (id) => fakeThreads.get(id) || null,
          createThread: (id, rootEv) => {
            const th = {
              id,
              rootEvent: rootEv,
              length: 3,
              initialEventsFetched: true,
              timelineSet: { __threadId: id },
              on() {},
              updateThreadMetadata() {},
            };
            fakeThreads.set(id, th);
            return th;
          },
        };
        window.__pewterMatrixClient = {
          getRoom: (rid) => rid === ROOM_ID ? fakeRoom : null,
          getEventMapper: () => (raw) => ({ getContent: () => raw.content }),
        };

        let pinnedEvents = ['$root1', '$legacyThreadReplyPin'];
        let perThreadPins = ['$statusPin1'];
        const sentRequests = [];
        window.fetch = async (url, init) => {
          sentRequests.push({ url, init });
          if (url.includes('/_pewter/dictate/events')) return new Promise(() => {});
          if (url.includes('/directory/room/')) return { ok: true, status: 200, json: async () => ({ room_id: ROOM_ID }) };
          if (url.includes('/net.intentiondense.pewter.thread_pins/%24root1')) {
            if (init && init.method === 'PUT') {
              perThreadPins = JSON.parse(init.body).pinned;
              return { ok: true, status: 200, json: async () => ({ event_id: '$tpinUpd' }) };
            }
            return { ok: true, status: 200, json: async () => ({ pinned: perThreadPins }) };
          }
          if (url.includes('/m.room.pinned_events')) {
            if (init && init.method === 'PUT') {
              pinnedEvents = JSON.parse(init.body).pinned;
              return { ok: true, status: 200, json: async () => ({ event_id: '$pinUpd' }) };
            }
            return { ok: true, status: 200, json: async () => ({ pinned: pinnedEvents }) };
          }
          if (url.includes('/event/%24legacyThreadReplyPin')) {
            return {
              ok: true, status: 200,
              json: async () => ({
                event_id: '$legacyThreadReplyPin',
                sender: '@weft:pewter.intentiondense.net',
                origin_server_ts: 2500,
                type: 'm.room.message',
                content: {
                  msgtype: 'm.text',
                  body: 'Accidental channel-pinned thread reply',
                  'm.relates_to': { rel_type: 'm.thread', event_id: '$otherRoot' },
                },
              })
            };
          }
          if (url.includes('/event/%24statusPin1')) {
            return {
              ok: true, status: 200,
              json: async () => ({
                event_id: '$statusPin1',
                sender: '@mica:pewter.intentiondense.net',
                origin_server_ts: 3500,
                type: 'm.room.message',
                content: {
                  msgtype: 'm.text',
                  body: '📌 **Status — Preview refresh** (owner: Mica)\n- Step 1 done\n- `c30-04` running',
                  'm.relates_to': { rel_type: 'm.thread', event_id: '$root1' },
                },
              })
            };
          }
          if (url.includes('/threads')) {
            return {
              ok: true, status: 200,
              json: async () => ({
                chunk: [{
                  event_id: '$root1', sender: '@sylvia:pewter.intentiondense.net', origin_server_ts: 1000, type: 'm.room.message',
                  content: { msgtype: 'm.text', body: '@ligand:ligand **Fix preview refresh**' },
                  unsigned: { 'm.relations': { 'm.thread': { count: 3, latest_event: { event_id: '$rep3', origin_server_ts: 4000, sender: '@ligand:pewter.intentiondense.net' } } } }
                }]
              })
            };
          }
          if (url.includes('/_pewter/jobs/swm_alpha1/pause') || url.includes('/_pewter/jobs/ses_vm1/finish')) {
            return { ok: true, status: 200, json: async () => ({ ok: true }) };
          }
          if (url.includes('/_pewter/jobs/ses_vm1/resize')) {
            const reqObj = init && init.body ? JSON.parse(init.body) : {};
            return { ok: true, status: 200, json: async () => ({ ok: true, ligand: { resized: true, server_type: reqObj.server_type || 'cx43' } }) };
          }
          if (url.includes('/_pewter/jobs/ses_vm1/model')) {
            const reqObj = init && init.body ? JSON.parse(init.body) : {};
            const nextBk = reqObj.backend || 'claude-code';
            const nextMd = reqObj.model || (nextBk === 'agy' ? 'gemini-4-neon' : 'claude-opus-5-5');
            return { ok: true, status: 200, json: async () => ({ ok: true, ligand: { id: 'ses_vm1', backend: nextBk, model: nextMd } }) };
          }
          return { ok: true, status: 200, json: async () => ({}) };
        };

        const qa = mkEl('div');
        qa.setAttribute('data-index', '0');
        const anchor = mkEl('a');
        anchor.setAttribute('href', '/home/%23jobs%3Apewter.intentiondense.net');
        anchor.textContent = 'jobs';
        qa.appendChild(anchor);

        const roomCol = mkEl('div');
        const topSlot = mkEl('div');
        topSlot.setAttribute('data-pewter-topbar-slot', ROOM_ID);
        const cteWrap = mkEl('div');
        const createSlot = mkEl('div');
        createSlot.setAttribute('data-pewter-create-slot', ROOM_ID);
        roomCol.appendChild(topSlot);
        roomCol.appendChild(cteWrap);
        roomCol.appendChild(createSlot);

        const body = mkEl('body');
        body.appendChild(qa);
        body.appendChild(roomCol);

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
          const allCards = qa.querySelectorAll('.pewter-thread-card');
          // In-thread pinned status reply ($statusPin1) MUST NOT appear as a separate 0-reply sidebar thread card!
          if (allCards.length !== 1) {
            console.error('IN_THREAD_PIN_POLLUTED_SIDEBAR_CARDS', allCards.length);
            process.exit(2);
          }
          const cardBtn = allCards[0];
          if (!cardBtn) { console.error('NO_THREAD_CARD'); process.exit(2); }
          // Sidebar card includes #jobs waiting dot + VM micro-chip while keeping children[0] as title span.
          // The boilerplate `@ligand:<project>` mention is stripped from the title, a live VM marks its chip
          // `data-live`, and unread replies show as a filled count badge (no second, ambiguous dot).
          const vmChip = cardBtn.querySelector('.pewter-job-vm-chip');
          const countBadge = cardBtn.querySelector('.pewter-thread-count');
          if (
            cardBtn.children[0].textContent !== 'Fix preview refresh' ||
            !cardBtn.querySelector('.pewter-job-dot') ||
            !vmChip ||
            vmChip.getAttribute('data-pt-sidebar-vm') !== 'running' ||
            vmChip.getAttribute('data-live') !== '1' ||
            !countBadge ||
            countBadge.textContent !== '3' ||
            countBadge.getAttribute('data-unread') !== '1' ||
            cardBtn.querySelector('.pewter-thread-dot')
          ) {
            console.error('BAD_SIDEBAR_JOB_CARD', cardBtn.children.map(c => c.className + JSON.stringify(Array.from(c.attributes)) + ':' + c.textContent));
            process.exit(3);
          }

          // Click thread card -> switches Cinny into native channel-layout thread mode!
          let changeCount = 0;
          window.addEventListener('pewter-thread-change', () => { changeCount += 1; });
          cardBtn.click();
          await new Promise(r => setTimeout(r, 25));

          if (
            changeCount < 1 ||
            window.__pewterViewMode(ROOM_ID) !== 'thread' ||
            window.__pewterSendThreadId(ROOM_ID) !== '$root1' ||
            !window.__pewterActiveTS(fakeRoom) ||
            window.__pewterActiveTS(fakeRoom).__threadId !== '$root1'
          ) {
            console.error('BAD_NATIVE_THREAD_HOOKS', window.__pewterViewMode(ROOM_ID), window.__pewterSendThreadId(ROOM_ID));
            process.exit(4);
          }

          const inThisThread = { getRoomId: () => ROOM_ID, threadRootId: '$root1' };
          const inOtherThread = { getRoomId: () => ROOM_ID, threadRootId: '$other' };
          if (!window.__pewterInThread(inThisThread) || window.__pewterInThread(inOtherThread)) {
            console.error('BAD_IN_THREAD_FILTER');
            process.exit(5);
          }

          // Topbar slot renders slim #jobs header bar: turn state + VM up/uptime/cost + swarm summary + controls!
          const jobBar = topSlot.querySelector('.pt-job-bar');
          const statusPill = jobBar && jobBar.querySelector('.pt-job-pill');
          const vmBadge = jobBar && jobBar.querySelector('.pt-job-vm');
          if (
            !jobBar ||
            !jobBar.textContent.includes('Waiting for you') ||
            !statusPill.title.includes('Turn done, waiting for your reply') ||
            !jobBar.textContent.includes('VM up 41m · €0.002') ||
            !jobBar.textContent.includes('2 of 4 agents · 1.2M / 5M tokens') ||
            jobBar.textContent.includes('@ligand:ligand') ||
            jobBar.textContent.includes('⎇ ligand/job-alpha1') ||
            !statusPill ||
            !statusPill.title.includes('@ligand:ligand') ||
            !statusPill.title.includes('Backend: Claude Code') ||
            !vmBadge ||
            !vmBadge.title.includes('branch: ligand/job-alpha1')
          ) {
            console.error('BAD_JOBS_HEADER_BAR', jobBar && jobBar.textContent);
            process.exit(6);
          }

          // Topbar slot ALSO renders in-thread pinned status banner ([data-pt-thread-pins="1"]) with collapse toggle & Unpin!
          const pinBar = topSlot.querySelector('[data-pt-thread-pins="1"]');
          if (
            !pinBar ||
            !pinBar.textContent.includes('Status — Preview refresh') ||
            !pinBar.textContent.includes('Step 1 done') ||
            !pinBar.querySelector('[data-pt-pin-body="1"]')
          ) {
            console.error('MISSING_IN_THREAD_PIN_BANNER', pinBar && pinBar.textContent);
            process.exit(6);
          }
          // Expanded single pin: the head only labels the banner (body already carries the text) and holds Unpin.
          const pinLead = pinBar.querySelector('[data-pt-pin-lead="1"]');
          if (
            pinBar.getAttribute('data-expanded') !== '1' ||
            !pinLead ||
            pinLead.textContent !== 'Pinned' ||
            !pinBar.querySelector('.pt-pin-head').querySelector('[data-pt-unpin-event="$statusPin1"]')
          ) {
            console.error('BAD_EXPANDED_PIN_HEAD', pinLead && pinLead.textContent);
            process.exit(6);
          }
          topSlot.querySelector('[data-pt-pin-toggle="1"]').click();
          const collapsedLead = topSlot.querySelector('[data-pt-pin-lead="1"]');
          if (
            !collapsedLead ||
            !collapsedLead.textContent.includes('Status — Preview refresh') ||
            topSlot.querySelector('[data-pt-unpin-event="$statusPin1"]')
          ) {
            console.error('BAD_COLLAPSED_PIN_HEAD', collapsedLead && collapsedLead.textContent);
            process.exit(6);
          }
          if (topSlot.querySelector('[data-pt-pin-body="1"]')) {
            console.error('PIN_BANNER_COLLAPSE_FAILED');
            process.exit(6);
          }
          topSlot.querySelector('[data-pt-pin-toggle="1"]').click();
          if (!topSlot.querySelector('[data-pt-pin-body="1"]')) {
            console.error('PIN_BANNER_EXPAND_FAILED');
            process.exit(6);
          }
          // Unpin button updates net.intentiondense.pewter.thread_pins/$root1!
          topSlot.querySelector('[data-pt-unpin-event="$statusPin1"]').click();
          await new Promise(r => setTimeout(r, 25));
          if (perThreadPins.length !== 0 || topSlot.querySelector('[data-pt-thread-pins="1"]')) {
            console.error('PER_THREAD_UNPIN_FAILED', perThreadPins);
            process.exit(6);
          }

          // Click [Pause] -> POST /_pewter/jobs/swm_alpha1/pause with Matrix Bearer token & optimistic "Paused" UI!
          const pauseBtn = jobBar.querySelector('[data-pt-job-action="pause"]');
          if (!pauseBtn) { console.error('NO_PAUSE_BTN'); process.exit(7); }
          pauseBtn.click();
          await new Promise(r => setTimeout(r, 25));

          const pauseReq = sentRequests.find(x => x.url.includes('/_pewter/jobs/swm_alpha1/pause'));
          if (!pauseReq || pauseReq.init.headers.Authorization !== 'Bearer tok_jobs' || JSON.parse(pauseReq.init.body).room_id !== ROOM_ID) {
            console.error('BAD_PAUSE_REQUEST', pauseReq);
            process.exit(8);
          }
          const updatedJobBar = topSlot.querySelector('.pt-job-bar');
          if (!updatedJobBar || !updatedJobBar.textContent.includes('Paused') || !updatedJobBar.querySelector('[data-pt-job-action="resume"]')) {
            console.error('MISSING_OPTIMISTIC_PAUSED_STATE', updatedJobBar && updatedJobBar.textContent);
            process.exit(9);
          }

          // Change [Resize VM] select -> POST /_pewter/jobs/ses_vm1/resize & optimistic "VM cx43" while preserving "Waiting for you"!
          const resizeSel = updatedJobBar.querySelector('[data-pt-job-action="resize"]');
          if (!resizeSel || resizeSel.disabled) { console.error('NO_RESIZE_VM_SELECT', resizeSel); process.exit(9); }
          resizeSel.value = 'cx43';
          resizeSel.dispatchEvent({ type: 'change', target: resizeSel });
          await new Promise(r => setTimeout(r, 25));
          const resizeReq = sentRequests.find(x => x.url.includes('/_pewter/jobs/ses_vm1/resize'));
          const resizeBody = resizeReq ? JSON.parse(resizeReq.init.body) : null;
          if (!resizeReq || resizeReq.init.headers.Authorization !== 'Bearer tok_jobs' || !resizeBody || resizeBody.server_type !== 'cx43') {
            console.error('BAD_RESIZE_VM_REQUEST', resizeReq, resizeBody);
            process.exit(9);
          }
          const resizedJobBar = topSlot.querySelector('.pt-job-bar');
          const resizedVmBadge = resizedJobBar && resizedJobBar.querySelector('[data-pt-job-vm]');
          const resizedSelAfter = resizedJobBar && resizedJobBar.querySelector('[data-pt-job-action="resize"]');
          if (
            !resizedJobBar ||
            !resizedVmBadge ||
            !resizedVmBadge.title.includes('type: cx43') ||
            !resizedSelAfter ||
            resizedSelAfter.value !== 'cx43' ||
            !resizedJobBar.textContent.includes('Paused')
          ) {
            console.error('MISSING_OPTIMISTIC_RESIZED_VM_STATE', resizedJobBar && resizedJobBar.textContent, resizedVmBadge && resizedVmBadge.title);
            process.exit(9);
          }

          // Switch in-thread Backend / Model selects -> POST /_pewter/jobs/ses_vm1/model & optimistic state preserving Paused!
          const jobModelSel = resizedJobBar.querySelector('[data-pt-job-action="model"]');
          const jobBackendSel = resizedJobBar.querySelector('[data-pt-job-action="backend"]');
          if (!jobModelSel || !jobBackendSel || jobBackendSel.value !== 'claude-code') {
            console.error('NO_JOB_HEADER_BACKEND_OR_MODEL_SELECT', jobBackendSel && jobBackendSel.value, !!jobModelSel);
            process.exit(9);
          }
          jobModelSel.value = 'claude-opus-5-5';
          jobModelSel.dispatchEvent({ type: 'change', target: jobModelSel });
          await new Promise(r => setTimeout(r, 30));
          const modelReq = sentRequests.find(x => x.url.includes('/_pewter/jobs/ses_vm1/model'));
          const modelReqBody = modelReq ? JSON.parse(modelReq.init.body) : null;
          if (!modelReq || modelReq.init.headers.Authorization !== 'Bearer tok_jobs' || !modelReqBody || modelReqBody.model !== 'claude-opus-5-5') {
            console.error('BAD_JOB_MODEL_REQUEST', modelReq, modelReqBody);
            process.exit(9);
          }
          const modelUpdatedBar = topSlot.querySelector('.pt-job-bar');
          const modelSelAfter = modelUpdatedBar && modelUpdatedBar.querySelector('[data-pt-job-action="model"]');
          if (!modelUpdatedBar || !modelSelAfter || modelSelAfter.value !== 'claude-opus-5-5' || !modelUpdatedBar.textContent.includes('Paused')) {
            console.error('MISSING_OPTIMISTIC_JOB_MODEL_STATE', modelSelAfter && modelSelAfter.value, modelUpdatedBar && modelUpdatedBar.textContent);
            process.exit(9);
          }

          // Click [Finish VM] -> POST /_pewter/jobs/ses_vm1/finish & optimistic "Done" + "VM deleted" UI!
          const finishBtn = modelUpdatedBar.querySelector('[data-pt-job-action="finish"]');
          if (!finishBtn || finishBtn.disabled) { console.error('NO_FINISH_VM_BTN', finishBtn); process.exit(9); }
          finishBtn.click();
          await new Promise(r => setTimeout(r, 25));
          const finishReq = sentRequests.find(x => x.url.includes('/_pewter/jobs/ses_vm1/finish'));
          if (!finishReq || finishReq.init.headers.Authorization !== 'Bearer tok_jobs' || JSON.parse(finishReq.init.body).room_id !== ROOM_ID) {
            console.error('BAD_FINISH_VM_REQUEST', finishReq);
            process.exit(9);
          }
          const finishedJobBar = topSlot.querySelector('.pt-job-bar');
          if (
            !finishedJobBar ||
            !finishedJobBar.textContent.includes('Done') ||
            !finishedJobBar.textContent.includes('VM deleted · €0.002') ||
            finishedJobBar.querySelector('[data-pt-job-action="finish"]')
          ) {
            console.error('MISSING_OPTIMISTIC_DONE_VM_DELETED_STATE', finishedJobBar && finishedJobBar.textContent);
            process.exit(9);
          }

          // Verify non-swarm VM peer crew (no swarm_id, coordinator waiting while 1 of 2 peers is working)
          // renders as "Working" + "1 of 2 peers" instead of falsely showing "Waiting for you"!
          let fakeJobCurrent = {
            session_id: 'ses_crew1',
            project: 'ligand',
            state: 'waiting',
            waiting_for_human: true,
            started_at: Math.floor(Date.now() / 1000) - 180,
            vm: { state: 'running', server_type: 'cx23', cost_cents: 1 },
            members: [
              { name: 'scout', state: 'working' },
              { name: 'tests', state: 'idle' },
            ],
          };
          fakeRoom.currentState.getStateEvents = (type, sk) =>
            (type === 'net.intentiondense.pewter.job' && sk === '$root1') ? { getContent: () => fakeJobCurrent } : null;
          // Clear optimistic patch by opening away and back after forcing state refresh
          delete fakeJobState.swarm_id;
          Object.assign(fakeJobState, fakeJobCurrent);
          fakeRoom.currentState.getStateEvents = (type, sk) =>
            (type === 'net.intentiondense.pewter.job' && sk === '$newCrewRoot') ? { getContent: () => fakeJobCurrent } : null;
          window.__pewterOpenThread(ROOM_ID, '$newCrewRoot');
          await new Promise(r => setTimeout(r, 25));
          const crewBar = topSlot.querySelector('.pt-job-bar');
          if (
            !crewBar ||
            !crewBar.textContent.includes('Working') ||
            crewBar.textContent.includes('Waiting for you') ||
            !crewBar.textContent.includes('1 of 2 peers')
          ) {
            console.error('BAD_CREW_PEER_WORKING_BAR', crewBar && crewBar.textContent);
            process.exit(9);
          }

          // Verify sleeping VM state renders "VM sleeping · €0.01" (no live uptime ticking), disables Resize,
          // and keeps Backend/Model selects + Finish VM active for snapshot cleanup!
          const sleepingJobCurrent = {
            session_id: 'ses_sleep1',
            project: 'ligand',
            backend: 'claude-code',
            model: 'claude-opus-5-6',
            state: 'waiting',
            waiting_for_human: true,
            started_at: Math.floor(Date.now() / 1000) - 7200,
            vm: { state: 'sleeping', server_type: 'cx23', cost_cents: 1 },
          };
          fakeRoom.currentState.getStateEvents = (type, sk) =>
            (type === 'net.intentiondense.pewter.job' && sk === '$sleepRoot') ? { getContent: () => sleepingJobCurrent } : null;
          window.__pewterOpenThread(ROOM_ID, '$sleepRoot');
          await new Promise(r => setTimeout(r, 25));
          const sleepBar = topSlot.querySelector('.pt-job-bar');
          const sleepVmBadge = sleepBar && sleepBar.querySelector('[data-pt-job-vm="sleeping"]');
          const sleepResizeSel = sleepBar && sleepBar.querySelector('[data-pt-job-action="resize"]');
          const sleepFinishBtn = sleepBar && sleepBar.querySelector('[data-pt-job-action="finish"]');
          const sleepModelSel = sleepBar && sleepBar.querySelector('[data-pt-job-action="model"]');
          if (
            !sleepVmBadge ||
            sleepVmBadge.textContent !== 'VM sleeping · €0.01' ||
            !sleepResizeSel ||
            !sleepResizeSel.disabled ||
            !sleepFinishBtn ||
            sleepFinishBtn.disabled ||
            !sleepModelSel ||
            sleepModelSel.disabled
          ) {
            console.error('BAD_SLEEPING_VM_BAR', sleepVmBadge && sleepVmBadge.textContent, sleepResizeSel && sleepResizeSel.disabled);
            process.exit(9);
          }

          // Click sidebar '+' (New thread) -> switches to 'create' mode with @ligand:<project> chips + folder picker,
          // attaches net.intentiondense.pewter.folder via __pewterSendThreadId, and __pewterAfterSend pins & opens new root!
          const addBtn = qa.querySelector('.pewter-thread-add');
          addBtn.click();
          await new Promise(r => setTimeout(r, 25));
          if (window.__pewterViewMode(ROOM_ID) !== 'create' || !createSlot.querySelector('[data-pt-starter-project="ligand"]')) {
            console.error('BAD_CREATE_SLOT');
            process.exit(10);
          }
          // The new-job form is ONE flat card of label/control rows (no boxes nested inside boxes).
          // (The default native backend lists no models here, so the Model row only appears once Claude Code is picked.)
          const formRows = createSlot.querySelectorAll('.pt-form-row');
          if (
            formRows.length !== 4 ||
            formRows.some(r => r.children.length !== 2 || r.children[0].className !== 'pt-form-label' || r.children[1].className !== 'pt-form-ctl') ||
            formRows.map(r => r.children[0].textContent).join('|') !== 'Project|Backend|Runs on|Folder' ||
            !createSlot.querySelector('[data-pt-project-picker]') ||
            !createSlot.querySelector('[data-pt-backend-picker]') ||
            createSlot.querySelector('[data-pt-model-picker]') ||
            !createSlot.querySelector('[data-pt-vm-picker]') ||
            !createSlot.querySelector('[data-pt-folder-picker]') ||
            createSlot.querySelector('.pt-folder-box') ||
            createSlot.querySelector('[data-pt-vm-choice="local"]').getAttribute('aria-pressed') !== 'true' ||
            createSlot.querySelector('[data-pt-vm-choice="vm"]').getAttribute('aria-pressed') !== 'false'
          ) {
            console.error('BAD_JOB_FORM_LAYOUT', formRows.map(r => r.children[0].textContent));
            process.exit(10);
          }
          // Verify Throwaway VM toggle attaches net.intentiondense.pewter.vm=true, clears folder picker,
          // and toggling back restores folder picker cleanly!
          const vmToggle = createSlot.querySelector('[data-pt-vm-toggle]');
          if (!vmToggle) { console.error('NO_VM_TOGGLE'); process.exit(10); }
          vmToggle.click();
          if (createSlot.querySelector('[data-pt-folder-picker]')) {
            console.error('VM_MODE_SHOULD_HIDE_LOCAL_FOLDER_PICKER');
            process.exit(10);
          }
          // "Runs on" is a two-option choice: picking Throwaway VM again is idempotent (it never flips back).
          createSlot.querySelector('[data-pt-vm-toggle]').click();
          if (
            createSlot.querySelector('[data-pt-vm-toggle]').getAttribute('aria-pressed') !== 'true' ||
            createSlot.querySelector('[data-pt-vm-choice="local"]').getAttribute('aria-pressed') !== 'false' ||
            !createSlot.querySelector('[data-pt-selected-vm="1"]') ||
            createSlot.querySelector('[data-pt-folder-picker]')
          ) {
            console.error('VM_CHOICE_SHOULD_BE_IDEMPOTENT');
            process.exit(10);
          }
          const bareVmMsg = { msgtype: 'm.text', body: 'build throwaway vm check' };
          window.__pewterSendThreadId(ROOM_ID, 'm.room.message', bareVmMsg);
          if (
            bareVmMsg['net.intentiondense.pewter.vm'] !== true ||
            'net.intentiondense.pewter.vm_size' in bareVmMsg ||
            'net.intentiondense.pewter.folder' in bareVmMsg ||
            bareVmMsg.body !== '@ligand:ligand build throwaway vm check'
          ) {
            console.error('BAD_VM_MESSAGE_CONTENT_KEYS', bareVmMsg);
            process.exit(10);
          }
          // Verify VM size picker (default cx23 pre-selected, picking cx53 attaches net.intentiondense.pewter.vm_size="cx53")!
          const vmSizeRow = createSlot.querySelector('[data-pt-vm-size-picker]');
          const cx23Chip = createSlot.querySelector('[data-pt-vm-size-choice="cx23"]');
          const cx53Chip = createSlot.querySelector('[data-pt-vm-size-choice="cx53"]');
          if (!vmSizeRow || !cx23Chip || !cx53Chip || cx23Chip.getAttribute('aria-pressed') !== 'true') {
            console.error('MISSING_VM_SIZE_PICKER');
            process.exit(10);
          }
          cx53Chip.click();
          if (
            createSlot.querySelector('[data-pt-vm-size-choice="cx53"]').getAttribute('aria-pressed') !== 'true' ||
            createSlot.querySelector('[data-pt-vm-size-choice="cx23"]').getAttribute('aria-pressed') !== 'false'
          ) {
            console.error('BAD_VM_SIZE_SELECTION');
            process.exit(10);
          }
          // Verify Claude Code & Antigravity backends combine cleanly with Throwaway VM + VM size + Model picker!
          const ccOnVmChoice = createSlot.querySelector('[data-pt-backend-choice="cc"]');
          if (!ccOnVmChoice || ccOnVmChoice.disabled) {
            console.error('CC_SHOULD_BE_ENABLED_ON_THROWAWAY_VM');
            process.exit(10);
          }
          ccOnVmChoice.click();
          const modelSel = createSlot.querySelector('[data-pt-model-select="1"]');
          const sonnetOpt = createSlot.querySelector('[data-pt-model-choice="sonnet"]');
          const opus55Opt = createSlot.querySelector('[data-pt-model-choice="claude-opus-5-5"]');
          const modelRow = createSlot.querySelector('[data-pt-model-picker]');
          if (!modelRow || modelRow.className !== 'pt-form-row' || modelRow.children[0].textContent !== 'Model') {
            console.error('MISSING_MODEL_FORM_ROW');
            process.exit(10);
          }
          if (!modelSel || !sonnetOpt || !opus55Opt) {
            console.error('MISSING_CC_MODEL_PICKER_SELECT');
            process.exit(10);
          }
          modelSel.value = 'sonnet';
          modelSel.dispatchEvent({ type: 'change', target: modelSel });
          const ccVmMsg = { msgtype: 'm.text', body: 'check lean proof' };
          window.__pewterSendThreadId(ROOM_ID, 'm.room.message', ccVmMsg);
          if (
            ccVmMsg['net.intentiondense.pewter.vm'] !== true ||
            ccVmMsg['net.intentiondense.pewter.vm_size'] !== 'cx53' ||
            ccVmMsg['net.intentiondense.pewter.model'] !== 'sonnet' ||
            ccVmMsg.body !== '@ligand:ligand cc check lean proof'
          ) {
            console.error('BAD_CC_ON_VM_MSG', ccVmMsg);
            process.exit(10);
          }
          createSlot.querySelector('[data-pt-backend-choice="default"]').click();
          // Switch back to the local sandbox to verify Backend selector (cc / agy / native), Model/VM-size reset, and ~/ folder picker flows
          createSlot.querySelector('[data-pt-vm-choice="local"]').click();
          if (
            createSlot.querySelector('[data-pt-selected-vm="1"]') ||
            createSlot.querySelector('[data-pt-vm-size-picker]') ||
            !createSlot.querySelector('[data-pt-folder-picker]')
          ) {
            console.error('LOCAL_CHOICE_SHOULD_RESTORE_FOLDER_PICKER');
            process.exit(10);
          }

          const agyChoice = createSlot.querySelector('[data-pt-backend-choice="agy"]');
          if (!agyChoice || agyChoice.disabled) { console.error('BAD_AGY_BACKEND_CHOICE'); process.exit(10); }
          agyChoice.click();
          const agyModelSel = createSlot.querySelector('[data-pt-model-select="1"]');
          const orchOpt = createSlot.querySelector('[data-pt-model-choice="gemini-pro-orchestrator-neon"]');
          if (!agyModelSel || !orchOpt) { console.error('MISSING_AGY_ORCHESTRATOR_MODEL_SELECT'); process.exit(10); }
          agyModelSel.value = 'gemini-pro-orchestrator-neon';
          agyModelSel.dispatchEvent({ type: 'change', target: agyModelSel });
          const bareAgyMsg = { msgtype: 'm.text', body: 'inspect thread header', formatted_body: '<p>inspect thread header</p>' };
          window.__pewterSendThreadId(ROOM_ID, 'm.room.message', bareAgyMsg);
          if (
            bareAgyMsg['net.intentiondense.pewter.model'] !== 'gemini-pro-orchestrator-neon' ||
            bareAgyMsg.body !== '@ligand:ligand agy inspect thread header' ||
            !bareAgyMsg.formatted_body.startsWith('@ligand:ligand agy ')
          ) {
            console.error('BAD_AGY_AUTO_PREFIX', bareAgyMsg);
            process.exit(10);
          }
          const agyModelSelReset = createSlot.querySelector('[data-pt-model-select="1"]');
          agyModelSelReset.value = '';
          agyModelSelReset.dispatchEvent({ type: 'change', target: agyModelSelReset });
          const explicitProjMsg = { msgtype: 'm.text', body: '@ligand:ligand check tests' };
          window.__pewterSendThreadId(ROOM_ID, 'm.room.message', explicitProjMsg);
          if (explicitProjMsg.body !== '@ligand:ligand agy check tests') {
            console.error('BAD_AGY_MENTION_INJECT', explicitProjMsg);
            process.exit(10);
          }

          const folderToggle = createSlot.querySelector('[data-pt-folder-toggle]');
          if (!folderToggle) { console.error('NO_FOLDER_TOGGLE'); process.exit(10); }
          folderToggle.click();
          await new Promise(r => setTimeout(r, 25));
          const folderInput = createSlot.querySelector('.pt-folder-input');
          const folderApply = createSlot.querySelector('[data-pt-folder-apply]');
          folderInput.value = '~/src/bio-pipeline/';
          folderApply.click();
          // A custom ~/ folder shows as a path badge and locks Claude Code & Antigravity (with a reason tooltip).
          const folderBadge = createSlot.querySelector('[data-pt-selected-folder="src/bio-pipeline"]');
          const lockedCc = createSlot.querySelector('[data-pt-backend-choice="cc"]');
          if (!folderBadge || folderBadge.textContent !== '~/src/bio-pipeline' || !lockedCc.disabled || !lockedCc.title || !createSlot.querySelector('[data-pt-folder-clear]')) {
            console.error('BAD_SELECTED_FOLDER_ROW', folderBadge && folderBadge.textContent);
            process.exit(10);
          }
          const bareFolderMsg = { msgtype: 'm.text', body: 'run quality checks' };
          window.__pewterSendThreadId(ROOM_ID, 'm.room.message', bareFolderMsg);
          if (
            bareFolderMsg['net.intentiondense.pewter.folder'] !== 'src/bio-pipeline' ||
            bareFolderMsg.body !== '@ligand:ligand run quality checks'
          ) {
            console.error('MISSING_AUTO_LIGAND_PREFIX_ON_FOLDER_JOB', bareFolderMsg);
            process.exit(10);
          }
          const msgContent = { msgtype: 'm.text', body: '@ligand:ligand ship it' };
          const sendTid = window.__pewterSendThreadId(ROOM_ID, 'm.room.message', msgContent);
          if (sendTid || msgContent['net.intentiondense.pewter.folder'] !== 'src/bio-pipeline' || msgContent.body !== '@ligand:ligand ship it') {
            console.error('MISSING_FOLDER_CONTENT_KEY', sendTid, msgContent);
            process.exit(10);
          }
          let resolveNewJob2 = null;
          const newJob2Prom = new Promise((res) => { resolveNewJob2 = res; });
          window.__pewterAfterSend(ROOM_ID, null, 'm.room.message', msgContent, newJob2Prom);
          const inflightCreateProm = window.__pewterPendingCreate(ROOM_ID, 'm.room.message');
          if (!inflightCreateProm) {
            console.error('MISSING_PENDING_CREATE_PROMISE_WHILE_ROOT_INFLIGHT');
            process.exit(11);
          }
          resolveNewJob2({ event_id: '$newJob2' });
          const resolvedRootId = await inflightCreateProm;
          if (
            resolvedRootId !== '$newJob2' ||
            window.__pewterPendingCreate(ROOM_ID, 'm.room.message') !== null ||
            window.__pewterActiveRootId(ROOM_ID) !== '$newJob2'
          ) {
            console.error('IMMEDIATE_CREATE_TO_THREAD_TRANSITION_FAILED', resolvedRootId, window.__pewterActiveRootId(ROOM_ID));
            process.exit(11);
          }
          await new Promise(r => setTimeout(r, 30));
          if (!pinnedEvents.includes('$newJob2') || window.__pewterActiveRootId(ROOM_ID) !== '$newJob2') {
            console.error('CREATE_TO_THREAD_TRANSITION_FAILED', pinnedEvents, window.__pewterActiveRootId(ROOM_ID));
            process.exit(11);
          }

          // Escape closes back to main channel!
          window.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
          if (window.__pewterViewMode(ROOM_ID) !== '') {
            console.error('ESC_CLOSE_FAILED', window.__pewterViewMode(ROOM_ID));
            process.exit(12);
          }

          // Private job channels (like #bio-jobs or any room with @ligand joined) are also detected as job rooms!
          const BIO_ROOM_ID = '!bio_jobs_room:pewter.intentiondense.net';
          window.__pewterMatrixClient.getRoom = (rid) => {
            if (rid === BIO_ROOM_ID) {
              return {
                roomId: BIO_ROOM_ID,
                name: 'bio-surgery',
                getCanonicalAlias: () => '',
                getJoinedMembers: () => [{ userId: '@sylvia:pewter.intentiondense.net' }, { userId: '@ligand:pewter.intentiondense.net' }],
              };
            }
            return fakeRoom;
          };
          window.__pewterOpenThread(BIO_ROOM_ID, '');
          // Open 'create' via placeholder check
          const bioRoom = window.__pewterMatrixClient.getRoom(BIO_ROOM_ID);
          if (!bioRoom || bioRoom.getJoinedMembers().length !== 2) {
            console.error('BAD_BIO_MOCK');
            process.exit(13);
          }

          console.log('NATIVE_THREADS_AND_JOBS_UI_OK');
          process.exit(0);
        }, 50);
        """.replace("__INIT_PATH__", json.dumps(str(init_path)))
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("NATIVE_THREADS_AND_JOBS_UI_OK", res.stdout)

    @unittest.skipUnless(shutil.which("node"), "node required for JS runtime check")
    def test_unpinned_cli_job_discovered_from_state_and_sorted_above_older_threads(self):
        init_path = Path(__file__).resolve().parent / "pewter-init.js"
        script = r"""
          const fs = require('fs');
          const code = fs.readFileSync(__INIT_PATH__, 'utf8');
          global.window = global;
          window.location = { origin: 'https://pewter.intentiondense.net', host: 'pewter.intentiondense.net', pathname: '/home/%23jobs%3Apewter.intentiondense.net/' };
          const ROOM_ID = '!jobs_room:pewter.intentiondense.net';
          const store = new Map([
            ['cinny_access_token', 'tok_jobs'],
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
          window.addEventListener = () => {};
          window.removeEventListener = () => {};
          window.dispatchEvent = () => {};
          window.history = { pushState() {}, replaceState() {} };
          window.requestAnimationFrame = (fn) => setTimeout(fn, 0);
          window.getComputedStyle = () => ({ display: 'block', flexDirection: 'row' });
          window.MutationObserver = class { observe() {} };
          window.DOMParser = class { parseFromString() { return { body: { firstElementChild: { childNodes: [] }, childNodes: [] } }; } };
          window.__pewterMatrixClient = {
            getRoom: (rid) => rid === ROOM_ID ? {
              roomId: ROOM_ID,
              name: 'jobs',
              getCanonicalAlias: () => '#jobs:pewter.intentiondense.net',
              getJoinedMembers: () => [{ userId: '@sylvia:pewter.intentiondense.net' }, { userId: '@ligand:pewter.intentiondense.net' }],
              currentState: { getStateEvents: () => [] },
            } : null,
          };
          window.fetch = async (url) => {
            if (url.includes('/directory/room/')) return { ok: true, status: 200, json: async () => ({ room_id: ROOM_ID }) };
            if (url.includes('/joined_members')) return { ok: true, status: 200, json: async () => ({ joined: { '@sylvia:pewter.intentiondense.net': {}, '@ligand:pewter.intentiondense.net': {} } }) };
            if (url.includes('/threads')) {
              return {
                ok: true, status: 200,
                json: async () => ({
                  chunk: [{
                    event_id: '$olderReplied', sender: '@sylvia:pewter.intentiondense.net', origin_server_ts: 1000, type: 'm.room.message',
                    content: { msgtype: 'm.text', body: '@ligand:ligand Old job with replies' },
                    unsigned: { 'm.relations': { 'm.thread': { count: 4, latest_event: { event_id: '$r4', origin_server_ts: 4000, sender: '@ligand:pewter.intentiondense.net' } } } }
                  }]
                })
              };
            }
            if (url.includes('/state/m.room.pinned_events')) {
              return { ok: true, status: 200, json: async () => ({ pinned: ['$olderReplied'] }) };
            }
            if (url.endsWith('/state')) {
              return {
                ok: true, status: 200,
                json: async () => ([
                  {
                    type: 'net.intentiondense.pewter.job',
                    state_key: '$cliUnpinned0Reply',
                    sender: '@ligand:pewter.intentiondense.net',
                    content: { session_id: 'ses_cli1', project: 'ligand', backend: 'claude-code', model: 'claude-opus-5-6', state: 'running', started_at: 2, updated_at: 2 }
                  },
                  {
                    type: 'net.intentiondense.pewter.job',
                    state_key: '$olderReplied',
                    sender: '@ligand:pewter.intentiondense.net',
                    content: { session_id: 'ses_done1', project: 'ligand', backend: 'claude-code', model: 'claude-opus-5-6', state: 'done', started_at: 50, updated_at: 99 }
                  }
                ])
              };
            }
            if (url.includes('/event/%24cliUnpinned0Reply')) {
              return {
                ok: true, status: 200,
                json: async () => ({
                  event_id: '$cliUnpinned0Reply', sender: '@weft:pewter.intentiondense.net', origin_server_ts: 2000, type: 'm.room.message',
                  content: { msgtype: 'm.text', body: '@ligand:ligand cc Research Sauers vs ATG' }
                })
              };
            }
            return { ok: true, status: 200, json: async () => ({}) };
          };
          const mkText = (t) => ({ nodeType: 3, textContent: String(t || '') });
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
          const mkEl = (tag) => {
            const el = {
              tagName: tag.toUpperCase(),
              nodeType: 1,
              id: '',
              className: '',
              children: [],
              childNodes: [],
              listeners: {},
              style: { setProperty() {} },
              dataset: {},
              classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
              attributes: new Map(),
              setAttribute(k, v) { if (k === 'id') this.id = String(v); if (k === 'class') this.className = String(v); this.attributes.set(k, String(v)); },
              getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; },
              removeAttribute(k) { this.attributes.delete(k); },
              hasAttribute(k) { return this.attributes.has(k); },
              appendChild(c) { if (!c) return c; c.parentElement = this; c.parentNode = this; this.childNodes.push(c); if (c.nodeType === 1) this.children.push(c); return c; },
              insertBefore(c) { return this.appendChild(c); },
              replaceChild(n, o) {
                const ci = this.children.indexOf(o);
                if (ci >= 0) this.children[ci] = n;
                const ni = this.childNodes.indexOf(o);
                if (ni >= 0) this.childNodes[ni] = n;
                n.parentElement = this; n.parentNode = this;
              },
              removeChild(c) { this.children = this.children.filter(x => x !== c); this.childNodes = this.childNodes.filter(x => x !== c); },
              remove() { if (this.parentNode && this.parentNode.removeChild) this.parentNode.removeChild(this); },
              contains(target) { let cur = target; while (cur) { if (cur === this) return true; cur = cur.parentNode; } return false; },
              closest(sel) { let cur = this; while (cur && cur.nodeType === 1) { if (matchesSel(cur, sel, cur.parentElement)) return cur; cur = cur.parentElement; } return null; },
              addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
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
              get firstElementChild() { return this.children[0] || null; },
              get lastElementChild() { return this.children[this.children.length - 1] || null; },
              get firstChild() { return this.childNodes[0] || null; },
              set textContent(v) { this.children = []; this.childNodes = [mkText(v)]; },
              get textContent() { return this.childNodes.map(c => c.textContent || '').join(''); },
              set innerHTML(h) { this.children = []; this.childNodes = []; if (h) this.childNodes.push(mkText(String(h).replace(/<[^>]+>/g, ''))); },
              get innerHTML() { return ''; },
            };
            return el;
          };
          const qa = mkEl('div');
          qa.setAttribute('data-index', '0');
          const anchor = mkEl('a');
          anchor.setAttribute('href', '/home/%23jobs%3Apewter.intentiondense.net');
          anchor.textContent = 'jobs';
          qa.appendChild(anchor);
          const listSlot = mkEl('div');
          listSlot.setAttribute('data-pewter-list-slot', ROOM_ID);
          const body = mkEl('body');
          body.appendChild(qa);
          body.appendChild(listSlot);
          global.document = {
            readyState: 'complete',
            visibilityState: 'hidden',
            body,
            head: mkEl('head'),
            documentElement: mkEl('html'),
            createElement: mkEl,
            createTextNode: mkText,
            createDocumentFragment: () => mkEl('frag'),
            createElementNS: (_ns, tag) => mkEl(tag),
            getElementById: (id) => body.querySelector('#' + id),
            addEventListener() {},
            querySelectorAll: (sel) => sel === '[data-index] a[href]' ? [anchor] : body.querySelectorAll(sel),
            querySelector: (sel) => body.querySelector(sel),
          };
          eval(code);
          setTimeout(() => {
            const cards = qa.querySelectorAll('.pewter-thread-card');
            const titles = cards.map(c => c.textContent);
            const idxCli = titles.findIndex(t => t.includes('Research Sauers vs ATG'));
            const idxOld = titles.findIndex(t => t.includes('Old job with replies'));
            if (idxCli === -1 || idxOld === -1 || idxCli >= idxOld) {
              console.error('CLI_JOB_NOT_AT_TOP', { idxCli, idxOld, titles });
              process.exit(2);
            }

            // Also verify `net.intentiondense.ligand` `{handle, model}` renders a `scout · gemini-4-neon` pill on @ligand messages!
            window.__pewterMatrixClient = {
              getRoom: (rid) => rid === ROOM_ID ? {
                roomId: ROOM_ID,
                name: 'jobs',
                getCanonicalAlias: () => '#jobs:pewter.intentiondense.net',
                getJoinedMembers: () => [{ userId: '@sylvia:pewter.intentiondense.net' }, { userId: '@ligand:pewter.intentiondense.net' }],
                currentState: { getStateEvents: () => [] },
                findEventById: (eid) => eid === '$peerMsg1' ? {
                  getSender: () => '@ligand:pewter.intentiondense.net',
                  getContent: () => ({
                    msgtype: 'm.text',
                    body: 'Checked commit timestamps.',
                    'net.intentiondense.ligand': { session: 'ses_peer1', handle: 'scout', model: 'gemini-4-neon' }
                  })
                } : null,
              } : null,
            };
            const msgRow = mkEl('div');
            msgRow.setAttribute('data-message-id', '$peerMsg1');
            const hdrRow = mkEl('div');
            const tm = mkEl('time');
            tm.textContent = '08:12';
            hdrRow.appendChild(tm);
            msgRow.appendChild(hdrRow);
            msgRow.querySelector = (sel) => {
              if (sel === 'time') return tm;
              if (sel === '[data-pewter-ligand-meta]') {
                return hdrRow.children.find(c => c.getAttribute && c.getAttribute('data-pewter-ligand-meta') === '1') || null;
              }
              return null;
            };
            const origQSA = global.document.querySelectorAll;
            global.document.querySelectorAll = (sel) => sel === '[data-message-id]' ? [msgRow] : origQSA(sel);
            window.__pewterOpenThread(ROOM_ID, '$cliUnpinned0Reply');
            setTimeout(() => {
              const pill = msgRow.querySelector('[data-pewter-ligand-meta]');
              if (!pill || pill.textContent !== 'scout · gemini-4-neon') {
                console.error('MISSING_LIGAND_PEER_META_PILL', pill && pill.textContent);
                process.exit(3);
              }

              // Verify `@job-*` appservice messages + job-bar crew member pills + `m.mentions.user_ids` enrichment:
              // 1) `@job-honest-toad-neon` whose header displayname has NO parenthesized model gets a model-only pill (`gemini-4-neon`),
              //    while a header displayname ending in `(Gemini Neon)` suppresses redundant duplicate model tags unless model changes!
              // 2) `job.pewter_user` + `job.members[*].pewter_user` render `.pt-job-member-pill` crew pills in the job status bar,
              //    and replying in the thread with `@neon` or `@job-honest-toad-neon` auto-populates `m.mentions.user_ids`!
              const jobStateEv = {
                getStateKey: () => '$cliUnpinned0Reply',
                getSender: () => '@ligand:pewter.intentiondense.net',
                getContent: () => ({
                  session_id: 'ses_toad',
                  project: 'ligand',
                  state: 'running',
                  model: 'claude-opus-5-6',
                  pewter_user: '@job-honest-toad:pewter.intentiondense.net',
                  members: [
                    {
                      name: 'neon',
                      session: 'ses_neon',
                      model: 'gemini-4-neon',
                      state: 'working',
                      pewter_user: '@job-honest-toad-neon:pewter.intentiondense.net'
                    }
                  ]
                })
              };
              window.__pewterMatrixClient = {
                getRoom: (rid) => rid === ROOM_ID ? {
                  roomId: ROOM_ID,
                  name: 'jobs',
                  getCanonicalAlias: () => '#jobs:pewter.intentiondense.net',
                  getJoinedMembers: () => [
                    { userId: '@sylvia:pewter.intentiondense.net' },
                    { userId: '@ligand:pewter.intentiondense.net' },
                    { userId: '@job-honest-toad:pewter.intentiondense.net' },
                    { userId: '@job-honest-toad-neon:pewter.intentiondense.net' }
                  ],
                  currentState: {
                    getStateEvents: (t, sk) => {
                      if (t !== 'net.intentiondense.pewter.job') return sk !== undefined ? null : [];
                      if (sk !== undefined) return sk === '$cliUnpinned0Reply' ? jobStateEv : null;
                      return [jobStateEv];
                    }
                  },
                  findEventById: (eid) => {
                    if (eid === '$jobAcctPlain') {
                      return {
                        getSender: () => '@job-honest-toad-neon:pewter.intentiondense.net',
                        getContent: () => ({
                          msgtype: 'm.text',
                          body: 'Rendered preview.',
                          'net.intentiondense.ligand': { session: 'ses_neon', handle: 'neon', model: 'gemini-4-neon' }
                        })
                      };
                    }
                    if (eid === '$jobAcctParenSame') {
                      return {
                        getSender: () => '@job-honest-toad-neon:pewter.intentiondense.net',
                        getContent: () => ({
                          msgtype: 'm.text',
                          body: 'Same model in displayname.',
                          'net.intentiondense.ligand': { session: 'ses_neon', handle: 'neon', model: 'gemini-4-neon' }
                        })
                      };
                    }
                    if (eid === '$jobAcctParenSwitched') {
                      return {
                        getSender: () => '@job-honest-toad-neon:pewter.intentiondense.net',
                        getContent: () => ({
                          msgtype: 'm.text',
                          body: 'Switched to Carbon mid-job.',
                          'net.intentiondense.ligand': { session: 'ses_neon', handle: 'neon', model: 'gemini-4-carbon' }
                        })
                      };
                    }
                    return null;
                  },
                } : null,
              };

              const mkJobMsg = (id, authorLabel) => {
                const row = mkEl('div');
                row.setAttribute('data-message-id', id);
                const hdr = mkEl('div');
                const auth = mkEl('span');
                auth.textContent = authorLabel;
                const t = mkEl('time');
                t.textContent = '20:35';
                hdr.appendChild(auth);
                hdr.appendChild(t);
                hdr.childNodes = hdr.children;
                row.appendChild(hdr);
                row.querySelector = (sel) => {
                  if (sel === 'time') return t;
                  if (sel === '[data-pewter-ligand-meta]') {
                    return hdr.children.find(c => c.getAttribute && c.getAttribute('data-pewter-ligand-meta') === '1') || null;
                  }
                  return null;
                };
                return row;
              };
              const topbarSlot = mkEl('div');
              topbarSlot.setAttribute('data-pewter-topbar-slot', ROOM_ID);
              body.appendChild(topbarSlot);
              const mPlain = mkJobMsg('$jobAcctPlain', 'honest-toad · neon');
              const mParenSame = mkJobMsg('$jobAcctParenSame', 'honest-toad · neon (Gemini Neon)');
              const mParenSwitched = mkJobMsg('$jobAcctParenSwitched', 'honest-toad · neon (Gemini Neon)');
              global.document.querySelectorAll = (sel) => sel === '[data-message-id]' ? [mPlain, mParenSame, mParenSwitched] : origQSA(sel);
              window.__pewterOpenThread(ROOM_ID, '$cliUnpinned0Reply');

              setTimeout(() => {
                const pPlain = mPlain.querySelector('[data-pewter-ligand-meta]');
                const pSame = mParenSame.querySelector('[data-pewter-ligand-meta]');
                const pSwitched = mParenSwitched.querySelector('[data-pewter-ligand-meta]');
                if (!pPlain || pPlain.textContent !== 'gemini-4-neon') {
                  console.error('BAD_JOB_ACCT_PLAIN_PILL', pPlain && pPlain.textContent);
                  process.exit(4);
                }
                if (pSame) {
                  console.error('REDUNDANT_JOB_ACCT_PAREN_PILL', pSame.textContent);
                  process.exit(5);
                }
                if (!pSwitched || pSwitched.textContent !== 'gemini-4-carbon') {
                  console.error('MISSING_SWITCHED_MODEL_PILL', pSwitched && pSwitched.textContent);
                  process.exit(6);
                }

                // Crew member rows render in the right-hand Members sidebar slot (`[data-pewter-members-slot]`)
                // AND inside the collapsed single-line `.pt-job-crew-popover` dropdown (`@honest-toad` + `@neon`)
                // without bloating `.pt-job-bar` into a 2-row header!
                const membersSlot = mkEl('div');
                membersSlot.setAttribute('data-pewter-members-slot', ROOM_ID);
                const origQS = global.document.querySelector;
                global.document.querySelector = (sel) =>
                  sel === '[data-pewter-members-slot]' ? membersSlot : origQS(sel);
                window.__pewterOpenThread(ROOM_ID, '$cliUnpinned0Reply');
                global.document.querySelector = origQS;

                const findCrewPills = (root) => {
                  const acc = [];
                  const walk = (n) => {
                    if (!n) return;
                    if (n.getAttribute && n.getAttribute('data-pt-job-member')) acc.push(n);
                    (n.children || []).forEach(walk);
                  };
                  walk(root);
                  return acc;
                };
                const memberCrewPills = findCrewPills(membersSlot);
                const popoverCrewPills = findCrewPills(topbarSlot);
                if (
                  !membersSlot.textContent.includes('Thread Crew') ||
                  memberCrewPills.length !== 2 ||
                  memberCrewPills[0].getAttribute('data-mxid') !== '@job-honest-toad:pewter.intentiondense.net' ||
                  memberCrewPills[1].getAttribute('data-mxid') !== '@job-honest-toad-neon:pewter.intentiondense.net' ||
                  popoverCrewPills.length !== 2 ||
                  popoverCrewPills[0].getAttribute('data-mxid') !== '@job-honest-toad:pewter.intentiondense.net' ||
                  popoverCrewPills[1].getAttribute('data-mxid') !== '@job-honest-toad-neon:pewter.intentiondense.net'
                ) {
                  console.error('BAD_CREW_MEMBER_PILLS', {
                    membersText: membersSlot.textContent,
                    memberCrew: memberCrewPills.map(p => ({ m: p.getAttribute('data-pt-job-member'), x: p.getAttribute('data-mxid') })),
                    popoverCrew: popoverCrewPills.map(p => ({ m: p.getAttribute('data-pt-job-member'), x: p.getAttribute('data-mxid') })),
                  });
                  process.exit(7);
                }

                // Replying inside the job thread with `@neon:` (trailing colon!) or `@job-honest-toad:` auto-enriches `m.mentions.user_ids`!
                const replyContent = { msgtype: 'm.text', body: '@neon: nice gears — also @job-honest-toad: please check' };
                const tid = window.__pewterSendThreadId(ROOM_ID, 'm.room.message', replyContent);
                const uids = (replyContent['m.mentions'] && replyContent['m.mentions'].user_ids) || [];
                if (
                  tid !== '$cliUnpinned0Reply' ||
                  !uids.includes('@job-honest-toad-neon:pewter.intentiondense.net') ||
                  !uids.includes('@job-honest-toad:pewter.intentiondense.net')
                ) {
                  console.error('BAD_JOB_THREAD_MENTION_ENRICH', { tid, replyContent });
                  process.exit(8);
                }
                console.log('CLI_JOB_DISCOVERY_AND_SORT_OK');
                process.exit(0);
              }, 60);
            }, 60);
          }, 120);
          """.replace("__INIT_PATH__", json.dumps(str(init_path)))
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("CLI_JOB_DISCOVERY_AND_SORT_OK", res.stdout)

    @unittest.skipUnless(shutil.which("node"), "node required for JS runtime check")
    def test_thread_rename_and_archive_lifecycle(self):
        init_path = WEB_DIR / "pewter-init.js"
        script = r"""
        const fs = require('fs');
        const code = fs.readFileSync(__INIT_PATH__, 'utf8');
        global.window = global;
        window.location = {
          origin: 'https://pewter.intentiondense.net',
          host: 'pewter.intentiondense.net',
          pathname: '/home/%23research%3Apewter.intentiondense.net/',
        };
        const store = new Map([
          ['cinny_access_token', 'tok_meta'],
          ['cinny_user_id', '@sylvia:pewter.intentiondense.net'],
          ['cinny_hs_base_url', 'https://pewter.intentiondense.net'],
        ]);
        window.localStorage = {
          get length() { return store.size; },
          key: (i) => Array.from(store.keys())[i],
          getItem: (k) => (store.has(k) ? store.get(k) : null),
          setItem: (k, v) => store.set(k, String(v)),
          removeItem: (k) => store.delete(k),
        };
        window.navigator = { userAgent: 'Mozilla/5.0', maxTouchPoints: 0 };
        window.addEventListener = () => {};
        window.getComputedStyle = () => ({ display: 'flex', flexDirection: 'column' });
        window.MutationObserver = class { observe() {} };

        const ROOM_ID = '!research:pewter.intentiondense.net';
        const metaState = new Map([
          ['$t2', { title: 'Initial Custom', updated_at: 10 }],
        ]);
        const putPayloads = [];

        window.fetch = async (url, init) => {
          const method = (init && init.method) || 'GET';
          if (url.includes('/_pewter/dictate/events')) return new Promise(() => {});
          if (url.includes('/directory/room/')) {
            return { ok: true, status: 200, json: async () => ({ room_id: ROOM_ID }) };
          }
          if (url.includes('/joined_members')) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                joined: {
                  '@sylvia:pewter.intentiondense.net': { display_name: 'sylvia' },
                  '@mica:pewter.intentiondense.net': { display_name: 'mica' },
                },
              }),
            };
          }
          if (url.includes('/state/net.intentiondense.pewter.thread_meta/')) {
            const sk = decodeURIComponent(url.split('/state/net.intentiondense.pewter.thread_meta/')[1]);
            if (method === 'PUT') {
              const body = JSON.parse(init.body);
              putPayloads.push({ sk, body });
              metaState.set(sk, body);
              return { ok: true, status: 200, json: async () => ({ event_id: '$st' + putPayloads.length }) };
            }
            const cur = metaState.get(sk);
            return cur
              ? { ok: true, status: 200, json: async () => cur }
              : { ok: false, status: 404, json: async () => ({ errcode: 'M_NOT_FOUND' }) };
          }
          if (url.includes('/state/m.room.pinned_events')) {
            return { ok: true, status: 200, json: async () => ({ pinned: [] }) };
          }
          if (url.endsWith('/state')) {
            const arr = [];
            metaState.forEach((content, state_key) => {
              arr.push({ type: 'net.intentiondense.pewter.thread_meta', state_key, content });
            });
            return { ok: true, status: 200, json: async () => arr };
          }
          if (url.includes('/threads')) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                chunk: [
                  {
                    event_id: '$t1',
                    sender: '@sylvia:pewter.intentiondense.net',
                    origin_server_ts: 2000,
                    type: 'm.room.message',
                    content: { msgtype: 'm.text', body: 'First topic raw body' },
                    unsigned: { 'm.relations': { 'm.thread': { count: 2, latest_event: { event_id: '$r1', origin_server_ts: 3000, sender: '@mica:pewter.intentiondense.net' } } } },
                  },
                  {
                    event_id: '$t2',
                    sender: '@mica:pewter.intentiondense.net',
                    origin_server_ts: 1000,
                    type: 'm.room.message',
                    content: { msgtype: 'm.text', body: 'Second raw body' },
                    unsigned: { 'm.relations': { 'm.thread': { count: 1, latest_event: { event_id: '$r2', origin_server_ts: 2500, sender: '@sylvia:pewter.intentiondense.net' } } } },
                  },
                ],
              }),
            };
          }
          return { ok: true, status: 200, json: async () => ({}) };
        };

        const mkText = (t) => ({ nodeType: 3, nodeValue: String(t), get textContent() { return this.nodeValue; } });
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
        const mkEl = (tag) => {
          const el = {
            tagName: tag.toUpperCase(),
            nodeType: 1,
            id: '',
            className: '',
            value: '',
            disabled: false,
            children: [],
            childNodes: [],
            listeners: {},
            style: { setProperty() {} },
            dataset: {},
            classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
            attributes: new Map(),
            setAttribute(k, v) {
              if (k === 'id') this.id = String(v);
              if (k === 'class') this.className = String(v);
              this.attributes.set(k, String(v));
            },
            getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; },
            removeAttribute(k) { this.attributes.delete(k); },
            hasAttribute(k) { return this.attributes.has(k); },
            appendChild(c) {
              if (!c) return c;
              c.parentElement = this;
              c.parentNode = this;
              this.childNodes.push(c);
              if (c.nodeType === 1) this.children.push(c);
              return c;
            },
            insertBefore(c) { return this.appendChild(c); },
            replaceChild(n, o) {
              const ci = this.children.indexOf(o);
              if (ci >= 0) this.children[ci] = n;
              const ni = this.childNodes.indexOf(o);
              if (ni >= 0) this.childNodes[ni] = n;
              n.parentElement = this;
              n.parentNode = this;
            },
            removeChild(c) {
              this.children = this.children.filter((x) => x !== c);
              this.childNodes = this.childNodes.filter((x) => x !== c);
            },
            remove() { if (this.parentNode && this.parentNode.removeChild) this.parentNode.removeChild(this); },
            contains(target) { let cur = target; while (cur) { if (cur === this) return true; cur = cur.parentNode; } return false; },
            closest(sel) { let cur = this; while (cur && cur.nodeType === 1) { if (matchesSel(cur, sel, cur.parentElement)) return cur; cur = cur.parentElement; } return null; },
            addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
            dispatchEvent(ev) { (this.listeners[ev.type] || []).forEach((fn) => fn(ev)); return true; },
            click() { this.dispatchEvent({ type: 'click', target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} }); },
            focus() { global.document.activeElement = this; },
            select() {},
            querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
            querySelectorAll(sel) {
              const parts = sel.split(',').map((s) => s.trim()).filter(Boolean);
              const out = [];
              const walk = (n) => {
                for (const c of n.children || []) {
                  if (parts.some((p) => matchesSel(c, p, this))) out.push(c);
                  walk(c);
                }
              };
              walk(this);
              return out;
            },
            get firstElementChild() { return this.children[0] || null; },
            get lastElementChild() { return this.children[this.children.length - 1] || null; },
            get firstChild() { return this.childNodes[0] || null; },
            set textContent(v) { this.children = []; this.childNodes = [mkText(v)]; },
            get textContent() { return this.childNodes.map((c) => c.textContent || '').join(''); },
            set innerHTML(h) { this.children = []; this.childNodes = []; if (h) this.childNodes.push(mkText(String(h).replace(/<[^>]+>/g, ''))); },
            get innerHTML() { return ''; },
          };
          return el;
        };

        const qa = mkEl('div');
        qa.setAttribute('data-index', '0');
        const anchor = mkEl('a');
        anchor.setAttribute('href', '/home/%23research%3Apewter.intentiondense.net');
        anchor.textContent = 'research';
        qa.appendChild(anchor);
        const topbarSlot = mkEl('div');
        topbarSlot.setAttribute('data-pewter-topbar-slot', ROOM_ID);
        const listSlot = mkEl('div');
        listSlot.setAttribute('data-pewter-list-slot', ROOM_ID);
        const body = mkEl('body');
        body.appendChild(qa);
        body.appendChild(topbarSlot);
        body.appendChild(listSlot);

        global.document = {
          readyState: 'complete',
          visibilityState: 'visible',
          activeElement: null,
          body,
          head: mkEl('head'),
          documentElement: mkEl('html'),
          createElement: mkEl,
          createTextNode: mkText,
          createDocumentFragment: () => mkEl('frag'),
          createElementNS: (_ns, tag) => mkEl(tag),
          getElementById: (id) => body.querySelector('#' + id),
          addEventListener() {},
          querySelectorAll: (sel) => (sel === '[data-index] a[href]' ? [anchor] : body.querySelectorAll(sel)),
          querySelector: (sel) => body.querySelector(sel),
        };

        const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
        eval(code);

        (async () => {
          await sleep(80);
          // 1. Initial load picks up $t2's custom title from /state
          let cards = qa.querySelectorAll('.pewter-thread-card');
          if (cards.length !== 2 || cards[0].children[0].textContent !== 'First topic raw body' || cards[1].children[0].textContent !== 'Initial Custom') {
            console.error('BAD_INITIAL_CARDS', cards.map((c) => c.textContent));
            process.exit(2);
          }

          // 2. Open $t1 and rename inline -> "Clean Renamed Topic"
          cards[0].click();
          await sleep(40);
          const renBtn = topbarSlot.querySelector('[data-pt-rename="1"]');
          if (!renBtn) { console.error('NO_RENAME_BTN'); process.exit(3); }
          renBtn.click();
          const renInput = topbarSlot.querySelector('[data-pt-rename-input="1"]');
          const renForm = topbarSlot.querySelector('[data-pt-rename-form="1"]');
          if (!renInput || !renForm || renInput.value !== 'First topic raw body') {
            console.error('BAD_RENAME_INPUT', renInput && renInput.value);
            process.exit(4);
          }
          renInput.value = 'Clean Renamed Topic';
          renInput.dispatchEvent({ type: 'input' });
          renForm.dispatchEvent({ type: 'submit', preventDefault() {} });
          await sleep(50);

          if (
            putPayloads.length !== 1 ||
            putPayloads[0].sk !== '$t1' ||
            putPayloads[0].body.title !== 'Clean Renamed Topic' ||
            !Number.isInteger(putPayloads[0].body.updated_at)
          ) {
            console.error('BAD_RENAME_PUT', putPayloads);
            process.exit(5);
          }
          if (topbarSlot.querySelector('[data-pt-title="1"]').textContent !== 'Clean Renamed Topic') {
            console.error('TOPBAR_NOT_RENAMED');
            process.exit(6);
          }
          cards = qa.querySelectorAll('.pewter-thread-card');
          if (cards[0].children[0].textContent !== 'Clean Renamed Topic') {
            console.error('SIDEBAR_NOT_RENAMED', cards.map((c) => c.textContent));
            process.exit(7);
          }

          // 3. Archive $t1 from topbar -> preserves custom title, closes drawer, hides $t1 from sidebar!
          const archBtn = topbarSlot.querySelector('[data-pt-archive="1"]');
          archBtn.click();
          await sleep(50);
          const archPut = putPayloads[putPayloads.length - 1];
          if (archPut.body.title !== 'Clean Renamed Topic' || archPut.body.archived !== true || !Number.isInteger(archPut.body.updated_at)) {
            console.error('BAD_ARCHIVE_PUT', archPut);
            process.exit(8);
          }
          cards = qa.querySelectorAll('.pewter-thread-card');
          if (cards.length !== 1 || cards[0].children[0].textContent !== 'Initial Custom') {
            console.error('ARCHIVED_STILL_IN_SIDEBAR', cards.map((c) => c.textContent));
            process.exit(9);
          }

          // 4. Open All threads list -> Active (1) / Archived (1) filter chips + sibling archive buttons (never nested buttons!)
          const allBtnOpen = qa.querySelector('.pewter-thread-add');
          allBtnOpen.click();
          topbarSlot.querySelector('[data-pt-list-btn="1"]').click();
          await sleep(60);
          let rows = listSlot.querySelectorAll('.pt-trow');
          const archFilter = listSlot.querySelector('[data-pt-filter="archived"]');
          if (rows.length !== 1 || rows[0].getAttribute('data-pt-thread') !== '$t2' || !archFilter || !archFilter.textContent.includes('Archived (1)')) {
            console.error('BAD_ACTIVE_LIST', rows.length, archFilter && archFilter.textContent);
            process.exit(10);
          }
          // Ensure row archive button is a sibling of .pt-trow, never nested inside .pt-trow
          if (rows[0].querySelector('[data-pt-row-archive]')) {
            console.error('NESTED_BUTTON_INSIDE_TROW');
            process.exit(11);
          }

          // Switch to Archived (1) and unarchive $t1 directly from the row button
          archFilter.click();
          await sleep(30);
          rows = listSlot.querySelectorAll('.pt-trow');
          if (rows.length !== 1 || rows[0].getAttribute('data-pt-thread') !== '$t1') {
            console.error('BAD_ARCHIVED_LIST', rows.length);
            process.exit(12);
          }
          const unarchRowBtn = listSlot.querySelector('[data-pt-row-archive="$t1"]');
          unarchRowBtn.click();
          await sleep(50);

          cards = qa.querySelectorAll('.pewter-thread-card');
          if (cards.length !== 2 || cards[0].children[0].textContent !== 'Clean Renamed Topic') {
            console.error('UNARCHIVE_DID_NOT_RESTORE_SIDEBAR', cards.map((c) => c.textContent));
            process.exit(13);
          }

          // 5. Open $t1 and Reset custom title -> reverts to "First topic raw body"
          cards[0].click();
          await sleep(30);
          topbarSlot.querySelector('[data-pt-rename="1"]').click();
          const resetBtn = topbarSlot.querySelector('[data-pt-rename-reset="1"]');
          if (!resetBtn) { console.error('NO_RESET_BTN'); process.exit(14); }
          resetBtn.click();
          await sleep(50);
          cards = qa.querySelectorAll('.pewter-thread-card');
          if (cards[0].children[0].textContent !== 'First topic raw body') {
            console.error('RESET_DID_NOT_RESTORE_AUTO_TITLE', cards[0].children[0].textContent);
            process.exit(15);
          }

          console.log('THREAD_RENAME_ARCHIVE_OK');
          process.exit(0);
        })();
        """.replace("__INIT_PATH__", json.dumps(str(init_path)))
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("THREAD_RENAME_ARCHIVE_OK", res.stdout)

    @unittest.skipUnless(shutil.which("node"), "node required for JS runtime check")
    def test_full_bundle_patch_enables_supports_threads_and_prevents_timeline_reset_deadlock(self):
        # Realistic minified Cinny + matrix-js-sdk surface exercising every sub1 patch in
        # patch_cinny_main_bundle, including:
        #  1. MatrixClient.prototype.supportsThreads() + X3e startClient({lazyLoadMembers:!0,threadSupport:!0})
        #  2. Thread timelineSet resetLiveTimeline() race where T0 -> T1 flips N=false before
        #     paginateEventTimeline finishes and emits TimelineReset #2 with all thread events.
        mini_cinny = (
            'const Cn={Annotation:"m.annotation",Replace:"m.replace",Thread:"m.thread"},'
            'gg={Chronological:"chronological"},ot={Timeline:"Room.timeline",TimelineRefresh:"Room.timelineRefresh",TimelineReset:"Room.timelineReset",Redaction:"Room.redaction"},'
            'Ht={Forward:"f",Backward:"b"},$p="$thread",o={jsx:(c,p,k)=>({c,p,k}),jsxs:(c,p,k)=>({c,p,k})};'
            'const effects=[],p={useState:init=>{const box={v:typeof init==="function"?init():init};'
            'return[box,fn=>{box.v=typeof fn==="function"?fn(box.v):fn}]},'
            'useMemo:fn=>fn(),useCallback:fn=>fn,useEffect:fn=>{effects.push(fn)},useRef:v=>({current:v})};'
            'const Qq=t=>{var e,n;return((e=t.getRelation())==null?void 0:e.rel_type)===Cn.Annotation||'
            '((n=t.getRelation())==null?void 0:n.rel_type)===Cn.Replace};'
            'const BU=()=>({pendingEventOrdering:gg.Chronological,threadSupport:!1});'
            'class MatrixClient{'
            'constructor(){this.clientOpts={}}'
            'getUserId(){return"@sylvia:pewter.intentiondense.net"}'
            'startClient(opts){this.clientOpts=opts;return Promise.resolve(opts)}'
            'supportsThreads(){var e;return((e=this.clientOpts)===null||e===void 0?void 0:e.threadSupport)||!1}'
            'addThreadRelationIfNeeded(l,s){if(s)l["m.relates_to"]={rel_type:"m.thread",event_id:s}}'
            'sendCompleteEvent(o){return Promise.resolve(o)}'
            'sendEvent(e,n,r,i,a){var s,u,l,c;return!(n!=null&&n.startsWith($p))&&n!==null?(c=i,l=r,u=n,s=null):(c=a,l=i,u=r,s=n),this.addThreadRelationIfNeeded(l,s,e),this.sendCompleteEvent({roomId:e,threadId:s,eventObject:{type:u,content:l},txnId:c})}'
            'getRoom(){return null}'
            'getEventTimeline(ts,id){return Promise.resolve(ts.getTimelineForEvent(id))}'
            '}'
            'const X3e=async t=>{await t.startClient({lazyLoadMembers:!0})};'
            'let activeClient=null;function ce(){if(!activeClient)throw new Error("MatrixClient not initialized!");return activeClient}'
            'async function Ca(t,e,n){const r=t.getRoom(e);if(!r)return;const i=r.getLiveTimeline().getEvents(),a=r.getEventReadUpTo(t.getUserId());return[i,a,n]}'
            'function uE(t,e){const n=t.getLiveTimeline().getEvents(),r=[];for(let i=n.length-1;i>=0&&(r.splice(r.length,0,...t.getUsersReadUpTo(n[i])),n[i].getId()!==e);i-=1);return r}'
            'const UA=t=>t.getUnfilteredTimelineSet().getLiveTimeline(),KE=(t,e)=>t.getUnfilteredTimelineSet().getTimelineForEvent(e)??void 0,'
            'YE=t=>t,h_=t=>[t],Rm=ts=>ts.reduce((a,x)=>a+x.getEvents().length,0),'
            'GE=t=>{const e=h_(UA(t)),n=Rm(e);return{linkedTimelines:e,range:{start:0,end:n}}},'
            'yMe=(t,e,i)=>t.getEventTimeline(e.getUnfilteredTimelineSet(),i),'
            'xMe=(t,e)=>{p.useEffect(()=>{const n=(i,a,s,u,l)=>{(a==null?void 0:a.roomId)!==t.roomId||!l.liveEvent||e(i)};return t.on(ot.Timeline,n),()=>{t.removeListener(ot.Timeline,n)}})},'
            'wMe=(t,e)=>{p.useEffect(()=>{const n=r=>{r.roomId===t.roomId&&e()};return t.on(ot.TimelineRefresh,n),()=>{t.removeListener(ot.TimelineRefresh,n)}})},'
            'HA=(t,e=!1)=>{const n=t.getEventReadUpTo(t.client.getUserId()??"");if(!n)return;const r=KE(t,n),i=r&&YE(r,Ht.Forward);return{readUptoEventId:n,inLiveTimeline:i===t.getLiveTimeline(),scrollTo:e}};'
            'function mountKMe(t){'
            'const [Ue,lt]=p.useState(()=>GE(t));'
            'const getN=()=>Ue.v.linkedTimelines[Ue.v.linkedTimelines.length-1]===UA(t);'
            'let N=getN();'
            'wMe(t,p.useCallback(()=>{N&&lt(GE(t))},[t,N]));'
            'const ke=null,requestAnimationFrame=fn=>fn();'
            '(ke&&YE(ke,Ht.Forward))===t.getLiveTimeline()&&requestAnimationFrame(()=>0);'
            'const i=activeClient,hfe=()=>vF(t.getLiveTimeline(),ev=>N5(i,ev)),vF=(tl,fn)=>tl.getEvents().find(fn),N5=()=>!0;'
            'var Or;function me(Dt,ke){const Ct=t.findEventById(Dt);if(!Ct)return;const Et=((Or=Eg(Dt,Ct,t.getUnfilteredTimelineSet()))==null?void 0:Or.getContent()["m.new_content"])??Ct.getContent(),{body:wt,formatted_body:Bn}=Et,{"m.relates_to":gi}=ke?{"m.relates_to":{rel_type:"m.thread",event_id:Dt}}:Ct.getWireContent();return[wt,Bn,gi]}'
            'const Eg=()=>null,ab=(ts,id)=>[ts,id],Pe="$ev1",xe=()=>ab(t.getUnfilteredTimelineSet(),Pe);'
            'const n="!r:p",R3="R3",ur=null,Ct=null,Y=!1,Fe=!0,we=()=>[1];'
            'const m1={reply:ur&&o.jsx(R3,{room:t,timelineSet:Ct,x:1})},m2={reply:ur&&o.jsx(R3,{room:t,timelineSet:Ct,x:2})};'
            'const hdr=!Y&&Fe&&we().length>0&&o.jsx("div",{});'
            'const inp={editableName:"RoomInput",editor:t,placeholder:"Send a message..."};'
            'return{Ue,rerender:()=>{N=getN()},rest:[hfe,me,xe,m1,m2,hdr,inp,Ca,uE,yMe,HA,BU]};'
            '}'
            'const $e={Paragraph:"paragraph"},X={start:()=>({path:[0,0],offset:0}),end:()=>({path:[0,0],offset:0})},'
            'qe={select:(ed,pt)=>{ed.selection={anchor:pt,focus:pt}},delete:()=>{}},'
            'ku=ed=>{if(!ed.selection||ed.selection.anchor.path[1]>0)throw new Error("Cannot find a descendant at path [0,2]")},'
            'ME=()=>{},wA=t=>{qe.delete(t,{at:{anchor:X.start(t,[]),focus:X.end(t,[])}}),ku(t,$e.Paragraph),ME(t)};'
            'let edSeq=0;const Vje=()=>({id:++edSeq,selection:null}),AIe=x=>x,hIe=x=>x,nTe=x=>x,tTe=x=>x,'
            '$Q=()=>{const[t]=p.useState(()=>tTe(nTe(hIe(AIe(Vje())))));return t};'
            'const Ei=k=>[k,()=>{}],pMe=k=>`draft:${k}`,Mee=k=>`reply:${k}`;'
            'function rPe(n){const[_,f]=Ei(pMe(n)),[E,k]=Ei(Mee(n));return[_,f,E,k]}'
            'const et=()=>[!1],useRoom=()=>({roomId:"!r:p"}),bindKey=()=>{},Box="Box",Tl="Tl",Typ="Typ",Inp="Inp",Hdr="Hdr",Txt="Txt",Btn="Btn",Ico="Ico",V={Cross:"x"};'
            'function RoomMembers(r,t){return o.jsxs(Box,{children:[o.jsx(Hdr,{outlined:!1,children:o.jsxs(Box,{grow:"Yes",gap:"200",children:[o.jsx(Box,{grow:"Yes",alignItems:"Center",gap:"200",children:o.jsxs(Txt,{size:"H3",truncate:!0,children:[r.getJoinedMemberCount()," Members"]})}),o.jsx(Box,{shrink:"No",children:o.jsx(Btn,{onClick:t,variant:"Surface",children:o.jsx(Ico,{src:V.Cross})})})]})}),o.jsx(Box,{grow:"Yes",children:"list"})]})}'
            'function Yee({eventId:t}){const e=p.useRef(null),n=p.useRef(null),[r]=et(Ze,"hideActivity"),i=useRoom(),{roomId:a}=i,s=$Q(),F=!0;'
            'return bindKey(window,p.useCallback(()=>{const focusEditorTarget=e.current;return focusEditorTarget},[s])),o.jsxs(Box,{ref:n,children:[o.jsxs(Box,{grow:"Yes",direction:"Column",children:[o.jsx(Tl,{room:i,eventId:t,roomInputRef:e,editor:s},a),o.jsx(Typ,{room:i})]}),F&&o.jsx(Inp,{room:i,editor:s,roomId:a,fileDropContainerRef:n,ref:e})]})}'
            'const Ze={};function XA({eventId:t,room:e}){const a=null,i=[],c={},Ctx="Ctx";const h=(a==null?void 0:a.roomId)===e.roomId||e.isCallRoom()||i.length>0;'
            'return o.jsx(Ctx,{value:c,children:o.jsxs(Box,{grow:"Yes",children:[o.jsx("aside",{roomId:e.roomId,label:"room-nav-placeholder"}),!h&&o.jsxs(Box,{grow:"Yes",direction:"Column",children:[o.jsx(Hdr,{}),o.jsx(Box,{grow:"Yes",children:o.jsx(Yee,{eventId:t})})]})]})})}'
            'export{MatrixClient,X3e,Qq,mountKMe,effects,ot,XA,Yee,wA,rPe,RoomMembers};'
        )
        patched = bpw.patch_cinny_main_bundle(mini_cinny)
        self.assertIsNotNone(patched)
        assert patched is not None

        with tempfile.TemporaryDirectory() as td:
            mod_path = Path(td) / "patched.mjs"
            mod_path.write_text(patched, encoding="utf-8")
            runner = f"""
            import {{ pathToFileURL }} from 'node:url';
            globalThis.window = globalThis;
            window.addEventListener = () => {{}};
            window.removeEventListener = () => {{}};
            const mod = await import(pathToFileURL({json.dumps(str(mod_path))}).href);
            const cli = new mod.MatrixClient();
            if (cli.supportsThreads() !== true) process.exit(2);
            await mod.X3e(cli);
            if (cli.clientOpts.threadSupport !== true || cli.supportsThreads() !== true) process.exit(3);

            // Simulate Thread timelineSet resetLiveTimeline() race:
            // 1. Mount kMe on empty T0 (0 events)
            // 2. resetLiveTimeline() swaps liveTimeline from T0 -> T1 (0 events) & kMe rerenders (N becomes false!)
            // 3. paginateEventTimeline loads 27 events into T1 and emits Room.timelineReset(room, threadTS, true)
            // Verify kMe updates range.end to 27 instead of deadlocking at 0!
            const mkTL = (evs, tsRef) => ({{ getEvents: () => evs, getTimelineSet: () => tsRef }});
            const listeners = new Map();
            const threadTS = {{
              live: null,
              getLiveTimeline() {{ return this.live; }},
              getTimelineForEvent() {{ return this.live; }},
            }};
            const T0 = mkTL([], threadTS);
            threadTS.live = T0;
            const roomTS = {{ getLiveTimeline: () => mkTL([], roomTS), getTimelineForEvent: () => null }};
            const room = {{
              roomId: '!research:pewter.intentiondense.net',
              client: cli,
              getUnfilteredTimelineSet: () => roomTS,
              getLiveTimeline: () => roomTS.getLiveTimeline(),
              getEventReadUpTo: () => null,
              getUsersReadUpTo: () => [],
              findEventById: () => null,
              on(ev, fn) {{ (listeners.get(ev) || listeners.set(ev, []).get(ev)).push(fn); }},
              removeListener() {{}},
              emit(ev, ...args) {{ (listeners.get(ev) || []).forEach(fn => fn(...args)); }},
            }};
            window.__pewterActiveTS = (r) => r === room ? threadTS : null;
            const mounted = mod.mountKMe(room);
            for (const eff of mod.effects) eff();
            if (mounted.Ue.v.range.end !== 0) process.exit(4);

            // Swap T0 -> T1 before events arrive, then rerender so N flips to false!
            const T1_events = [];
            const T1 = mkTL(T1_events, threadTS);
            threadTS.live = T1;
            mounted.rerender();

            // Populate 27 thread messages and emit final TimelineReset
            for (let k = 0; k < 27; k++) T1_events.push({{ getId: () => '$e' + k }});
            room.emit(mod.ot.TimelineReset, room, threadTS, true);
            if (mounted.Ue.v.range.end !== 27 || mounted.Ue.v.linkedTimelines[0] !== T1) {{
              console.error('DEADLOCKED_AT_RANGE', mounted.Ue.v.range);
              process.exit(5);
            }}

            // Also verify live m.annotation reaction inside thread triggers xMe!
            T1_events.push({{ getId: () => '$react1' }});
            const reactEv = {{ isRelation: (rt) => rt === 'm.annotation' }};
            room.emit(mod.ot.Timeline, reactEv, room, false, false, {{ timeline: T1, liveEvent: false }});

            // Verify concurrent "+ New job" burst (text + attached image fired before Event #1's PUT resolves)
            // serializes Event #2 onto Event #1's thread root instead of creating two separate root threads!
            const sentComplete = [];
            let resolveFirstRoot = null;
            cli.sendCompleteEvent = (o) => {{
              sentComplete.push(o);
              if (sentComplete.length === 1) {{
                return new Promise((res) => {{ resolveFirstRoot = res; }});
              }}
              return Promise.resolve({{ event_id: '$reply2' }});
            }};
            let createMode = true;
            let pendingProm = null;
            window.__pewterPendingCreate = (rid, u) => (rid === '!jobs:p' && u === 'm.room.message') ? pendingProm : null;
            window.__pewterSendThreadId = (rid, u, content) => {{
              if (createMode) {{
                content['net.intentiondense.pewter.vm'] = true;
                content.body = '@ligand:ligand cc ' + content.body;
                return null;
              }}
              return '$rootJob1';
            }};
            window.__pewterAfterSend = (rid, tid, u, content, prom) => {{
              if (createMode && !tid && !pendingProm) {{
                pendingProm = prom.then((res) => {{
                  createMode = false;
                  pendingProm = null;
                  return res.event_id;
                }});
              }}
              return prom;
            }};
            const pText = cli.sendEvent('!jobs:p', null, 'm.room.message', {{ msgtype: 'm.text', body: 'recreate this in blender' }});
            const pImg = cli.sendEvent('!jobs:p', null, 'm.room.message', {{ msgtype: 'm.image', body: 'image.png' }});
            resolveFirstRoot({{ event_id: '$rootJob1' }});
            await Promise.all([pText, pImg]);
            if (
              sentComplete.length !== 2 ||
              sentComplete[0].threadId !== null ||
              sentComplete[0].eventObject.content['net.intentiondense.pewter.vm'] !== true ||
              sentComplete[1].threadId !== '$rootJob1' ||
              sentComplete[1].eventObject.content['net.intentiondense.pewter.vm'] !== undefined ||
              sentComplete[1].eventObject.content.body !== 'image.png' ||
              !sentComplete[1].eventObject.content['m.relates_to'] ||
              sentComplete[1].eventObject.content['m.relates_to'].event_id !== '$rootJob1'
            ) {{
              console.error('BURST_CREATE_SPLIT_BUG', JSON.stringify(sentComplete));
              process.exit(6);
            }}

            // Verify Slate wA(editor) resets dangling [0, 2] @mention selection instead of throwing
            // "Cannot find a descendant at path [0,2]" when switching between channel & thread!
            const staleEditor = {{
              children: [{{ type: 'paragraph', children: [{{ text: '' }}] }}],
              selection: {{ anchor: {{ path: [0, 2], offset: 1 }}, focus: {{ path: [0, 2], offset: 1 }} }},
            }};
            mod.wA(staleEditor);
            if (!staleEditor.selection || staleEditor.selection.anchor.path[1] !== 0) {{
              console.error('SLATE_WA_STALE_SELECTION_NOT_RESET', staleEditor.selection);
              process.exit(7);
            }}

            // Verify rPe isolates per-thread message drafts while keeping reply drafts room-scoped!
            window.__pewterDraftKey = (rid) => rid + '::$rootJob1';
            const [draftAtomKey, , replyAtomKey] = mod.rPe('!jobs:p');
            if (draftAtomKey !== 'draft:!jobs:p::$rootJob1' || replyAtomKey !== 'reply:!jobs:p') {{
              console.error('BAD_PER_THREAD_DRAFT_KEY', draftAtomKey, replyAtomKey);
              process.exit(8);
            }}

            // Verify RoomMembers mounts [data-pewter-members-slot] right beneath the "N Members" header!
            const memTree = mod.RoomMembers({{ roomId: '!jobs:p', getJoinedMemberCount: () => 8 }}, () => {{}});
            const memKids = (memTree && memTree.p && memTree.p.children) || [];
            const memSlot = memKids.find((x) => x && x.p && x.p['data-pewter-members-slot'] === '!jobs:p');
            if (!memSlot) {{
              console.error('MISSING_MEMBERS_CREW_SLOT', JSON.stringify(memTree));
              process.exit(9);
            }}
            console.log('BUNDLE_PATCH_RACE_TEST_OK', mounted.Ue.v.range);
            """
            r = subprocess.run(["node", "--input-type=module", "-e", runner], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("BUNDLE_PATCH_RACE_TEST_OK", r.stdout)

    def test_thread_refresh_dedupe_and_node20_navigator_guard(self):
        script_path = Path(__file__).with_name("pewter-init.js")
        runner = f"""
        const fs = require('node:fs');
        // Node 20 omits global navigator; Node 21+ defines a read-only getter — delete/shadow it to verify guard.
        try {{ Object.defineProperty(globalThis, 'navigator', {{ value: undefined, configurable: true }}); }} catch (_e) {{}}
        global.window = global;
        window.location = {{
          origin: 'https://pewter.intentiondense.net',
          host: 'pewter.intentiondense.net',
          pathname: '/home/%23jobs%3Apewter.intentiondense.net/',
        }};
        const store = new Map([
          ['cinny_access_token', 'tok_dedupe'],
          ['cinny_user_id', '@mica:pewter.intentiondense.net'],
          ['cinny_hs_base_url', 'https://pewter.intentiondense.net'],
        ]);
        window.localStorage = {{
          get length() {{ return store.size; }},
          key: (i) => Array.from(store.keys())[i],
          getItem: (k) => (store.has(k) ? store.get(k) : null),
          setItem: (k, v) => store.set(k, String(v)),
          removeItem: (k) => store.delete(k),
        }};
        window.addEventListener = () => {{}};
        window.getComputedStyle = () => ({{ display: 'flex', flexDirection: 'column' }});
        window.MutationObserver = class {{ observe() {{}} }};
        const mkEl = (tag) => ({{
          nodeType: 1, tagName: tag.toUpperCase(), style: {{}}, attributes: {{}}, children: [],
          classList: {{ add() {{}}, remove() {{}}, contains() {{ return false; }} }},
          setAttribute(k, v) {{ this.attributes[k] = String(v); }},
          getAttribute(k) {{ return this.attributes[k] || null; }},
          appendChild(c) {{ this.children.push(c); return c; }},
          removeChild() {{}},
          querySelector() {{ return null; }},
          querySelectorAll() {{ return []; }},
          addEventListener() {{}},
        }});
        global.document = {{
          title: 'Cinny',
          readyState: 'complete',
          head: mkEl('head'),
          body: mkEl('body'),
          documentElement: mkEl('html'),
          createElement: mkEl,
          createTextNode: (t) => ({{ nodeType: 3, nodeValue: String(t) }}),
          getElementById: () => null,
          querySelector: () => null,
          querySelectorAll: () => [],
          addEventListener: () => {{}},
        }};

        let threadsCalls = 0;
        let syncSeq = 0;
        const pendingThreads = [];
        window.fetch = async (url) => {{
          if (url.includes('/_pewter/dictate/events')) return new Promise(() => {{}});
          if (url.includes('/_matrix/client/v3/sync')) {{
            syncSeq += 1;
            const n = syncSeq;
            const payload = {{
              rooms: {{
                join: {{
                  '!jobs:p': {{
                    timeline: {{
                      events: [{{
                        event_id: '$rep' + n,
                        type: 'm.room.message',
                        sender: '@weft:pewter.intentiondense.net',
                        origin_server_ts: 5000 + n,
                        content: {{
                          msgtype: 'm.text',
                          body: 'reply ' + n,
                          'm.relates_to': {{ rel_type: 'm.thread', event_id: '$root1' }},
                        }},
                      }}],
                    }},
                  }},
                }},
              }},
            }};
            return {{
              ok: true,
              status: 200,
              json: async () => payload,
              clone: () => ({{ json: async () => payload }}),
            }};
          }}
          if (url.includes('/directory/room/')) {{
            return {{ ok: true, status: 200, json: async () => ({{ room_id: '!jobs:p' }}) }};
          }}
          if (url.includes('/threads')) {{
            threadsCalls += 1;
            const callNo = threadsCalls;
            return new Promise((resolve) => {{
              pendingThreads.push(() => resolve({{
                ok: true, status: 200,
                json: async () => ({{
                  chunk: [{{
                    event_id: '$root1',
                    sender: '@mica:pewter.intentiondense.net',
                    origin_server_ts: 1000 * callNo,
                    type: 'm.room.message',
                    content: {{ msgtype: 'm.text', body: 'rev-' + callNo }},
                  }}],
                }}),
              }}));
            }});
          }}
          return {{ ok: true, status: 200, json: async () => ({{ pinned: [] }}) }};
        }};

        eval(fs.readFileSync({json.dumps(str(script_path))}, 'utf8'));

        (async () => {{
          await new Promise((r) => setTimeout(r, 25));
          while (pendingThreads.length) pendingThreads.shift()();
          await new Promise((r) => setTimeout(r, 25));
          const beforeCalls = threadsCalls;

          // Fire 4 rapid /sync responses while the 1st /threads fetch stays mid-flight:
          await Promise.all([
            window.fetch('https://pewter.intentiondense.net/_matrix/client/v3/sync'),
            window.fetch('https://pewter.intentiondense.net/_matrix/client/v3/sync'),
            window.fetch('https://pewter.intentiondense.net/_matrix/client/v3/sync'),
            window.fetch('https://pewter.intentiondense.net/_matrix/client/v3/sync'),
          ]);
          await new Promise((r) => setTimeout(r, 25));
          if (threadsCalls - beforeCalls !== 1) {{
            console.error('EXPECTED_1_INFLIGHT_FETCH', threadsCalls - beforeCalls);
            process.exit(2);
          }}
          // Resolve the 1st /threads fetch; exactly 1 trailing refresh must fire for the 3 queued sync ticks!
          pendingThreads.shift()();
          await new Promise((r) => setTimeout(r, 25));
          if (threadsCalls - beforeCalls !== 2) {{
            console.error('EXPECTED_EXACTLY_1_FOLLOWUP_FETCH', threadsCalls - beforeCalls);
            process.exit(3);
          }}
          pendingThreads.shift()();
          await new Promise((r) => setTimeout(r, 25));
          if (threadsCalls - beforeCalls !== 2) {{
            console.error('UNEXPECTED_EXTRA_FETCH', threadsCalls - beforeCalls);
            process.exit(4);
          }}
          console.log('DEDUPE_AND_NAVIGATOR_GUARD_OK');
        }})().catch((e) => {{ console.error(e); process.exit(1); }});
        """
        r = subprocess.run(["node", "-e", runner], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DEDUPE_AND_NAVIGATOR_GUARD_OK", r.stdout)



if __name__ == "__main__":
    unittest.main()
