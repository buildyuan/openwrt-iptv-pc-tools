"""build-playlist.py 的版本化单测（DeepSeek 复审 P2-5：测试入库）。

覆盖：load_rules 模板占位符校验（catchup/fcc/废弃键）、严格组播地址校验
（ipaddress：数值合法 + 组播段 + 端口范围 + 前导零拒绝）、输出契约检查
（全量 rtp://组播 + 无同名频道 + 无重复地址，全局查重）、基线解析非法行
die 口径（无逗号/空名称/空地址/非组播）。

运行：python -m unittest discover -s tests -v （在 openwrt-iptv-pc-tools 仓根执行）
注意：run-daily.py / archive_m3u.py / common.py 的测试在 PC 工作区 epg/tests/
（不入库，因其依赖 iptv 仓路径与工作区脚本）。
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BP_PATH = os.path.normpath(os.path.join(HERE, '..', 'scripts', 'iptv', 'build-playlist.py'))


def _load_bp():
    spec = importlib.util.spec_from_file_location('bp_under_test', BP_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write(tmpdir, name, content):
    p = os.path.join(tmpdir, name)
    with open(p, 'w', encoding='utf-8', newline='\n') as f:
        f.write(content)
    return p


class TestRulesTemplateValidation(unittest.TestCase):
    """load_rules 的模板占位符校验"""

    @classmethod
    def setUpClass(cls):
        cls.bp = _load_bp()

    def _rules(self, tmpdir, **kw):
        data = {'group_order': ['央视'], 'm3u_addr_template': '', 'fcc_m3u_addr_template': ''}
        data.update(kw)
        return self.bp.load_rules(_write(tmpdir, 'rules.json', json.dumps(data)))

    def test_valid_templates_pass(self):
        with tempfile.TemporaryDirectory() as d:
            r = self._rules(
                d,
                fcc_m3u_addr_template='http://192.168.31.1:5140/rtp/{addr}?fcc=1.2.3.4:8027',
                catchup_template=' catchup="default" catchup-source="{url}?playseek=x"')
            self.assertEqual(r['m3u_addr_template'], '')
            self.assertIn('{url}', r['catchup_template'])

    def test_m3u_addr_template_deprecated_rejected(self):
        # m3u_addr_template 已废弃（dx.m3u 固定 rtp:// 组播），配置非空值直接报错
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                self._rules(d, m3u_addr_template='http://192.168.31.1:5140/rtp/{addr}')

    def test_fcc_template_missing_addr_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                self._rules(d, fcc_m3u_addr_template='http://192.168.31.1:5140/rtp/?fcc=1.2.3.4:8027')

    def test_fcc_template_missing_fcc_param_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                self._rules(d, fcc_m3u_addr_template='http://192.168.31.1:5140/rtp/{addr}')

    def test_catchup_template_missing_url_rejected(self):
        # catchup_template 缺 {url} 时回看地址无法拼接（与文档"必须含 {url}"一致）
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                self._rules(d, catchup_template=' catchup="default" catchup-source="no-url"')


class TestMulticastAddr(unittest.TestCase):
    """严格组播地址校验（ipaddress）与输出契约检查"""

    @classmethod
    def setUpClass(cls):
        cls.bp = _load_bp()

    def test_strict_full_addr(self):
        # 数值合法 + 组播段(224-239) + 端口 1-65535；宽松正则时代 999.999/公网单播会被放过
        self.assertEqual(self.bp.full_addr('239.94.0.31:5140'), 'rtp://239.94.0.31:5140')
        self.assertEqual(self.bp.full_addr('rtp://239.94.0.31:5140'), 'rtp://239.94.0.31:5140')
        self.assertIsNone(self.bp.full_addr('999.999.999.999:99999'))
        self.assertIsNone(self.bp.full_addr('1.2.3.4:5140'))
        self.assertIsNone(self.bp.full_addr('239.94.0.31:0'))
        self.assertIsNone(self.bp.full_addr('239.94.0.31:70000'))
        self.assertIsNone(self.bp.full_addr(''))
        self.assertIsNone(self.bp.full_addr('http://ss.example.com/hls/1.m3u8'))

    def test_leading_zero_rejected(self):
        # 前导零端口/IP 段有渲染歧义（:05140、239.049.x.x），一律拒绝（DeepSeek 二轮 P3-5）；
        # "0" 段本身合法
        self.assertIsNone(self.bp.full_addr('239.94.0.31:05140'))
        self.assertIsNone(self.bp.full_addr('rtp://239.94.0.31:05140'))
        self.assertIsNone(self.bp.full_addr('239.049.0.31:5140'))
        self.assertEqual(self.bp.full_addr('239.0.0.31:5140'), 'rtp://239.0.0.31:5140')

    def test_unicode_digits_rejected(self):
        # R3-1：\d 默认匹配全角等 Unicode 数字（int() 也接受），正则必须用 [0-9]
        self.assertIsNone(self.bp.full_addr('rtp://２３９.１.１.１:５１４０'))
        self.assertIsNone(self.bp.full_addr('٢٣٩.١.١.١:5140'))
        self.assertEqual(self.bp.full_addr('239.1.1.1:5140'), 'rtp://239.1.1.1:5140')

    def test_m3u_addr_rejects_non_multicast(self):
        # m3u_addr 对非组播输入原样返回（不渲染单播）
        tpl = 'http://192.168.31.1:5140/rtp/{addr}?fcc=1.1.1.1:8027'
        self.assertEqual(self.bp.m3u_addr('1.2.3.4:5140', tpl), '1.2.3.4:5140')
        self.assertEqual(self.bp.m3u_addr('rtp://239.1.1.1:5140', tpl),
                         'http://192.168.31.1:5140/rtp/239.1.1.1:5140?fcc=1.1.1.1:8027')

    def test_output_contract_passes_normal(self):
        groups = {'央视': [['CCTV1', ['rtp://239.1.1.1:5140']]]}
        self.bp.check_output_contract(groups)  # 不抛异常即通过

    def test_output_contract_dup_name_dies(self):
        # 同组两块同名 / 跨组同名频道均 die（group_rename 合并、基线合并可能引入）
        same_group = {'央视': [['CCTV1', ['rtp://239.1.1.1:5140']],
                               ['CCTV1', ['rtp://239.1.1.2:5140']]]}
        with self.assertRaises(SystemExit):
            self.bp.check_output_contract(same_group)
        cross_group = {'央视': [['CCTV1', ['rtp://239.1.1.1:5140']]],
                       '卫视': [['CCTV1', ['rtp://239.1.1.2:5140']]]}
        with self.assertRaises(SystemExit):
            self.bp.check_output_contract(cross_group)

    def test_output_contract_cross_group_dup_addr_dies(self):
        # 同一地址出现在两个分组 → die
        groups = {'央视': [['CCTV1', ['rtp://239.1.1.1:5140']]],
                  '卫视': [['CCTV2', ['rtp://239.1.1.1:5140']]]}
        with self.assertRaises(SystemExit):
            self.bp.check_output_contract(groups)

    def test_output_contract_same_group_dup_addr_dies(self):
        # 同组内两个不同频道复用同一地址 → die（DeepSeek 二轮 P3-1：地址查重全局化，
        # 与 update.validate 全局查重对称）
        groups = {'央视': [['CCTV1', ['rtp://239.1.1.1:5140']],
                           ['CCTV2', ['rtp://239.1.1.1:5140']]]}
        with self.assertRaises(SystemExit):
            self.bp.check_output_contract(groups)

    def test_output_contract_bad_addr_dies(self):
        groups = {'央视': [['CCTV1', ['http://ss.example.com/hls/1.m3u8']]]}
        with self.assertRaises(SystemExit):
            self.bp.check_output_contract(groups)


class TestBaselineTxt(unittest.TestCase):
    """parse_baseline_txt 非法行 die 口径（DeepSeek 二轮 P3-2：空名称/空地址不再静默跳过）"""

    @classmethod
    def setUpClass(cls):
        cls.bp = _load_bp()

    def test_valid_baseline_passes(self):
        with tempfile.TemporaryDirectory() as d:
            p = _write(d, 'dx.txt', '央视,#genre#\nCCTV1,rtp://239.1.1.1:5140\n')
            g = self.bp.parse_baseline_txt(p)
            self.assertEqual(g['央视'], [['CCTV1', ['rtp://239.1.1.1:5140']]])

    def test_empty_addr_line_dies(self):
        # 空地址字段（名称,）此前静默跳过，与"非法行 die"口径不一 → 改为 die
        with tempfile.TemporaryDirectory() as d:
            p = _write(d, 'dx.txt', '央视,#genre#\nCCTV1,\n')
            with self.assertRaises(SystemExit):
                self.bp.parse_baseline_txt(p)

    def test_empty_name_line_dies(self):
        # 空名称行（,rtp://...）同样 die
        with tempfile.TemporaryDirectory() as d:
            p = _write(d, 'dx.txt', '央视,#genre#\n,rtp://239.1.1.1:5140\n')
            with self.assertRaises(SystemExit):
                self.bp.parse_baseline_txt(p)

    def test_no_comma_and_bad_addr_die(self):
        with tempfile.TemporaryDirectory() as d:
            p = _write(d, 'dx.txt', '央视,#genre#\nCCTV1\n')
            with self.assertRaises(SystemExit):
                self.bp.parse_baseline_txt(p)
        with tempfile.TemporaryDirectory() as d:
            p = _write(d, 'dx.txt', '央视,#genre#\nCCTV1,http://ss.example.com/hls/1.m3u8\n')
            with self.assertRaises(SystemExit):
                self.bp.parse_baseline_txt(p)


class TestReapplyDrops(unittest.TestCase):
    """基线合并后 drop 兜底（Kimi R4-P1：屏蔽规则不被 kept_only 绕过）；
    返回 (groups, dropped_dict) 供 run-daily guard 扣减基线计数（R5-P1-1）"""

    @classmethod
    def setUpClass(cls):
        cls.bp = _load_bp()

    def test_drop_name_surviving_baseline_is_removed(self):
        # 被屏蔽频道混进基线后由 kept_only 复活 → reapply_drops 必须再兜一遍
        rules = {'drop_names': ['SCTV-6高清']}
        log = []
        groups = {'四川': [['SCTV-1', ['rtp://239.1.1.1:5140']],
                           ['SCTV-6高清', ['rtp://239.1.1.2:5140',
                                           'rtp://239.1.1.3:5140']]]}
        out, dropped = self.bp.reapply_drops(groups, rules, log)
        self.assertEqual([b[0] for b in out['四川']], ['SCTV-1'])
        self.assertTrue(any('drop-after-merge: channels=1' in l for l in log))
        self.assertTrue(any('names=SCTV-6高清' in l for l in log))
        self.assertEqual(dropped, {'channels': 1, 'addrs': 2})

    def test_drop_group_after_merge(self):
        rules = {'drop_groups': ['购物']}
        log = []
        groups = {'购物': [['TV1', ['rtp://239.1.1.3:5140']],
                           ['TV2', ['rtp://239.1.1.4:5140']]],
                  '央视': [['CCTV1', ['rtp://239.1.1.1:5140']]]}
        out, dropped = self.bp.reapply_drops(groups, rules, log)
        self.assertNotIn('购物', out)
        self.assertIn('央视', out)
        self.assertEqual(dropped, {'channels': 2, 'addrs': 2})

    def test_noop_without_rules(self):
        groups = {'央视': [['CCTV1', ['rtp://239.1.1.1:5140']]]}
        out, dropped = self.bp.reapply_drops(groups, {}, [])
        self.assertEqual(out, groups)
        self.assertEqual(dropped, {'channels': 0, 'addrs': 0})


class TestCliNameValidation(unittest.TestCase):
    """CLI 文件名参数前置校验（Kimi R4-P2-4）：--basename/--fcc-name 不得含路径分隔符，
    且校验必须在写文件之前（此前 --fcc-name 报错时 dx.txt/dx.m3u 已落盘）；
    --fcc-name 不得与主产物同名（R5-P2-6：无模板会误删刚写出的 dx.txt，有模板会覆盖）"""

    @classmethod
    def setUpClass(cls):
        cls.bp = _load_bp()

    def _run_main(self, extra):
        import tempfile
        old_argv = sys.argv
        d = tempfile.mkdtemp()
        sys.argv = ['build-playlist.py', '--channels', os.path.join(d, 'x.json'),
                    '--out-dir', os.path.join(d, 'out')] + extra
        try:
            with self.assertRaises(SystemExit) as cm:
                self.bp.main()
            return cm.exception.code
        finally:
            sys.argv = old_argv

    def test_basename_escape_rejected_before_writes(self):
        # --channels 文件不存在本会以 code 1 失败；提前校验必须先以 code 2 拦下 basename
        code = self._run_main(['--basename', '../escaped'])
        self.assertEqual(code, 2)

    def test_fcc_name_with_slash_rejected_before_writes(self):
        code = self._run_main(['--fcc-name', 'bad/name.m3u'])
        self.assertEqual(code, 2)

    def test_fcc_name_colliding_with_txt_rejected(self):
        # R5-P2-6：--fcc-name dx.txt 且无 FCC 模板时会把刚写出的主产物当残留删掉
        code = self._run_main(['--fcc-name', 'dx.txt'])
        self.assertEqual(code, 2)

    def test_fcc_name_colliding_with_m3u_rejected(self):
        code = self._run_main(['--fcc-name', 'dx.m3u'])
        self.assertEqual(code, 2)


if __name__ == '__main__':
    unittest.main()
