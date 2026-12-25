from __future__ import annotations

import json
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
        self.assertIn("syncSwSession", init_js)
        self.assertIn("mountPewterVoiceButton", init_js)
        self.assertIn("/_pewter/transcribe", init_js)

        nginx_nix = (WEB_DIR / "nginx.nix").read_text(encoding="utf-8")
        self.assertIn('^~ /_pewter/transcribe', nginx_nix)


if __name__ == "__main__":
    unittest.main()
