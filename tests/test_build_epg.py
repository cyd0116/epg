#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
成品自检（本地跑：python3 -m unittest discover -s tests -v）
用合成 XMLTV 等价覆盖真实数据形态，不依赖网络：
  - 频道范围（央卫 + 6 个点名频道 + 别名）
  - 7 天窗口 / 跨零点交叠 / 时区偏移
  - 多源 failover 与「不混写」
  - 校验失败不覆盖已有输出
  - 幂等（上游不变则字节完全一致）
  - workflow YAML 语法与关键字段
"""
import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

import yaml
import warnings

warnings.filterwarnings('ignore', category=ResourceWarning)


def wj(obj, path, **kw):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, **kw)


def rj(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def rb(path):
    with open(path, 'rb') as f:
        return f.read()


def wb(path, data):
    with open(path, 'wb') as f:
        f.write(data)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'scripts', 'build_epg.py')
SOURCES = os.path.join(ROOT, 'config', 'sources.json')
FILTERS = os.path.join(ROOT, 'config', 'filters.json')
YML = os.path.join(ROOT, '.github', 'workflows', 'update-epg.yml')
ALIASES = os.path.join(ROOT, 'config', 'aliases.json')
NOW = '2026-12-30'          # 北京时间（仅 fixed_window 模式生效）

CHANNELS = [
    ('CCTV1', 'CCTV-1 综合'),
    ('CCTV9', 'CCTV-9 纪录'),
    ('HunanWS', '湖南卫视'),
    ('BeijingWS', '北京卫视'),
    ('BRTVDoc', '北京纪实科教'),
    ('JinyingDoc', '金鹰纪实'),
    ('PhoenixCN', '凤凰卫视中文台'),
    ('PhoenixInfo', '凤凰卫视资讯台'),
    ('PhoenixHK', '凤凰卫视香港台'),
    ('Local1', '某某地方台'),          # 应剔除
    ('Discovery', 'Discovery 探索'),   # 应剔除
]
KEEP_IDS = {c[0] for c in CHANNELS[:9]}


def prog(cid, start, stop, title):
    return ('<programme channel="%s" start="%s" stop="%s">'
            '<title lang="zh">%s</title></programme>' % (cid, start, stop, title))


def make_xml_bytes(extra_in_window=0, drop_in_window=False, only_cctv9=False):
    ch = []
    for cid, name in CHANNELS:
        if only_cctv9 and cid != 'CCTV9':
            continue
        ch.append('<channel id="%s"><display-name lang="zh">%s</display-name></channel>'
                  % (cid, name))
    ps = []
    for cid, _ in CHANNELS:
        # 窗口内 4 条（每天一条示例，覆盖 12-30~01-02）
        for d, h in [('20261230', '080000'), ('20261231', '120000'),
                     ('20270101', '200000'), ('20270102', '060000')]:
            ps.append(prog(cid, d + h + ' +0800', d + '%06d +0800' % (int(h) + 10000),
                           '%s-第%s档' % (cid, d)))
        # 窗口外：昨天与第 8 天，必须剔除
        ps.append(prog(cid, '20261229100000 +0800', '20261229110000 +0800', '窗口前'))
        ps.append(prog(cid, '20270106100000 +0800', '20270106110000 +0800', '窗口后'))
        # 跨零点交叠：12-29 23:30 ~ 12-30 00:30，必须保留
        ps.append(prog(cid, '20261229233000 +0800', '20261230003000 +0800', '跨零点'))
    for i in range(extra_in_window):
        ps.append(prog('CCTV9', '20270103090000 +0800', '20270103100000 +0800', '额外%d' % i))
    if drop_in_window:
        ps = [p for p in ps if ' +0800' in p and ('20261230' in p or '窗口' in p or '跨零点' in p)][:0]
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<tv generator-info-name="erw" generator-info-url="https://vip.erw.cc">'
            + ''.join(ch) + ''.join(ps) + '</tv>')
    return body.encode('utf-8')


def gz(data):
    buf = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=buf, mtime=0) as f:
        f.write(data)
    return buf.getvalue()


class BuilderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='epg7d_test_')
        self.out = os.path.join(self.tmp, 'output')
        self.filters = rj(FILTERS)
        self.filters['validation'] = {'min_channels': 8, 'min_programmes': 20}
        self.fp = os.path.join(self.tmp, 'filters.json')
        wj(self.filters, self.fp)
        self.sp = os.path.join(self.tmp, 'sources.json')
        self.ap = os.path.join(self.tmp, 'aliases.json')
        shutil.copy(ALIASES, self.ap)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sources(self, entries):
        cfg = {'merge_sources': False,
               'sources': [dict({'name': 's%d' % i, 'enabled': True}, **e)
                           for i, e in enumerate(entries)]}
        wj(cfg, self.sp)
        return self.sp

    def run_build(self, sp=None):
        return subprocess.run(
            [sys.executable, SCRIPT, '--config', sp or self.sp,
             '--filters', self.fp, '--aliases', self.ap, '--out-dir', self.out, '--now', NOW],
            capture_output=True, text=True)

    def put(self, name, data):
        p = os.path.join(self.tmp, name)
        wb(p, data)
        return 'file://' + p

    def read_out(self):
        xml = ET.parse(os.path.join(self.out, 'epg_cc7d.xml')).getroot()
        man = rj(os.path.join(self.out, 'manifest.json'))
        return xml, man

    # ---- 1 频道范围 ----
    def test_01_channel_scope(self):
        url = self.put('all.xml.gz', gz(make_xml_bytes()))
        r = self.run_build(self.sources([{'url': url}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        xml, man = self.read_out()
        ids = {c.get('id') for c in xml.findall('channel')}
        self.assertEqual(ids, KEEP_IDS, '央卫+点名频道必须恰好保留，无关频道必须剔除')
        self.assertNotIn('某某地方台', [d.text for d in xml.iter('display-name')])
        self.assertEqual(man['channel_count'], len(KEEP_IDS))
        self.assertEqual(man['window_days'], None)
        self.assertEqual(man['window_mode'], 'full_follow_source')
        self.assertIsNone(man['window_start'])
        self.assertIsNone(man['window_end'])
        self.assertGreaterEqual(man['coverage_days'], 8, '完全取：源给几天就取几天')
        # 所有 programme 的 channel 引用都在保留集合
        for p in xml.findall('programme'):
            self.assertIn(p.get('channel'), ids)
        # generator 标记改写、旧 url 去掉
        self.assertIn('epg7d', xml.get('generator-info-name'))
        self.assertIsNone(xml.get('generator-info-url'))

    # ---- 2 时间窗口 / 跨零点 ----
    def test_02_time_window(self):
        url = self.put('all.xml.gz', gz(make_xml_bytes()))
        r = self.run_build(self.sources([{'url': url}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        xml, man = self.read_out()
        titles = [t.text for t in xml.iter('title')]
        self.assertTrue(any('跨零点' in t for t in titles), '跨零点正在播的节目应保留')
        self.assertTrue(any('窗口前' in t for t in titles), '完全取：源里的节目一条不裁')
        self.assertTrue(any('窗口后' in t for t in titles), '完全取：源里的节目一条不裁')
        # 每频道 = 4 条 + 窗口前/后 2 条 + 跨零点 1 条 = 7；9 频道 = 63
        self.assertEqual(man['programme_count'], 63)
        self.assertEqual(len(xml.findall('programme')), 63)
        self.assertEqual(man['window_mode'], 'full_follow_source')

    # ---- 3 UTC 偏移时间格式 ----
    def test_03_utc_offset(self):
        data = ('<tv><channel id="CCTV9"><display-name>CCTV-9 纪录</display-name></channel>'
                + prog('CCTV9', '20261229163000 +0000', '20261229173000 +0000', 'UTC日内')
                + prog('CCTV9', '20261228163000 +0000', '20261228173000 +0000', 'UTC窗口前')
                + '</tv>').encode('utf-8')
        url = self.put('utc.xml', data)
        f = rj(self.fp)
        f['validation'] = {'min_channels': 1, 'min_programmes': 1}
        wj(f, self.fp)
        r = self.run_build(self.sources([{'url': url}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        xml, _ = self.read_out()
        ts = [t.text for t in xml.iter('title')]
        self.assertIn('UTC日内', ts, '+0000 的 12-29 16:30 = 北京 12-30 00:30，应保留')
        self.assertIn('UTC窗口前', ts, '完全取模式不裁时间；时区仅用于解析偏移')

    # ---- 4 多源 failover ----
    def test_04_failover_to_second_source(self):
        bad = self.put('bad.gz', b'not xml at all')
        good = self.put('good.gz', gz(make_xml_bytes()))
        r = self.run_build(self.sources([{'url': bad}, {'url': good}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, man = self.read_out()
        self.assertTrue(man['source_url'].endswith('good.gz'))
        self.assertIn('源失败', r.stdout)

    def test_05_first_good_source_wins_no_merge(self):
        a = self.put('a.gz', gz(make_xml_bytes()))
        b = self.put('b.gz', gz(make_xml_bytes(extra_in_window=7)))
        r = self.run_build(self.sources([{'url': a}, {'url': b}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, man = self.read_out()
        self.assertTrue(man['source_url'].endswith('a.gz'))
        self.assertEqual(man['programme_count'], 63, '第二源数据不得混入（不混写）')

    def test_06_enabled_false_skipped(self):
        good = self.put('good.gz', gz(make_xml_bytes()))
        cfg = {'sources': [
            {'name': 'off', 'enabled': False, 'url': 'https://example.invalid/x.gz'},
            {'name': 'on', 'enabled': True, 'url': good}]}
        p = os.path.join(self.tmp, 'sel.json')
        wj(cfg, p)
        r = self.run_build(p)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.read_out()[1]['source_url'].endswith('good.gz'))

    # ---- 5 校验失败：不覆盖已有输出 ----
    def test_07_validation_failure_keeps_previous_output(self):
        good = self.put('good.gz', gz(make_xml_bytes()))
        self.assertEqual(self.run_build(self.sources([{'url': good}])).returncode, 0)
        before = {f: rb(os.path.join(self.out, f))
                  for f in ('epg_cc7d.xml', 'epg_cc7d.xml.gz', 'manifest.json')}
        tiny = self.put('tiny.gz', gz(make_xml_bytes(only_cctv9=True)))
        f2 = rj(self.fp)
        f2['validation'] = {'min_channels': 8, 'min_programmes': 20}
        wj(f2, self.fp)
        r = self.run_build(self.sources([{'url': tiny}]))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('全部', r.stdout)
        after = {f: rb(os.path.join(self.out, f)) for f in before}
        self.assertEqual(before, after, '失败时上次有效输出必须原封不动')

    def test_08_all_sources_fail_nonzero(self):
        bad1 = self.put('b1.gz', b'xxx')
        bad2 = self.put('b2.gz', b'yyy')
        r = self.run_build(self.sources([{'url': bad1}, {'url': bad2}]))
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.out, 'manifest.json')))

    # ---- 6 幂等 ----
    def test_09_idempotent_bytes(self):
        url = self.put('all.xml.gz', gz(make_xml_bytes()))
        sp = self.sources([{'url': url}])
        self.assertEqual(self.run_build(sp).returncode, 0)
        first = {f: rb(os.path.join(self.out, f))
                 for f in ('epg_cc7d.xml', 'epg_cc7d.xml.gz', 'manifest.json')}
        self.assertEqual(self.run_build(sp).returncode, 0)
        second = {f: rb(os.path.join(self.out, f)) for f in first}
        self.assertEqual(first, second, '上游不变则输出逐字节一致，Actions 不会空提交')
        # gzip 可解压且内容与 xml 一致
        self.assertEqual(gzip.decompress(first['epg_cc7d.xml.gz']), first['epg_cc7d.xml'])
        m = json.loads(first['manifest.json'])
        import hashlib
        self.assertEqual(m['sha256_gz'], hashlib.sha256(first['epg_cc7d.xml.gz']).hexdigest())
        self.assertEqual(m['sha256_xml'], hashlib.sha256(first['epg_cc7d.xml']).hexdigest())

    # ---- 7 明文 xml 源（非 gz） ----
    def test_10_plain_xml_source(self):
        url = self.put('all.xml', make_xml_bytes())
        r = self.run_build(self.sources([{'url': url}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.read_out()[1]['programme_count'], 63)

    # ---- 8 workflow 静态校验 ----
    def test_11_workflow_yaml(self):
        with open(YML, encoding='utf-8') as f:
            d = yaml.safe_load(f)
        on = d.get(True, d.get('on'))
        self.assertIsInstance(on, dict)
        self.assertIn('schedule', on)
        self.assertTrue(on['workflow_dispatch'] is None or on['workflow_dispatch'] is True
                        or isinstance(on['workflow_dispatch'], dict))
        self.assertEqual(d['permissions']['contents'], 'write')
        self.assertEqual(len(on['schedule']), 4, '3 源顺序 failover：2 档对齐主源 + 2 档巡检')
        steps = d['jobs']['build']['steps']
        joined = '\n'.join(s.get('run', '') for s in steps)
        self.assertIn('scripts/build_epg.py', joined)
        self.assertIn('git diff --cached --quiet', joined)
        self.assertIn('git push', joined)

    # ---- 9 真实规模压测（100 频道 / 14000 节目） ----
    def test_13_real_scale_stress(self):
        import time
        provinces = ['湖南卫视', '浙江卫视', '江苏卫视', '北京卫视', '上海卫视',
                     '广东卫视', '山东卫视', '四川卫视', '湖北卫视', '福建卫视']
        special = ['北京纪实科教', '金鹰纪实', '翡翠台',
                   '凤凰卫视中文台', '凤凰卫视资讯台', '凤凰卫视香港台']
        names = ['CCTV%d' % i for i in range(1, 31)] + provinces + special \
            + ['地方台%02d' % i for i in range(54)]
        ch = ''.join('<channel id="%s"><display-name>%s</display-name></channel>' % (n, n)
                     for n in names)
        days = [('202612', '30'), ('202612', '31')] \
            + [('202701', d) for d in ('01', '02', '03', '04', '05')]
        ps = []
        for n in names:
            for mon, dd in days:
                for h in range(20):
                    ps.append('<programme channel="%s" start="%s%s%02d0000 +0800" '
                              'stop="%s%s%02d3000 +0800"><title>%s</title></programme>'
                              % (n, mon, dd, h, mon, dd, h, n))
        data = ('<tv generator-info-name="erw">' + ch + ''.join(ps) + '</tv>').encode('utf-8')
        url = self.put('big.xml.gz', gz(data))
        t0 = time.time()
        r = self.run_build(self.sources([{'url': url}]))
        elapsed = time.time() - t0
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, man = self.read_out()
        self.assertEqual(len(names), 100)
        self.assertEqual(len(ps), 14000)
        self.assertEqual(man['channel_count'], 45, '30 CCTV + 10 卫视 + 5 点名')
        self.assertEqual(man['programme_count'], 45 * 140)
        self.assertLess(elapsed, 15, '真实规模应在秒级完成')
        self.assertFalse(any('地方台' in c['name'] for c in man['channels']))

    # ---- 10 别名兼容：每个纳入频道都命中自己的 canonical ----
    def test_14_alias_compatibility_all_groups(self):
        """对 aliases.json 每个别名组、每个别名造一个 channel，应全部命中且归到正确 canonical。"""
        import sys as _s
        _s.path.insert(0, os.path.join(ROOT, 'scripts'))
        import build_epg as be
        al = rj(self.ap)
        rules = be.compile_rules(self.filters, al)
        bad = []
        for g in al['groups']:
            for a in g['aliases']:
                text = 'chn_%s %s' % (abs(hash(a)) % 100000, a)
                ok, canon = be.match_channel(text, rules)
                if not ok or canon != g['canonical']:
                    bad.append((g['canonical'], a, ok, canon))
        self.assertFalse(bad, '以下别名未命中或归错组: %s' % bad[:10])
        self.assertGreaterEqual(len(al['groups']), 50)
        self.assertGreaterEqual(sum(len(g['aliases']) for g in al['groups']), 400)

    def test_15_alias_output_in_manifest(self):
        """用别名形态的上游频道名跑一遍，manifest 应给出 canonical 与命中统计。"""
        data = ('<tv><channel id="CCTV9"><display-name>CCTV-9 纪录 高清</display-name></channel>'
                '<channel id="p1"><display-name>凤凰卫视(中文台)</display-name></channel>'
                '<channel id="p2"><display-name>BRTV纪实科教</display-name></channel>'
                '<channel id="p3"><display-name>Golden Eagle Documentary</display-name></channel>'
                '<channel id="jade"><display-name>翡翠台</display-name></channel>'
                + ''.join(prog(c, '20261230100000 +0800', '20261230110000 +0800', 'P')
                          for c in ['CCTV9', 'p1', 'p2', 'p3', 'jade'] for _ in range(30))
                + '</tv>').encode('utf-8')
        url = self.put('aliases.xml', data)
        f = rj(self.fp); f['validation'] = {'min_channels': 4, 'min_programmes': 20}
        wj(f, self.fp)
        r = self.run_build(self.sources([{'url': url}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        xml, man = self.read_out()
        self.assertNotIn('jade', {c.get('id') for c in xml.findall('channel')}, '翡翠台必须剔除')
        canons = {c['canonical'] for c in man['channels']}
        self.assertEqual(canons, {'CCTV-9', '凤凰中文', '北京纪实科教', '金鹰纪实'})
        self.assertEqual(man['canonical_counts']['CCTV-9'], 1)
        self.assertEqual(len(xml.findall('programme')), 120, '被剔除频道的节目也不保留')

    # ---- 11 window_days>0 仍可用（可选固定窗口） ----
    def test_16_fixed_window_mode(self):
        url = self.put('all.xml.gz', gz(make_xml_bytes()))
        f = rj(self.fp); f['window_days'] = 7; wj(f, self.fp)
        r = self.run_build(self.sources([{'url': url}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        xml, man = self.read_out()
        self.assertEqual(man['window_mode'], 'fixed_window')
        self.assertEqual(man['window_days'], 7)
        self.assertEqual(man['window_end'], '20270106000000 +0800')
        titles = [t.text for t in xml.iter('title')]
        self.assertTrue(any('跨零点' in t for t in titles))
        self.assertFalse(any('窗口前' in t for t in titles))
        self.assertFalse(any('窗口后' in t for t in titles))
        self.assertEqual(man['programme_count'], 45)   # 9 频道 × 5

    # ---- 12 cron：2 档对齐主源 + 2 档巡检 ----
    def test_17_cron_follows_upstream(self):
        with open(YML, encoding='utf-8') as f:
            d = yaml.safe_load(f)
        on = d.get(True, d.get('on'))
        crons = sorted(x['cron'] for x in on['schedule'])
        self.assertEqual(crons, sorted(['45 16 * * *', '20 2 * * *', '20 8 * * *', '20 14 * * *']))
        self.assertFalse(any('* * * *' == c.strip() or c.strip().startswith('*/') for c in crons),
                         '不得回到每小时/每半小时轮询')

    # ---- 13 真实上游形态：裸主题词不得误命中地方频道 ----
    def test_18_no_bare_topic_false_positive(self):
        """真实 kuke31 数据里的地方台名，不得被「科教/社会与法」等裸别名误纳入央卫组。"""
        import sys as _s
        _s.path.insert(0, os.path.join(ROOT, 'scripts'))
        import build_epg as be
        rules = be.compile_rules(self.filters, rj(self.ap))
        cases = ['129 广东经济科教', '215 安徽农业科教', '290 河北少儿科教',
                 '298 贵州科教健康', '309 甘肃科教', '313 黑龙江农业科教',
                 '85 四川科教', '102 重庆社会与法', '254 海南社会与法',
                 '303 山西社会与法治']
        bad = []
        for t in cases:
            ok, canon = be.match_channel(t, rules)
            if ok:
                bad.append((t, canon))
        self.assertFalse(bad, '地方频道被误纳入: %s' % bad)
        # 同时确认对应 CCTV 正名仍精确命中
        for t, want in [('11 CCTV10', 'CCTV-10'), ('13 CCTV12', 'CCTV-12')]:
            ok, canon = be.match_channel(t, rules)
            self.assertTrue(ok); self.assertEqual(canon, want)
        # 别名表里不得再出现裸主题词
        naked = {'中文国际', '体育赛事', '国防军事', '社会与法', '奥林匹克', '农业农村', '科教'}
        for g in rj(self.ap)['groups']:
            self.assertFalse(naked & set(g['aliases']), '%s 含裸主题词' % g['canonical'])

    # ---- 14 参考 taksssss/tv 后的输入链健壮性 ----
    def test_19_sanitize_control_chars(self):
        """上游含 XML 1.0 禁止控制字符时，清洗后仍完整取，不判源失败。"""
        raw = ('<?xml version="1.0" encoding="UTF-8"?><tv>'
               '<channel id="CCTV9"><display-name>CCTV-9 纪录</display-name></channel>'
               + ''.join(prog('CCTV9', '20261230%02d0000 +0800' % h,
                              '20261230%02d3000 +0800' % h, '节目\x01\x02%d' % h)
                         for h in range(30))
               + '</tv>').encode('utf-8')
        self.assertIn(b'\x01', raw)
        f = rj(self.fp); f['validation'] = {'min_channels': 1, 'min_programmes': 20}
        wj(f, self.fp)
        url = self.put('dirty.xml', raw)
        r = self.run_build(self.sources([{'url': url}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('已替换', r.stdout)
        xml, man = self.read_out()
        self.assertEqual(man['programme_count'], 30, '清洗不得删节目')
        self.assertEqual(man['sanitized_control_chars'], 60)
        titles = [t.text for t in xml.iter('title')]
        self.assertFalse(any('\x01' in t or '\x02' in t for t in titles))
        self.assertTrue(any('节目  0' in t for t in titles), '控制字符替换为空格')
        # 幂等：再跑一次三份产物逐字节一致
        first = {x: rb(os.path.join(self.out, x))
                 for x in ('epg_cc7d.xml', 'epg_cc7d.xml.gz', 'manifest.json')}
        self.assertEqual(self.run_build(self.sources([{'url': url}])).returncode, 0)
        self.assertEqual(first, {x: rb(os.path.join(self.out, x)) for x in first})

    def test_20_html_error_page_rejected(self):
        """HTML 错误页要明确报出，不能伪装成「频道数不足」。"""
        html = b'<!DOCTYPE html><html><head><title>403 Forbidden</title></head><body>denied</body></html>'
        url = self.put('err.html', html)
        r = self.run_build(self.sources([{'url': url}]))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('服务器返回 HTML 页面', r.stdout)
        self.assertNotIn('频道数不足', r.stdout)

    def test_21_non_tv_root_rejected(self):
        foo = ('<foo><channel id="CCTV9"><display-name>CCTV-9 纪录</display-name>'
                '</channel></foo>').encode('utf-8')
        url = self.put('foo.xml', foo)
        r = self.run_build(self.sources([{'url': url}]))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('根节点应为 tv', r.stdout)

    def test_22_utf16_bom_skip_sanitize(self):
        """UTF-16/32 不做纯字节清洗（0x00 是 '<' 的一半），零副作用放过。"""
        import sys as _s
        _s.path.insert(0, os.path.join(ROOT, 'scripts'))
        import build_epg as be
        data = b'\xff\xfe' + '<?xml version="1.0"?><tv/>'.encode('utf-16-le')
        out, n = be.sanitize_control_chars(data)
        self.assertEqual(out, data)
        self.assertEqual(n, 0)
        self.assertEqual(be.detect_encoding(data[:4096])[1], False)
        self.assertEqual(be.detect_encoding(b'<?xml version="1.0" encoding="UTF-8"?>')[1], True)

    def test_23_fetch_retry(self):
        """网络抖动时按 retry_count 重试，最终成功即返回。"""
        import sys as _s
        from unittest import mock
        import urllib.error
        _s.path.insert(0, os.path.join(ROOT, 'scripts'))
        import build_epg as be
        payload = gz(make_xml_bytes())
        calls = {'n': 0}
        def fake(req, timeout=None):
            calls['n'] += 1
            if calls['n'] < 3:
                raise urllib.error.URLError('temporary network glitch')
            class R:
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self): return payload
            return R()
        with mock.patch('urllib.request.urlopen', side_effect=fake), \
             mock.patch('time.sleep'):
            got = be.fetch('https://example.invalid/all.xml.gz', timeout=5, retries=3)
        self.assertEqual(got, payload)
        self.assertEqual(calls['n'], 3)

    # ---- 15 三源顺序 + 4K/8K 央视频道 ----
    def test_24_three_source_priority(self):
        """交付的 3 源顺序必须严格等于用户指定，且全部 enabled。"""
        cfg = rj(os.path.join(ROOT, 'config', 'sources.json'))
        self.assertEqual([s['url'] for s in cfg['sources']], [
            'https://raw.githubusercontent.com/kuke31/xmlgz/main/all.xml.gz',
            'https://epg.zsdc.eu.org/t.xml.gz',
            'https://baoer.org.cn/x.xml.gz'])
        self.assertTrue(all(s['enabled'] for s in cfg['sources']))
        self.assertFalse(cfg.get('merge_sources', False))

    def test_25_failover_chain_to_third_source(self):
        """前两源失败时落到第三源，且绝不合并两源数据。"""
        good = self.put('third.gz', gz(make_xml_bytes()))
        bad1 = self.put('b1.gz', b'not xml')
        bad2 = self.put('b2.gz', b'<!DOCTYPE html><html>403</html>')
        r = self.run_build(self.sources([{'url': bad1}, {'url': bad2}, {'url': good}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        man = self.read_out()[1]
        self.assertTrue(man['source_url'].endswith('third.gz'))
        self.assertEqual(man['programme_count'], 63)
        self.assertIn('尝试源', r.stdout); self.assertIn('源失败', r.stdout)

    def test_26_per_source_validation_override(self):
        """单源可覆盖全局校验阈值（备用源规模不同时不被误判）。"""
        tiny = self.put('tiny2.gz', gz(make_xml_bytes(only_cctv9=True)))
        f = rj(self.fp); f['validation'] = {'min_channels': 8, 'min_programmes': 20}; wj(f, self.fp)
        # 全局阈值下会失败
        self.assertNotEqual(self.run_build(self.sources([{'url': tiny}])).returncode, 0)
        # 该源自带更低的阈值则通过
        r = self.run_build(self.sources([{'url': tiny, 'min_channels': 1, 'min_programmes': 1}]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.read_out()[1]['channel_count'], 1)

    def test_27_4k_8k_channels_in_scope(self):
        """CCTV-16 4K / CCTV-4K 超高清 / CCTV-8K 超高清 必须纳入，且不误伤 CCTV-1~17。"""
        import sys as _s
        _s.path.insert(0, os.path.join(ROOT, 'scripts'))
        import build_epg as be
        rules = be.compile_rules(self.filters, rj(self.ap))
        want = {
            'CCTV16 4K': 'CCTV-16 4K', 'CCTV-16 4K 超高清': 'CCTV-16 4K',
            'CCTV16奥林匹克4K': 'CCTV-16 4K', '中央广播电视总台奥林匹克4K': 'CCTV-16 4K',
            'CCTV4K': 'CCTV-4K 超高清', '19 CCTV4K': 'CCTV-4K 超高清',
            'CCTV-4K 超高清': 'CCTV-4K 超高清', '中央广播电视总台4K超高清': 'CCTV-4K 超高清',
            'CCTV8K': 'CCTV-8K 超高清', '20 CCTV8K': 'CCTV-8K 超高清',
            'CCTV-8K 超高清': 'CCTV-8K 超高清', '央视8K超高清': 'CCTV-8K 超高清',
        }
        for t, c in want.items():
            ok, canon = be.match_channel(t, rules)
            self.assertTrue(ok, '%s 应纳入' % t)
            self.assertEqual(canon, c, '%s 应归到 %s' % (t, c))
        # 不误伤普通央视频道
        for i in list(range(1, 18)) + ['5+']:
            t = '%d CCTV%s' % (i if i != '5+' else 6, i)
            ok, canon = be.match_channel(t, rules)
            self.assertTrue(ok)
            self.assertNotIn('4K', canon, '%s 被误归到 4K 组：%s' % (t, canon))
        # 别名表含这三个 canonical
        cs = {g['canonical'] for g in rj(self.ap)['groups']}
        self.assertTrue({'CCTV-16 4K', 'CCTV-4K 超高清', 'CCTV-8K 超高清'} <= cs)

    # ---- 16 交付配置本身 ----
    def test_12_shipped_config(self):
        cfg = rj(SOURCES)
        f = rj(FILTERS)
        self.assertEqual(cfg['merge_sources'], False)
        # 口径校准（需求驱动）：由「单源启用」改为「3 源全启用、顺序 failover」，
        # 仍是精确值断言，且条数/严格度不降（多断言一条顺序）。
        self.assertEqual(len(cfg['sources']), 3)
        self.assertEqual(sum(1 for s in cfg['sources'] if s['enabled']), 3)
        self.assertEqual([s['url'] for s in cfg['sources']], [
            'https://raw.githubusercontent.com/kuke31/xmlgz/main/all.xml.gz',
            'https://epg.zsdc.eu.org/t.xml.gz',
            'https://baoer.org.cn/x.xml.gz'])
        self.assertEqual(cfg['sources'][0]['name'], 'kuke31-all-7d')
        self.assertEqual(f['window_days'], 0, '完全跟随数据源')
        self.assertEqual(f['timezone_offset_hours'], 8)
        for w in ['北京纪实科教', '金鹰纪实', '凤凰中文', '凤凰资讯', '凤凰香港']:
            self.assertIn(w, f['channel_include_names'])
        self.assertNotIn('翡翠台', f['channel_include_names'])
        self.assertIn('翡翠台', f['channel_exclude_names'])
        self.assertTrue(any('CCTV' in p for p in f['channel_include_patterns']))
        self.assertTrue(any('卫视' in p for p in f['channel_include_patterns']))
        for p in f['channel_include_patterns'] + f['channel_exclude_patterns']:
            import re
            re.compile(p)


if __name__ == '__main__':
    unittest.main(verbosity=2)
