import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402
import build_platforms as bp  # noqa: E402
import gen_singbox  # noqa: E402
import lint_artifacts as lint  # noqa: E402
import rulecommon  # noqa: E402


class RuleCommonTest(unittest.TestCase):
    def test_glob2regex(self):
        self.assertEqual(rulecommon.glob2regex("*.example.com"), r"^.*\.example\.com$")
        self.assertEqual(rulecommon.glob2regex("a?b[1]{2}+(x)"), r"^a.b\[1\]\{2\}\+\(x\)$")
        self.assertEqual(rulecommon.glob2regex("a.b^c$d|e"), r"^a\.b\^c\$d\|e$")

    def test_gen_singbox_reuses_shared_glob2regex_and_dedupe(self):
        self.assertIs(gen_singbox.glob2regex, rulecommon.glob2regex)
        self.assertIs(gen_singbox.dedupe_preserve_order, rulecommon.dedupe_preserve_order)

    def test_split_join_lines(self):
        self.assertEqual(rulecommon.split_lines(""), [])
        self.assertEqual(rulecommon.split_lines("a\nb\n"), ["a", "b"])
        self.assertEqual(rulecommon.split_lines("a\nb"), ["a", "b"])
        self.assertEqual(rulecommon.split_lines("a\n\n"), ["a", ""])
        self.assertEqual(rulecommon.join_lines([]), "")
        self.assertEqual(rulecommon.join_lines(["a", "b"]), "a\nb\n")

    def test_render_header_bytes(self):
        meta = [("https://a/x", "MIT"),
                ("https://b/y", "AGPL-3.0"), ("https://c/z", "MIT")]
        body = "DOMAIN,a.com\nIP-CIDR,1.1.1.0/24,no-resolve\n"
        got = rulecommon.render_header("AI", body, meta, is_yaml=False)
        expected = ("# 规则名称: AI\n# 规则统计: 2\n"
                    "# 许可: AGPL-3.0/MIT\n# 来源:\n"
                    "#   - https://a/x (MIT)\n"
                    "#   - https://b/y (AGPL-3.0)\n"
                    "#   - https://c/z (MIT)\n\n" + body)
        self.assertEqual(got, expected)

    def test_render_header_yaml_count_and_empty_meta(self):
        body = "domain_set:\n  - 'a.com'\n  - 'b.com'\n"
        got = rulecommon.render_header("AI", body, [], is_yaml=True)
        self.assertEqual(got, "# 规则名称: AI\n# 规则统计: 2\n# 许可: 未声明\n\n" + body)

    def test_parse_meta(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "A.meta"
            helpers.write(p, "https://a/x\tMIT\nlocal:sources/A.list\t本仓库 (AGPL-3.0)\n")
            self.assertEqual(rulecommon.parse_meta(p), [
                ("https://a/x", "MIT"), ("local:sources/A.list", "本仓库 (AGPL-3.0)")])
            self.assertEqual(rulecommon.parse_meta(Path(d) / "missing.meta"), [])


class NormalizeTest(unittest.TestCase):
    def norm(self, raw, dropped=None):
        dropped = dropped if dropped is not None else {}
        import collections
        counter = collections.Counter(dropped)
        out = bp.normalize_line(raw, counter)
        dropped.clear()
        dropped.update(counter)
        return out

    def test_comments_blank_and_filters(self):
        self.assertIsNone(self.norm(""))
        self.assertIsNone(self.norm("   \t "))
        self.assertIsNone(self.norm("# comment"))
        self.assertIsNone(self.norm("; comment"))
        self.assertIsNone(self.norm("  # indented comment"))
        self.assertIsNone(self.norm("DOMAIN,ad.12306.cn"))
        self.assertIsNone(self.norm("DOMAIN,ruleset.skk.moe"))
        self.assertEqual(self.norm("DOMAIN,a.com // inline"), "DOMAIN,a.com")
        self.assertIsNone(self.norm(" // only comment"))

    def test_type_inference(self):
        self.assertEqual(self.norm(".example.com"), "DOMAIN-SUFFIX,example.com")
        self.assertEqual(self.norm("1.2.3.0/24"), "IP-CIDR,1.2.3.0/24")
        self.assertEqual(self.norm("2001:db8::/32"), "IP-CIDR6,2001:db8::/32")
        self.assertEqual(self.norm("foo.example.com"), "DOMAIN,foo.example.com")
        self.assertEqual(self.norm("DOMAIN, a.com"), "DOMAIN,a.com")

    def test_option_sanitize_and_dropped(self):
        dropped = {}
        self.assertEqual(self.norm("DOMAIN,a.com,extended-matching", dropped),
                         "DOMAIN,a.com,extended-matching")
        self.assertEqual(dropped, {})
        self.assertEqual(self.norm("DOMAIN,a.com,extended-matching,src-ip", dropped),
                         "DOMAIN,a.com,extended-matching")
        self.assertEqual(dropped, {"src-ip": 1})
        dropped = {}
        self.assertEqual(self.norm("IP-CIDR,1.1.1.0/24,no-resolve,dns-failed", dropped),
                         "IP-CIDR,1.1.1.0/24,no-resolve")
        self.assertEqual(dropped, {"dns-failed": 1})
        # 选项类型不匹配时丢弃
        dropped = {}
        self.assertEqual(self.norm("DOMAIN,a.com,no-resolve", dropped), "DOMAIN,a.com")
        self.assertEqual(dropped, {})
        self.assertEqual(self.norm("USER-AGENT,foo,extended-matching", {}), "USER-AGENT,foo,extended-matching")

    def test_logic_rules_kept_verbatim(self):
        line = "AND,((DOMAIN,a.com),(PROTOCOL,UDP)),no-resolve"
        self.assertEqual(self.norm(line), line)

    def test_f07_user_agent_and_url_regex_with_commas_preserved(self):
        dropped = {}
        ua = "USER-AGENT,Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X),Version/17.0 Mobile/15E148"
        self.assertEqual(self.norm(ua, dropped), ua)
        self.assertEqual(dropped, {})
        regex = r"URL-REGEX,https://example\.com/[a-z]{1,3}(,foo)?"
        self.assertEqual(self.norm(regex, dropped), regex)
        self.assertEqual(dropped, {})
        # 分隔符后的空格被收拾，值内部的「, 」保留
        self.assertEqual(self.norm("USER-AGENT, Foo, Bar"), "USER-AGENT,Foo, Bar")

    def test_normalize_rules_sort_dedupe_and_summary(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rules = root / "Ruleset"
            work = root / "work"
            helpers.write(rules / "AI.list", "\n".join([
                "# comment",
                "DOMAIN,b.com",
                "DOMAIN,A.com",
                "DOMAIN,a.com",          # 与 DOMAIN,A.com 仅大小写不同 -> 去重
                "IP-CIDR,1.1.1.0/24,no-resolve,dns-failed",
                "USER-AGENT,Zeta Agent,Beta",
                "USER-AGENT,Alpha Agent,Beta",
                "AND,((DOMAIN,a.com),(PROTOCOL,UDP))",
                "DEST-PORT,443",
                "GEOIP,CN",
                "PROCESS-NAME,curl",
                "IP-ASN,13335",
                "DOMAIN-WILDCARD,*.wild.com",
                "DOMAIN-KEYWORD,keyword",
                ".suffix.com",
                "DOMAIN-SUFFIX,suffix2.com",
            ]) + "\n")
            summary = root / "summary.md"
            helpers.write(summary, "OLD\n")
            dropped = bp.normalize_rules(rules, work, str(summary))
            self.assertEqual(dropped, {"dns-failed": 1})
            out = (rules / "AI.list").read_text(encoding="utf-8").splitlines()
            self.assertEqual(out, [
                "DOMAIN,A.com",
                "DOMAIN,b.com",
                "DOMAIN-SUFFIX,suffix.com",
                "DOMAIN-SUFFIX,suffix2.com",
                "DOMAIN-KEYWORD,keyword",
                "DOMAIN-WILDCARD,*.wild.com",
                "IP-CIDR,1.1.1.0/24,no-resolve",
                "IP-ASN,13335",
                "PROCESS-NAME,curl",
                "USER-AGENT,Alpha Agent,Beta",
                "USER-AGENT,Zeta Agent,Beta",
                "GEOIP,CN",
                "AND,((DOMAIN,a.com),(PROTOCOL,UDP))",
                "DEST-PORT,443",
            ])
            self.assertEqual((work / "dropped.tsv").read_text(encoding="utf-8"), "dns-failed\t1\n")
            summary_text = summary.read_text(encoding="utf-8")
            self.assertTrue(summary_text.startswith("OLD\n### 被丢弃的规则选项\n"))
            self.assertIn("| `dns-failed` | 1 |", summary_text)


class ConvertersTest(unittest.TestCase):
    def test_mihomo(self):
        lines = [
            "DOMAIN,a.com,extended-matching",
            "DOMAIN,a.com",
            "DOMAIN,a.com,extended-matching",
            "USER-AGENT,Mozilla/5.0,Version/17",
            "URL-REGEX,^https://x$",
            "DOMAIN-WILDCARD,*.foo?.com",
            "DOMAIN-WILDCARD,*.bar.com",
            "IP-CIDR,1.1.1.0/24,no-resolve",
        ]
        self.assertEqual(bp.convert_mihomo(lines), [
            "DOMAIN,a.com",
            r"DOMAIN-REGEX,^.*\.foo.\.com$",
            "DOMAIN-WILDCARD,*.bar.com",
            "IP-CIDR,1.1.1.0/24,no-resolve",
        ])

    def test_loon(self):
        lines = ["DOMAIN,a.com,extended-matching", "DOMAIN,a.com", "IP-CIDR,1.1.1.0/24,no-resolve"]
        self.assertEqual(bp.convert_loon(lines),
                         ["DOMAIN,a.com", "IP-CIDR,1.1.1.0/24,no-resolve"])

    def test_qx_mapping_drop_dedupe(self):
        lines = [
            "DOMAIN,a.com",
            "DOMAIN,a.com,extended-matching",
            "DOMAIN-SUFFIX,b.com",
            "DOMAIN-KEYWORD,kw",
            "DOMAIN-WILDCARD,*.w.com",
            "IP-CIDR,1.1.1.0/24,no-resolve",
            "IP-CIDR6,2001:db8::/32,no-resolve",
            "IP-ASN,13335",
            "GEOIP,CN",
            "PROCESS-NAME,curl",
            "AND,((DOMAIN,a.com),(PORT,443))",
            "OR,((DOMAIN,a.com),(DOMAIN,b.com))",
            "NOT,((DOMAIN,a.com))",
            "DEST-PORT,443",
            "URL-REGEX,^https://x$",
        ]
        self.assertEqual(bp.convert_qx(lines, "AI"), [
            "HOST,a.com,AI",
            "HOST-SUFFIX,b.com,AI",
            "HOST-KEYWORD,kw,AI",
            "HOST-WILDCARD,*.w.com,AI",
            "IP-CIDR,1.1.1.0/24,AI",
            "IP6-CIDR,2001:db8::/32,AI",
            "IP-ASN,13335,AI",
            "GEOIP,CN,AI",
        ])

    def test_qx_f07_user_agent_with_commas_full_value(self):
        ua = "USER-AGENT,Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X),Version/17.0 Mobile/15E148"
        out = bp.convert_qx([ua, "USER-AGENT,AppleNews*"], "AppleCN")
        self.assertEqual(out, [
            "USER-AGENT,Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X),Version/17.0 Mobile/15E148,AppleCN",
            "USER-AGENT,AppleNews*,AppleCN",
        ])
        self.assertEqual(bp.convert_qx(["USER-AGENT,foo, bar"], "AI"), ["USER-AGENT,foo, bar,AI"])

    def test_egern_mapping_order_escape_and_no_resolve(self):
        lines = [
            "PROCESS-NAME,curl",
            "AND,((DOMAIN,a.com),(PORT,443))",
            "OR,((DOMAIN,a.com),(DOMAIN,b.com))",
            "NOT,((DOMAIN,a.com))",
            "IP-CIDR,1.1.1.0/24,no-resolve",
            "IP-CIDR,1.1.1.0/24,no-resolve",      # 去重
            "DOMAIN,a.com,extended-matching",
            "DOMAIN,a.com",
            "DOMAIN-KEYWORD,kw",
            "DOMAIN-WILDCARD,*.ok.com",
            "DOMAIN-WILDCARD,*.q?.com",
            "IP-CIDR6,2001:db8::/32",
            "IP-ASN,13335",
            "GEOIP,CN",
            "DEST-PORT,443",
            "DOMAIN-REGEX,not-mapped",
        ]
        out = bp.convert_egern(lines)
        expected = "\n".join([
            "no_resolve: true",
            "domain_set:",
            "  - 'a.com'",
            "domain_keyword_set:",
            "  - 'kw'",
            "domain_wildcard_set:",
            "  - '*.ok.com'",
            "ip_cidr_set:",
            "  - '1.1.1.0/24'",
            "ip_cidr6_set:",
            "  - '2001:db8::/32'",
            "asn_set:",
            "  - '13335'",
            "geoip_set:",
            "  - 'CN'",
            "dest_port_set:",
            "  - '443'",
            "domain_regex_set:",
            r"  - '^.*\.q.\.com$'",
        ]) + "\n"
        self.assertEqual(out, expected)

    def test_egern_no_resolve_absent_and_quote_escape(self):
        out = bp.convert_egern(["DOMAIN,it's.example"])
        self.assertEqual(out, "domain_set:\n  - 'it''s.example'\n")

    def test_egern_f07_user_agent_and_url_regex_with_commas(self):
        ua = "USER-AGENT,Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X),Version/17.0"
        regex = r"URL-REGEX,https://example\.com/[a-z]{1,3}"
        out = bp.convert_egern([ua, regex])
        self.assertEqual(out, "\n".join([
            "url_regex_set:",
            r"  - 'https://example\.com/[a-z]{1,3}'",
            "user_agent_set:",
            "  - 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X),Version/17.0'",
        ]) + "\n")
        parsed = yaml.safe_load(out)
        self.assertEqual(parsed["user_agent_set"],
                         ["Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X),Version/17.0"])
        self.assertEqual(parsed["url_regex_set"], [r"https://example\.com/[a-z]{1,3}"])

    def test_render_providers_exact(self):
        got = bp.render_providers(["AI", "TG"])
        expected = (
            "# 由构建自动生成，勿手改（下次构建会覆盖）。\n"
            "# behavior 一律 classical：url 指向的 mihomo/*.list 是经典规则文本（带类型前缀）；\n"
            "# 标成 domain/ipcidr 会导致 mihomo 按裸域名/裸 CIDR 解析整行而静默失效。\n"
            "# 用法：把需要的条目粘进 mihomo 配置的 rule-providers: 下。\n"
            "rule-providers:\n"
            "  AI:\n    type: http\n    behavior: classical\n    format: text\n"
            '    url: "https://raw.githubusercontent.com/justin0406/Rules/main/mihomo/AI.list"\n'
            "    path: ./ruleset/AI.list\n    interval: 43200\n"
            "  TG:\n    type: http\n    behavior: classical\n    format: text\n"
            '    url: "https://raw.githubusercontent.com/justin0406/Rules/main/mihomo/TG.list"\n'
            "    path: ./ruleset/TG.list\n    interval: 43200\n"
        )
        self.assertEqual(got, expected)


class GenSingboxTest(unittest.TestCase):
    def test_convert_mapping_dedupe_and_wildcard(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "A.list"
            helpers.write(p, "\n".join([
                "DOMAIN,a.com",
                "DOMAIN,a.com",
                "DOMAIN-SUFFIX,b.com",
                "DOMAIN-KEYWORD,kw",
                "DOMAIN-WILDCARD,*.q?.com",
                "DOMAIN-WILDCARD,*.q?.com",
                "IP-CIDR,1.1.1.0/24,no-resolve",
                "IP-CIDR,1.1.1.0/24",
                "IP-CIDR6,2001:db8::/32",
                "IP-ASN,13335",
                "PROCESS-NAME,curl",
                "USER-AGENT,Mozilla/5.0,Foo",
                "URL-REGEX,^https://x$",
                "AND,((DOMAIN,a.com),(PORT,443))",
            ]) + "\n")
            payload, dropped = gen_singbox.convert(p)
            self.assertEqual(payload, {"version": 2, "rules": [
                {"domain": ["a.com"]},
                {"domain_suffix": ["b.com"]},
                {"domain_keyword": ["kw"]},
                {"domain_regex": [r"^.*\.q.\.com$"]},
                {"ip_cidr": ["1.1.1.0/24", "2001:db8::/32"]},
            ]})
            self.assertEqual(dropped, {"IP-ASN": 1, "PROCESS-NAME": 1,
                                       "USER-AGENT": 1, "URL-REGEX": 1, "AND": 1})


class BuildTextPlatformsTest(unittest.TestCase):
    def test_f07_end_to_end_with_lint_reverse_check(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "repo"
            work = Path(d) / "work"
            ua = "USER-AGENT,Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X),Version/17.0"
            regex = r"URL-REGEX,https://example\.com/[a-z]{1,3}"
            helpers.write(root / "Ruleset/A.list",
                          "\n".join(["DOMAIN,a.com", ua, regex]) + "\n")
            helpers.write(work / "A.meta", "https://example.test/a\tMIT\n")
            bp.init_platform_dirs(root)
            bp.build_text_platforms(root, work)

            surge = (root / "Surge/A.list").read_text(encoding="utf-8")
            self.assertIn(ua + "\n", surge)
            self.assertIn(regex + "\n", surge)
            self.assertIn("# 规则统计: 3\n", surge)

            qx = (root / "QuantumultX/A.list").read_text(encoding="utf-8")
            self.assertIn(ua + ",A\n", qx)
            self.assertIn("HOST,a.com,A\n", qx)
            self.assertNotIn("URL-REGEX", qx)

            egern = yaml.safe_load((root / "Egern/A.yaml").read_text(encoding="utf-8"))
            self.assertEqual(egern["user_agent_set"],
                             ["Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X),Version/17.0"])
            self.assertEqual(egern["url_regex_set"], [r"https://example\.com/[a-z]{1,3}"])
            self.assertEqual(egern["domain_set"], ["a.com"])

            mihomo = (root / "mihomo/A.list").read_text(encoding="utf-8")
            self.assertNotIn("USER-AGENT", mihomo)
            self.assertNotIn("URL-REGEX", mihomo)

            # Lint 逐文件校验 + UA/URL-REGEX 条数反查数据一致
            errs = []
            counts = {}
            for platform in ("Surge", "Loon", "QuantumultX", "mihomo"):
                c = {}
                rel = f"{platform}/A.list"
                lint.lint_text_list_file(str(root), rel, platform, "A", errs, counts=c)
                counts[platform] = c
            eg_counts = lint.lint_egern_file(str(root), "Egern/A.yaml", errs)
            self.assertEqual(errs, [])
            self.assertEqual(counts["Surge"]["user_agent"], 1)
            self.assertEqual(counts["Surge"]["url_regex"], 1)
            self.assertEqual(counts["QuantumultX"]["user_agent"], 1)
            self.assertEqual(eg_counts, {"user_agent": 1, "url_regex": 1})


class SourcesMdTest(unittest.TestCase):
    def test_render_sources_md_exact(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            helpers.write_bytes(root / "singbox/A.srs", b"SRS\x02" + b"\x00" * 13)
            helpers.write_bytes(root / "singbox/TG.srs", b"SRS\x02" + b"\x00" * 13)
            work = root / "work"
            helpers.write(work / "A.meta",
                          "https://b/x\tMIT\nhttps://a/y\tAGPL-3.0\nhttps://c/z\tMIT\n")
            helpers.write(work / "TG.meta", "local:sources/TG.list\t本仓库 (AGPL-3.0)\n")
            got = bp.render_sources_md(root, work)
            expected = (
                "# sing-box rule-set 许可与来源\n\n"
                ".srs 是二进制，无法携带文本头，许可与来源在此单独列出。\n"
                "由构建自动生成，勿手改（下次构建会覆盖）。\n\n"
                "## A\n\n"
                "- 许可: AGPL-3.0/MIT\n"
                "- 来源: https://b/x (MIT)\n"
                "- 来源: https://a/y (AGPL-3.0)\n"
                "- 来源: https://c/z (MIT)\n\n"
                "## TG\n\n"
                "- 许可: 本仓库 (AGPL-3.0)\n"
                "- 来源: local:sources/TG.list (本仓库 (AGPL-3.0))\n\n"
            )
            self.assertEqual(got, expected)


if __name__ == "__main__":
    unittest.main()
