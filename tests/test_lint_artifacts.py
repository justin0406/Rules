import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402
import lint_artifacts as lint  # noqa: E402


class LintTextFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, platform, rel, base, body, counts=None):
        helpers.write(self.root / rel, body)
        errs = []
        lint.lint_text_list_file(str(self.root), rel, platform, base, errs, counts=counts)
        return errs

    def run_lint_text(self, platform, rel, base, body):
        return self.check(platform, rel, base, body)

    def test_valid_surge_with_extended_matching(self):
        body = helpers.header("AI", 2, "DOMAIN,a.example,extended-matching\nIP-CIDR,1.1.1.0/24,no-resolve\n")
        errs = self.check("Surge", "Surge/AI.list", "AI", body)
        self.assertEqual(errs, [])

    def test_header_count_mismatch_and_duplicates(self):
        body = helpers.header("AI", 5, "DOMAIN,a.example\nDOMAIN,a.example\n")
        errs = self.check("mihomo", "mihomo/AI.list", "AI", body)
        self.assertTrue(any("重复条目" in e for e in errs), errs)
        self.assertTrue(any("头部计数 5 与实际 2 不一致" in e for e in errs), errs)

    def test_non_surge_extended_matching_rejected(self):
        body = helpers.header("AI", 1, "DOMAIN,a.example,extended-matching\n")
        errs = self.check("Loon", "Loon/AI.list", "AI", body)
        self.assertTrue(any("域名规则字段数异常" in e for e in errs), errs)

    def test_qx_user_agent_with_commas_and_policy(self):
        line = "USER-AGENT,Mozilla/5.0 (iPhone; CPU iPhone OS 17_0),Version/17.0,AI"
        body = helpers.header("AI", 1, line + "\n")
        counts = {}
        errs = self.check("QuantumultX", "QuantumultX/AI.list", "AI", body, counts=counts)
        self.assertEqual(errs, [])
        self.assertEqual(counts["user_agent"], 1)

    def test_qx_bad_policy_structure_detected(self):
        body = helpers.header("AI", 2, "HOST,a.example,Direct\nURL-REGEX,^https://x$\n")
        errs = self.check("QuantumultX", "QuantumultX/AI.list", "AI", body)
        self.assertTrue(any("QX 字段结构异常" in e for e in errs), errs)
        # QX 禁止类型闸门在 lint_repo 里，这里验证正则本身
        self.assertTrue(lint.QX_FORBIDDEN.search("URL-REGEX,^https://x$\n"))

    def test_ip_rule_illegal_option(self):
        body = helpers.header("AI", 1, "IP-CIDR,1.1.1.0/24,extended-matching\n")
        errs = self.check("Loon", "Loon/AI.list", "AI", body)
        self.assertTrue(any("IP 规则含非法选项" in e for e in errs), errs)


class LintEgernTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_ua_and_duplicate_within_set(self):
        body = helpers.header(
            "AI", 3,
            "user_agent_set:\n  - 'Mozilla/5.0 (iPhone), Version/17'\n"
            "  - 'Mozilla/5.0 (iPhone), Version/17'\ndomain_set:\n  - 'a.com'\n",
            is_yaml=True)
        rel = "Egern/AI.yaml"
        helpers.write(self.root / rel, body)
        errs = []
        counts = lint.lint_egern_file(str(self.root), rel, errs)
        self.assertEqual(counts, {"user_agent": 2, "url_regex": 0})
        self.assertTrue(any("重复条目" in e for e in errs), errs)
        self.assertFalse(any("头部计数" in e for e in errs), errs)

    def test_duplicate_across_sets_allowed(self):
        body = helpers.header(
            "AI", 2,
            "domain_set:\n  - 'a.com'\ndomain_suffix_set:\n  - 'a.com'\n",
            is_yaml=True)
        rel = "Egern/AI.yaml"
        helpers.write(self.root / rel, body)
        errs = []
        counts = lint.lint_egern_file(str(self.root), rel, errs)
        self.assertEqual(errs, [])
        self.assertEqual(counts, {"user_agent": 0, "url_regex": 0})


class LintProvidersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for s in helpers.SETS:
            helpers.write(self.root / "mihomo" / f"{s}.list",
                          helpers.header(s, 1, "DOMAIN,a.com\n"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_classical_providers(self):
        helpers.write(self.root / "providers/rule-providers.yaml",
                      helpers.providers_yaml())
        errs = []
        lint.check_providers(str(self.root), errs)
        self.assertEqual(errs, [])

    def test_domain_behavior_with_typed_lines_rejected(self):
        text = helpers.providers_yaml()
        text = text.replace("    behavior: classical\n    format: text\n"
                             '    url: "https://raw.githubusercontent.com/justin0406/Rules/main/mihomo/AI.list"',
                             "    behavior: domain\n    format: text\n"
                             '    url: "https://raw.githubusercontent.com/justin0406/Rules/main/mihomo/AI.list"',
                             1)
        helpers.write(self.root / "providers/rule-providers.yaml", text)
        errs = []
        lint.check_providers(str(self.root), errs)
        self.assertTrue(any("behavior=domain" in e and "AI" in e for e in errs), errs)

    def test_missing_and_extra_sets(self):
        helpers.write(self.root / "providers/rule-providers.yaml",
                      helpers.providers_yaml(helpers.SETS[:-1]))
        errs = []
        lint.check_providers(str(self.root), errs)
        self.assertTrue(any("缺少集合 TG" in e for e in errs), errs)

        text = helpers.providers_yaml() + "  Extra:\n    type: http\n"
        helpers.write(self.root / "providers/rule-providers.yaml", text)
        errs = []
        lint.check_providers(str(self.root), errs)
        self.assertTrue(any("未预期的集合 Extra" in e for e in errs), errs)


class LintRegressionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.work = self.root / "work"

    def tearDown(self):
        self.tmp.cleanup()

    def test_prev_helpers(self):
        raw = "# h\n\nDOMAIN,a\nDOMAIN,a\nIP-CIDR,1.1.1.0/24\n"
        git_show = lambda path: raw  # noqa: E731
        self.assertEqual(lint.prev_count("Surge/AI.list", git_show), 3)
        self.assertEqual(lint.prev_duplicates("Surge/AI.list", git_show), 1)
        self.assertIsNone(lint.prev_count("Surge/AI.list", lambda p: None))
        self.assertEqual(lint.prev_duplicates("Surge/AI.list", lambda p: None), 0)

    def test_missing_previous_file_is_skipped(self):
        helpers.write(self.root / "Surge/AI.list", helpers.header("AI", 1, "DOMAIN,a\n"))
        errs = []
        lint.run_regression(str(self.root), str(self.work), errs,
                            out=io.StringIO(), git_show=lambda p: None)
        self.assertEqual(errs, [])
        deltas = (self.work / "deltas.tsv").read_text()
        self.assertIn("Surge\tAI.list\t\t1\n", deltas)

    def test_single_file_drop_over_10_percent_fails(self):
        body = "".join(f"DOMAIN,d{i}.com\n" for i in range(8))
        helpers.write(self.root / "Surge/AI.list", helpers.header("AI", 8, body))
        prev = "".join(f"DOMAIN,d{i}.com\n" for i in range(10))
        git_show = lambda p: prev if p == "Surge/AI.list" else None  # noqa: E731
        errs = []
        out = io.StringIO()
        lint.run_regression(str(self.root), str(self.work), errs, out=out, git_show=git_show)
        self.assertTrue(any("跌幅超过 10%" in e and "Surge/AI.list" in e for e in errs), errs)

    def test_duplicate_deduction_avoids_false_positive(self):
        # 上一版 10 行含 3 条重复（实际 7 条），本次 7 条去重后不应报跌幅
        body = "".join(f"DOMAIN,d{i}.com\n" for i in range(7))
        helpers.write(self.root / "Surge/AI.list", helpers.header("AI", 7, body))
        prev = body + "DOMAIN,d0.com\nDOMAIN,d1.com\nDOMAIN,d2.com\n"
        git_show = lambda p: prev if p == "Surge/AI.list" else None  # noqa: E731
        errs = []
        lint.run_regression(str(self.root), str(self.work), errs,
                            out=io.StringIO(), git_show=git_show)
        self.assertEqual(errs, [])

    def test_one_time_exempt_triple_matches_only_exact_transition(self):
        body = "".join(f"DOMAIN,d{i}.com\n" for i in range(7))
        helpers.write(self.root / "Surge/AppleProxy.list", helpers.header("AppleProxy", 7, body))
        prev = "".join(f"DOMAIN,d{i}.com\n" for i in range(10))
        git_show = lambda p: prev if p == "Surge/AppleProxy.list" else None  # noqa: E731
        out = io.StringIO()
        errs = []
        lint.run_regression(str(self.root), str(self.work), errs, out=out,
                            git_show=git_show, exempt={("AppleProxy", 10, 7)})
        self.assertEqual(errs, [])
        self.assertIn("一次性豁免", out.getvalue())
        # 相同 cur 但不同 prev 不再命中
        out2 = io.StringIO()
        errs2 = []
        lint.run_regression(str(self.root), str(self.work), errs2, out=out2,
                            git_show=git_show, exempt={("AppleProxy", 9, 7)})
        self.assertTrue(any("跌幅超过 10%" in e for e in errs2), errs2)

    def test_platform_total_drop_over_5_percent_fails(self):
        # 每个文件跌 8%（>5% 且 <=10% 只告警，但合计 >5% 失败）
        cur = "".join(f"DOMAIN,c{i}.com\n" for i in range(23))
        prev = "".join(f"DOMAIN,c{i}.com\n" for i in range(25))
        helpers.write(self.root / "Surge/AI.list", helpers.header("AI", 23, cur))
        git_show = lambda p: prev if p == "Surge/AI.list" else None  # noqa: E731
        errs = []
        out = io.StringIO()
        lint.run_regression(str(self.root), str(self.work), errs, out=out, git_show=git_show)
        self.assertTrue(any("Surge/: 合计" in e and "跌幅超过 5%" in e for e in errs), errs)
        self.assertIn("::warning:: Surge/AI.list", out.getvalue())


class LintReadmeUpstreamsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        helpers.write(self.root / "sources" / "sources.yaml", """schema: 1
upstreams:
  sukka:
    name: SukkaW/Surge
    license: "AGPL-3.0 (SukkaW/Surge；ip/china_ip.conf 为 CC BY-SA 2.0)"
  kelee:
    name: kelee.one/Tool
    license: "未声明"
  local:
    name: 本仓库
    license: "本仓库 (AGPL-3.0)"
    readme: false
sets:
  Direct:
    - url: https://ruleset.skk.moe/List/non_ip/direct.conf
      upstream: sukka
    - local: sources/Direct.list
      upstream: local
  AI:
    - url: https://git.repcz.link/kelee.one/Tool/Loon/Lsr/AI.lsr
      upstream: kelee
""")
        self.readme = """# Rules

## 许可与上游署名

| 上游 | 许可 | 用于 |
|---|---|---|
| [SukkaW/Surge](https://github.com/SukkaW/Surge)（ruleset.skk.moe） | AGPL-3.0 (SukkaW/Surge；ip/china_ip.conf 为 CC BY-SA 2.0) | Direct |
| [kelee.one/Tool](https://git.repcz.link/kelee.one/Tool) | 未声明 | AI |

> note
"""
        helpers.write(self.root / "README.md", self.readme)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, readme=None):
        if readme is not None:
            helpers.write(self.root / "README.md", readme)
        errs = []
        lint.check_readme_upstreams(str(self.root), errs)
        return errs

    def test_matching_table_passes(self):
        self.assertEqual(self.check(), [])

    def test_repo_readme_passes(self):
        errs = []
        lint.check_readme_upstreams(str(helpers.REPO_ROOT), errs)
        self.assertEqual(errs, [])

    def test_license_mismatch_detected(self):
        errs = self.check(self.readme.replace(
            "| [kelee.one/Tool](https://git.repcz.link/kelee.one/Tool) | 未声明 | AI |",
            "| [kelee.one/Tool](https://git.repcz.link/kelee.one/Tool) | MIT | AI |"))
        self.assertTrue(any("kelee.one/Tool 许可写作" in e for e in errs), errs)

    def test_used_sets_mismatch_and_missing_row_detected(self):
        errs = self.check(self.readme.replace("| 未声明 | AI |", "| 未声明 | AI / Direct |"))
        self.assertTrue(any("kelee.one/Tool 的「用于」列" in e for e in errs), errs)
        errs = self.check(self.readme.replace(
            "| [kelee.one/Tool](https://git.repcz.link/kelee.one/Tool) | 未声明 | AI |\n", ""))
        self.assertTrue(any("许可表缺少上游 kelee.one/Tool" in e for e in errs), errs)

    def test_unknown_upstream_row_detected(self):
        errs = self.check(self.readme.replace(
            "| [kelee.one/Tool](https://git.repcz.link/kelee.one/Tool) | 未声明 | AI |",
            "| [kelee.one/Tool](https://git.repcz.link/kelee.one/Tool) | 未声明 | AI |\n"
            "| [Someone/Else](https://example.com) | MIT | AI |"))
        self.assertTrue(any("未在 sources/sources.yaml 登记" in e for e in errs), errs)

    def test_invalid_sources_yaml_reported(self):
        helpers.write(self.root / "sources" / "sources.yaml", "schema: 2\n")
        errs = self.check()
        self.assertTrue(any("sources/sources.yaml" in e for e in errs), errs)


class LintFullRepoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root, self.work = helpers.make_min_repo(Path(self.tmp.name) / "repo")

    def tearDown(self):
        self.tmp.cleanup()

    def test_minimal_repo_passes(self):
        out = io.StringIO()
        errs = lint.lint_repo(str(self.root), str(self.work), out=out,
                              git_show=lambda p: None)
        self.assertEqual(errs, [])

    def test_bad_srs_and_missing_license_detected(self):
        helpers.write_bytes(self.root / "singbox/AI.srs", b"BAD" + b"\x00" * 20)
        helpers.write(self.root / "Loon/AI.list", "# 规则名称: AI\n# 规则统计: 1\nDOMAIN,a.com\n")
        errs = lint.lint_repo(str(self.root), str(self.work),
                              out=io.StringIO(), git_show=lambda p: None)
        self.assertTrue(any("不是 sing-box rule-set" in e for e in errs), errs)
        self.assertTrue(any("Loon/AI.list: 头部缺少「# 许可:」字段" in e for e in errs), errs)
        self.assertTrue(any("Loon/AI.list: 头部缺少「# 来源:」字段" in e for e in errs), errs)

    def test_ua_count_mismatch_between_platforms_detected(self):
        # Surge 有 UA，但 QX 少了它 -> 反查报错
        ua = "USER-AGENT,Mozilla/5.0 (iPhone),Version/17\n"
        helpers.write(self.root / "Surge/AI.list",
                      helpers.header("AI", 2, "DOMAIN,a.com\n" + ua))
        errs = lint.lint_repo(str(self.root), str(self.work),
                              out=io.StringIO(), git_show=lambda p: None)
        self.assertTrue(any("QuantumultX/AI.list: USER-AGENT 条数 0 与 Surge 的 1 不一致" in e
                            for e in errs), errs)
        self.assertTrue(any("Egern/AI.yaml: USER-AGENT 条数 0 与 Surge 的 1 不一致" in e
                            for e in errs), errs)


if __name__ == "__main__":
    unittest.main()
