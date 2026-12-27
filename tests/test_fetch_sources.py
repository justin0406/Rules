import io
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402
import fetch_sources as fs  # noqa: E402

STUB_CURL = r"""#!/usr/bin/env bash
set -u
out=""; url=""; ORIG="$*"
while [ $# -gt 0 ]; do
  case "$1" in
    -o|--output) out="$2"; shift 2 ;;
    --proto|--proto-redir|--max-redirs|--max-filesize|--connect-timeout|--max-time|--retry|--retry-delay|--retry-max-time|-H|--header)
      shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
printf '%s\n' "$ORIG" >> "$STUB_LOG"
name="${url##*/}"
is_in() { local n="$1"; shift; local x; for x in "$@"; do [ "$x" = "$n" ] && return 0; done; return 1; }
read -r -a fails <<< "${STUB_FAIL_URLS:-}"
if is_in "$name" ${fails[@]+"${fails[@]}"}; then exit 22; fi
read -r -a htmls <<< "${STUB_HTML_URLS:-}"
if is_in "$name" ${htmls[@]+"${htmls[@]}"}; then
  marker="$STUB_STATE/html-$name"
  if [ ! -e "$marker" ]; then
    : > "$marker"
    printf '<!DOCTYPE html><html>challenge</html>\n' > "$out"
    exit 0
  fi
fi
if [ -f "$STUB_FILES/$name" ]; then
  cp "$STUB_FILES/$name" "$out"
  exit 0
fi
exit 22
"""


class SourcesConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def load(self, text):
        helpers.write(self.root / "sources/sources.yaml", text)
        return fs.load_sources(self.root)

    def test_real_sources_yaml_is_valid_and_covers_manifest_exactly(self):
        upstreams, sets = fs.load_sources(helpers.REPO_ROOT)
        remote = [(s, e) for s, es in sets.items() for e in es if e["url"]]
        local = [(s, e) for s, es in sets.items() for e in es if e["local"]]
        self.assertEqual(len(remote), 28)
        self.assertEqual(len(local), 4)
        manifest_rows = (helpers.REPO_ROOT / ".github/upstream-cache/manifest.tsv").read_text(
            encoding="utf-8").splitlines()
        manifest_urls = {ln.split("\t")[1] for ln in manifest_rows}
        self.assertEqual({e["url"] for _, e in remote}, manifest_urls)
        for _, e in remote:
            slug = fs.slug_for(e["url"])
            self.assertIn(slug, {ln.split("\t")[0] for ln in manifest_rows}, e["url"])
            self.assertTrue((helpers.REPO_ROOT / ".github/upstream-cache" / f"{slug}.txt").is_file(),
                            f"missing snapshot for {e['url']}")
        # 与旧 license_for() 逐条一致（保证产物头部逐字节不变）
        def old_license_for(url):
            if "ruleset.skk.moe" in url:
                return "AGPL-3.0 (SukkaW/Surge；ip/china_ip.conf 为 CC BY-SA 2.0)"
            if "Loyalsoldier" in url:
                return "GPL-3.0"
            if "ACL4SSR" in url:
                return "CC BY-SA 4.0"
            if "Elysian-Realme" in url:
                return "MIT"
            if "fmz200" in url:
                return "GPL-3.0"
            if "EAlyce" in url:
                return "MIT"
            return "未声明"
        for _, e in remote:
            self.assertEqual(e["license"], old_license_for(e["url"]), e["url"])
        for _, e in local:
            self.assertEqual(e["license"], "本仓库 (AGPL-3.0)")

    def test_rejects_duplicate_url(self):
        with self.assertRaises(fs.SourcesError) as cm:
            self.load("""schema: 1
upstreams:
  u: {name: U, license: MIT}
sets:
  A:
    - {url: "https://example.test/a.list", upstream: u}
  B:
    - {url: "https://example.test/a.list", upstream: u}
""")
        self.assertIn("重复登记", str(cm.exception))

    def test_rejects_unknown_upstream_and_bad_entries(self):
        cases = [
            ("""schema: 1
upstreams:
  u: {name: U, license: MIT}
sets:
  A:
    - {url: "https://example.test/a.list", upstream: nope}
""", "未定义 upstream"),
            ("""schema: 1
upstreams:
  u: {name: U, license: MIT}
sets:
  A:
    - {url: "http://example.test/a.list", upstream: u}
""", "https"),
            ("""schema: 1
upstreams:
  u: {name: U, license: MIT}
sets:
  A:
    - {url: "https://example.test/a.list", local: "sources/a.list", upstream: u}
""", "只能有 url 或 local"),
            ("""schema: 1
upstreams:
  u: {name: U, license: MIT}
sets:
  A:
    - {local: "../a.list", upstream: u}
""", "相对路径"),
            ("""schema: 2
upstreams:
  u: {name: U, license: MIT}
sets:
  A:
    - {url: "https://example.test/a.list", upstream: u}
""", "schema"),
            ("""schema: 1
upstreams:
  u: {name: U}
sets:
  A:
    - {url: "https://example.test/a.list", upstream: u}
""", "license"),
        ]
        for text, needle in cases:
            with self.assertRaises(fs.SourcesError) as cm:
                self.load(text)
            self.assertIn(needle, str(cm.exception), text)

    def test_slug_for_matches_existing_snapshots(self):
        self.assertEqual(fs.slug_for("https://ruleset.skk.moe/List/ip/china_ip.conf"),
                         "china_ip-be263250")
        self.assertEqual(fs.slug_for(
            "https://raw.githubusercontent.com/fmz200/wool_scripts/main/Loon/rule/AI.list"),
            "AI-5dfa9c6e")
        # 查询串/片段去掉；空 basename 回退 source
        self.assertEqual(fs.slug_for("https://example.test/a.conf?x=1#frag"),
                         "a-" + fs.sha8("https://example.test/a.conf?x=1#frag"))
        self.assertTrue(fs.slug_for("https://example.test/").startswith("source-"))


class PlausibleTest(unittest.TestCase):
    def test_plausible_rules(self):
        good = b"DOMAIN,a.com\nDOMAIN,b.com\nDOMAIN,c.com\n"
        self.assertTrue(fs.plausible(good))
        self.assertFalse(fs.plausible(b""))
        self.assertFalse(fs.plausible(b"DOMAIN,a.com\nDOMAIN,b.com\n"))
        self.assertFalse(fs.plausible(b"<!DOCTYPE html><html>challenge</html>\n1\n2\n3\n"))
        self.assertFalse(fs.plausible(b'{"error": "rate limited"}\n'))
        self.assertFalse(fs.plausible(b"true\n"))
        self.assertFalse(fs.plausible(b'{"a":1}\n{"b":2}\n'))

    def test_check_response_truncation_guard(self):
        old = b"".join(b"DOMAIN,d%d.com\n" % i for i in range(10))
        good = b"".join(b"DOMAIN,d%d.com\n" % i for i in range(9))  # 90% -> pass
        short = b"".join(b"DOMAIN,d%d.com\n" % i for i in range(8))  # 80% -> truncated
        self.assertEqual(fs.check_response(b"DOMAIN,x\n1\n", old, 90), "响应不是规则集")
        self.assertEqual(fs.check_response(good, old, 90), "")
        self.assertEqual(fs.check_response(short, old, 90), "响应疑似截断")
        self.assertEqual(fs.check_response(short, None, 90), "")
        self.assertEqual(fs.check_response(short, old, 70), "")


class FetchRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        self.work = base / "tmp" / "dl"
        self.files = base / "files"
        self.state = base / "state"
        self.bin = base / "bin"
        self.log = base / "curl.log"
        for d in (self.files, self.state, self.bin):
            d.mkdir(parents=True)
        helpers.write(self.repo / "sources/A.list", "DOMAIN,local.test\n")
        helpers.write(self.repo / "sources/sources.yaml", """schema: 1
upstreams:
  up: {name: Up, license: MIT}
  local: {name: 本仓库, license: "本仓库 (AGPL-3.0)", readme: false}
sets:
  A:
    - url: https://example.test/a.list
      upstream: up
    - url: https://example.test/b.list
      upstream: up
    - local: sources/A.list
      upstream: local
""")
        self.tool = self.bin / "curl"
        helpers.write(self.tool, STUB_CURL)
        self.tool.chmod(self.tool.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.cache = self.repo / ".github/upstream-cache"
        self.cache.mkdir(parents=True)
        self.url_a = "https://example.test/a.list"
        self.url_b = "https://example.test/b.list"
        self.slug_a = fs.slug_for(self.url_a)
        self.slug_b = fs.slug_for(self.url_b)
        helpers.write(self.files / "a.list", "DOMAIN,a.test\nDOMAIN,a2.test\nDOMAIN,a3.test\n")
        helpers.write(self.files / "b.list", "DOMAIN,b.test\nDOMAIN,b2.test\nDOMAIN,b3.test\n")
        self.env = {
            "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
            "STUB_FILES": str(self.files),
            "STUB_STATE": str(self.state),
            "STUB_LOG": str(self.log),
            "SNAPSHOT_MIN_RATIO": "90",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def run_fetch(self, extra_env=None):
        env = dict(self.env)
        env.update(extra_env or {})
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(fs.time, "sleep", lambda s: None):
            if "STUB_FAIL_URLS" not in env:
                os.environ.pop("STUB_FAIL_URLS", None)
            if "STUB_HTML_URLS" not in env:
                os.environ.pop("STUB_HTML_URLS", None)
            with redirect_stdout(buf):
                rc = fs.run(self.repo, self.work)
        return rc, buf.getvalue()

    def read_manifest(self):
        return (self.cache / "manifest.tsv").read_text(encoding="utf-8").splitlines()

    def test_initial_fetch_and_headers_and_backup_orphan_cleanup(self):
        helpers.write(self.cache / "stale-deadbeef.txt", "orphan\n")
        rc, _ = self.run_fetch()
        self.assertEqual(rc, 0)
        rows = self.read_manifest()
        self.assertEqual([r.split("\t")[0] for r in rows], sorted([self.slug_a, self.slug_b]))
        self.assertTrue(all(r.split("\t")[3] == "ok" for r in rows))
        self.assertFalse((self.cache / "stale-deadbeef.txt").exists())
        expected = ("DOMAIN,a.test\nDOMAIN,a2.test\nDOMAIN,a3.test\n\n"
                    "DOMAIN,b.test\nDOMAIN,b2.test\nDOMAIN,b3.test\n\n"
                    "DOMAIN,local.test\n\n")
        self.assertEqual((self.repo / "Ruleset/A.list").read_text(encoding="utf-8"), expected)
        meta = (self.work / "A.meta").read_text(encoding="utf-8")
        self.assertEqual(meta, f"{self.url_a}\tMIT\n{self.url_b}\tMIT\n"
                               "local:sources/A.list\t本仓库 (AGPL-3.0)\n")
        self.assertEqual((self.work / "degraded.md").read_text(encoding="utf-8"), "")
        self.assertEqual((self.work / "degraded.tsv").read_text(encoding="utf-8"), "")

    def test_unchanged_keeps_timestamp_changed_updates_snapshot(self):
        old_ts = "2026-01-01T00:00:00Z"
        helpers.write(self.cache / f"{self.slug_a}.txt",
                      "DOMAIN,a.test\nDOMAIN,a2.test\nDOMAIN,a3.test\n")
        helpers.write(self.cache / f"{self.slug_b}.txt",
                      "DOMAIN,old.test\nDOMAIN,old2.test\nDOMAIN,old3.test\n")
        helpers.write(self.cache / "manifest.tsv",
                      f"{self.slug_a}\t{self.url_a}\t{old_ts}\tok\n"
                      f"{self.slug_b}\t{self.url_b}\t{old_ts}\tok\n")
        rc, _ = self.run_fetch()
        self.assertEqual(rc, 0)
        rows = {r.split("\t")[0]: r.split("\t") for r in self.read_manifest()}
        self.assertEqual(rows[self.slug_a][2], old_ts)  # 内容未变保留旧时间戳
        self.assertEqual(rows[self.slug_a][3], "ok")
        self.assertNotEqual(rows[self.slug_b][2], old_ts)  # 内容变化写当前时间
        self.assertEqual((self.cache / f"{self.slug_b}.txt").read_text(encoding="utf-8"),
                         "DOMAIN,b.test\nDOMAIN,b2.test\nDOMAIN,b3.test\n")

    def test_download_failure_degrades_to_snapshot(self):
        old_ts = "2026-01-01T00:00:00Z"
        snap_a = "DOMAIN,a.test\nDOMAIN,a2.test\nDOMAIN,a3.test\n"
        snap_b = "DOMAIN,old.test\nDOMAIN,old2.test\nDOMAIN,old3.test\n"
        helpers.write(self.cache / f"{self.slug_a}.txt", snap_a)
        helpers.write(self.cache / f"{self.slug_b}.txt", snap_b)
        helpers.write(self.cache / "manifest.tsv",
                      f"{self.slug_a}\t{self.url_a}\t{old_ts}\tok\n"
                      f"{self.slug_b}\t{self.url_b}\t{old_ts}\tok\n")
        rc, _ = self.run_fetch({"STUB_FAIL_URLS": "b.list"})
        self.assertEqual(rc, 0)
        rows = {r.split("\t")[0]: r.split("\t") for r in self.read_manifest()}
        self.assertEqual(rows[self.slug_b][3], "下载失败")
        self.assertEqual(rows[self.slug_b][2], old_ts)
        self.assertEqual((self.cache / f"{self.slug_b}.txt").read_text(encoding="utf-8"), snap_b)
        degraded = (self.work / "degraded.md").read_text(encoding="utf-8")
        self.assertIn(f"- `{self.url_b}` — 下载失败，快照时间 {old_ts}", degraded)
        self.assertIn(f"{self.slug_b}\t{self.url_b}\t{old_ts}\t下载失败",
                      (self.work / "degraded.tsv").read_text(encoding="utf-8"))
        self.assertIn(snap_b + "\n", (self.repo / "Ruleset/A.list").read_text(encoding="utf-8"))

    def test_failure_without_snapshot_fails_build(self):
        old_ts = "2026-01-01T00:00:00Z"
        snap_a = "DOMAIN,a.test\nDOMAIN,a2.test\nDOMAIN,a3.test\n"
        helpers.write(self.cache / f"{self.slug_a}.txt", snap_a)
        helpers.write(self.cache / "manifest.tsv", f"{self.slug_a}\t{self.url_a}\t{old_ts}\tok\n")
        rc, text = self.run_fetch({"STUB_FAIL_URLS": "b.list"})
        self.assertEqual(rc, 1)
        self.assertIn("上游不可用且没有可沿用的历史快照", text)
        self.assertIn("1 个上游源不可用且没有可沿用的历史快照，构建失败", text)
        self.assertEqual((self.cache / "manifest.tsv").read_text(encoding="utf-8"),
                         f"{self.slug_a}\t{self.url_a}\t{old_ts}\tok\n")

    def test_html_challenge_retried_once_with_no_cache(self):
        rc, _ = self.run_fetch({"STUB_HTML_URLS": "a.list"})
        self.assertEqual(rc, 0)
        log_calls = [ln for ln in self.log.read_text(encoding="utf-8").splitlines() if "a.list" in ln]
        self.assertEqual(len(log_calls), 2, log_calls)
        self.assertIn("Cache-Control: no-cache", log_calls[1])
        self.assertIn("--retry 1", log_calls[1])
        self.assertIn("--retry 3", log_calls[0])
        row = {r.split("\t")[0]: r.split("\t") for r in self.read_manifest()}[self.slug_a]
        self.assertEqual(row[3], "ok")
        self.assertEqual((self.cache / f"{self.slug_a}.txt").read_text(encoding="utf-8"),
                         "DOMAIN,a.test\nDOMAIN,a2.test\nDOMAIN,a3.test\n")

    def test_html_challenge_persistent_without_snapshot_fails(self):
        # 第二次仍返回 HTML：marker 已存在会返回正常文件，因此这里让 STUB_FILES 缺 a.list
        (self.files / "a.list").unlink()
        rc, _ = self.run_fetch({"STUB_HTML_URLS": "a.list"})
        self.assertEqual(rc, 1)
        rows = self.read_manifest() if (self.cache / "manifest.tsv").exists() else []
        self.assertEqual(rows, [])  # 失败时未重建 manifest

    def test_truncated_response_degrades_and_keeps_snapshot(self):
        old_ts = "2026-01-01T00:00:00Z"
        old_lines = "".join(f"DOMAIN,old{i}.test\n" for i in range(10))
        helpers.write(self.cache / f"{self.slug_a}.txt", old_lines)
        helpers.write(self.cache / f"{self.slug_b}.txt",
                      "DOMAIN,b.test\nDOMAIN,b2.test\nDOMAIN,b3.test\n")
        helpers.write(self.cache / "manifest.tsv",
                      f"{self.slug_a}\t{self.url_a}\t{old_ts}\tok\n"
                      f"{self.slug_b}\t{self.url_b}\t{old_ts}\tok\n")
        # a.list 只有 3 行（30% < 90%），plausible 但触发截断护栏；b.list 内容未变
        rc, _ = self.run_fetch()
        self.assertEqual(rc, 0)
        rows = {r.split("\t")[0]: r.split("\t") for r in self.read_manifest()}
        self.assertEqual(rows[self.slug_a][3], "响应疑似截断")
        self.assertEqual(rows[self.slug_a][2], old_ts)
        self.assertEqual(rows[self.slug_b][3], "ok")
        self.assertEqual((self.cache / f"{self.slug_a}.txt").read_text(encoding="utf-8"),
                         old_lines)
        calls = [ln for ln in self.log.read_text(encoding="utf-8").splitlines() if "a.list" in ln]
        self.assertEqual(len(calls), 2)
        self.assertIn("Cache-Control: no-cache", calls[1])
        self.assertIn("响应疑似截断", (self.work / "degraded.md").read_text(encoding="utf-8"))

    def test_duplicate_or_missing_local_source_rejected(self):
        helpers.write(self.repo / "sources/sources.yaml", """schema: 1
upstreams:
  local: {name: 本仓库, license: "本仓库 (AGPL-3.0)", readme: false}
sets:
  A:
    - local: sources/missing.list
      upstream: local
""")
        rc, _ = self.run_fetch()
        self.assertEqual(rc, 1)

    def test_max_parallel_constant(self):
        self.assertEqual(fs.MAX_PARALLEL, 8)


if __name__ == "__main__":
    unittest.main()
