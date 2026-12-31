#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EPG 央卫裁剪器 —— GitHub Actions 专用，零第三方依赖（仅 Python 标准库）。

职责：
  1. 按 config/sources.json 中 enabled 的顺序，逐个尝试数据源；
     取「第一个成功下载 + 成功解析 + 通过校验」的源，**绝不合并多个源**（避免混写/先到先得）。
  2. 按 config/filters.json（范围规则）与 config/aliases.json（别名兼容表）判定频道。
  3. **时间完全跟随数据源**：window_days=0（默认）时，纳入频道的节目一条不裁，源给几天就取几天；
     window_days>0 时才按北京时间窗口裁剪（保留跨零点交叠）。
  4. 输出 output/epg_cc7d.xml、output/epg_cc7d.xml.gz、output/manifest.json，
     全部由数据唯一决定（gzip 固定 mtime），上游不变则字节完全不变，Actions 不会产生空提交。
  5. 任何一个源都失败时：非零退出且不改动已有 output（保留上次有效文件）。

本地调试：python3 scripts/build_epg.py --config ... --filters ... --aliases ... --out-dir ...
          URL 可写 file:///绝对路径 或普通本地路径。
"""
import argparse
import copy
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET

UA = 'EPG-7D-Builder/2.0 (+GitHub Actions)'
TIME_RE = re.compile(r'^(\d{14})(?:\s*([+-]\d{4}))?$')
STRIP_CHARS = re.compile(r'[\s\-_·.,:：/\\()\[\]【】<>「」“”"\'|]')
STRIP_WORDS = re.compile(r'(高清|标清|超清|高清频道|4k|8k|uhd|hd|sd|频道|channel)', re.I)


def log(msg):
    print('[epg7d] ' + msg, flush=True)


def load_json(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


# ---------------- 下载 ----------------

def fetch(url, timeout=90, retries=3):
    """返回原始字节；支持 http(s):// 与 file:// / 本地路径。

    参考 taksssss/tv 的 curl --retry：网络抖动/短时 5xx 时重试，带短退避；
    本地文件与 file:// 不重试（无网络不确定性）。重试只影响下载，不影响裁剪语义。
    """
    if url.startswith('file://'):
        url = url[7:]
    if not re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', url):
        with open(url, 'rb') as f:
            return f.read()
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Accept': '*/*',
        'Cache-Control': 'no-cache',
    })
    import time
    last = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:                   # noqa: BLE001 - 逐次重试，最终抛出
            last = e
            if attempt < retries:
                log('  下载第 %d 次失败（%s: %s），1 秒后重试' % (attempt, type(e).__name__, e))
                time.sleep(1)
    raise last


def decompress(raw):
    """按 gzip 魔数判断；非 gzip 原样返回。"""
    if raw[:2] == b'\x1f\x8b':
        return gzip.decompress(raw)
    return raw


# ---------------- 输入规范化（参考 taksssss/tv 的 Sanitize control characters） ----------------

XML10_FORBIDDEN = bytes(range(9)) + bytes([11, 12]) + bytes(range(14, 32))
SANITIZE_TABLE = bytes(0x20 if c in XML10_FORBIDDEN else c for c in range(256))
BOM_ENCODINGS = (
    (b'\xff\xfe\x00\x00', 'utf-32'), (b'\x00\x00\xfe\xff', 'utf-32'),
    (b'\xff\xfe', 'utf-16'), (b'\xfe\xff', 'utf-16'),
    (b'\xef\xbb\xbf', 'utf-8-sig'),
)


def detect_encoding(header):
    """返回 (编码名, 是否可做纯字节级控制字符清洗)。"""
    for bom, enc in BOM_ENCODINGS:
        if header.startswith(bom):
            return enc, enc in ('utf-8', 'utf-8-sig')
    m = re.match(rb'<\?xml\s+[^?]*encoding\s*=\s*["\']([^"\']+)["\']', header)
    name = m.group(1).decode('ascii', 'replace').lower() if m else 'utf-8'
    # 纯字节级替换仅对 UTF-8 / ASCII 兼容编码安全：多字节序列的续字节均 >= 0x80，
    # 不会与 0x00-0x1F 冲突；UTF-16/32 的 '<' 含 0x00，必须整段跳过。
    safe = name in ('utf-8', 'utf8', 'us-ascii', 'ascii', 'iso-8859-1', 'latin-1', 'gb18030', 'gbk', 'gb2312')
    return name, safe


def sanitize_control_chars(data):
    """把 XML 1.0 禁止的控制字符替换为空格，返回 (bytes, 替换数)。

    参考 taksssss/tv 2026-12-06 的「Sanitize control characters in all EPG files」：
    真实 EPG 源会出现非法控制字符，ElementTree 会直接 ParseError，
    导致这次更新被整体判为源失败、静默错过当天数据。
    仅在 UTF-8/ASCII 兼容编码下做纯字节替换（零编码转换、零副作用），
    UTF-16/32 与 BOM16/32 原样放过由 ElementTree 自行解码。
    """
    enc, safe = detect_encoding(data[:4096])
    if not safe:
        return data, 0
    cleaned = data.translate(SANITIZE_TABLE)
    if cleaned == data:
        return data, 0
    # 精确计数：比较替换前后各非法字节的出现次数
    n = sum(data.count(bytes([c])) - cleaned.count(bytes([c])) for c in XML10_FORBIDDEN)
    return cleaned, n


# ---------------- 时间 ----------------

def parse_xmltv_time(text, default_offset_hours=8):
    """'20261230013000 +0800' / '20261230013000' -> aware datetime。"""
    if not text:
        return None
    m = TIME_RE.match(text.strip())
    if not m:
        return None
    off = m.group(2)
    if off is None:
        sign = '+' if default_offset_hours >= 0 else '-'
        off = '%s%02d%02d' % (sign, abs(default_offset_hours), 0)
    try:
        return dt.datetime.strptime(m.group(1) + ' ' + off, '%Y%m%d%H%M%S %z')
    except ValueError:
        return None


def make_window(days, offset_hours, now=None):
    """以配置的时区「今天 00:00」为起点，长度 days 天；days<=0 返回 (None, None)。"""
    if days <= 0:
        return None, None
    tz = dt.timezone(dt.timedelta(hours=offset_hours))
    n = (now or dt.datetime.now(tz)).astimezone(tz)
    start = dt.datetime(n.year, n.month, n.day, tzinfo=tz)
    return start, start + dt.timedelta(days=days)


def overlaps(elem, win_start, win_end, default_offset_hours):
    if win_start is None:
        return True                      # 完全取：源给几天就取几天
    st = parse_xmltv_time(elem.get('start'), default_offset_hours)
    if st is None:
        return False
    en = parse_xmltv_time(elem.get('stop'), default_offset_hours) or st
    # 与 [win_start, win_end) 有交叠即保留（跨零点正在播的节目不会丢）
    return st.astimezone(win_start.tzinfo) < win_end and en.astimezone(win_start.tzinfo) > win_start


# ---------------- 频道匹配（含别名兼容） ----------------

def normalize(text):
    """别名归一：小写 + 去标点空白(保留 + 以区分 CCTV-5 / CCTV-5+) + 去画质/频道等修饰词。"""
    t = (text or '').lower()
    t = STRIP_WORDS.sub('', t)
    return STRIP_CHARS.sub('', t)


def channel_text(elem):
    """匹配文本 = channel id + 所有 display-name 拼接。"""
    parts = [elem.get('id') or '']
    for dn in elem.findall('display-name'):
        parts.append(dn.text or '')
    return ' '.join(parts)


def compile_rules(filters, aliases):
    inc_pat = [re.compile(p) for p in filters.get('channel_include_patterns', [])]
    exc_pat = [re.compile(p) for p in filters.get('channel_exclude_patterns', [])]
    inc_names = [str(n) for n in filters.get('channel_include_names', [])]
    exc_names = [str(n) for n in filters.get('channel_exclude_names', [])]
    priority = []
    for p in aliases.get('priority_patterns', []):
        canon = str(p.get('canonical') or '').strip()
        pats = [re.compile(x) for x in p.get('patterns', []) if str(x).strip()]
        if canon and pats:
            priority.append((canon, pats))
    priority_canons = {c for c, _ in priority}
    groups = []
    for g in aliases.get('groups', []):
        canon = str(g.get('canonical') or '').strip()
        # 专名组的区分信息在 4k/8k/超高清 修饰词里，而 normalize 恰会去掉它们，
        # 归一后必然退化成 cctv/央视 这类裸词并误命中全系列 —— 这类组只由 priority_patterns
        # 在原始文本上判定，不进归一别名层（系统性隔离，而非逐条打补丁）。
        if canon in priority_canons:
            continue
        al = [str(a) for a in g.get('aliases', []) if str(a).strip()]
        if canon and al:
            nals = [normalize(a) for a in al]
            nals = [a for a in nals if a]
            if nals:
                groups.append((canon, nals))
    # 按最长别名降序：cctv10 先于 cctv1、cctv5+ 先于 cctv5、
    # 「北京纪实科教」先于「科教」、「卡酷少儿卫视」先于「少儿」，避免子串误命中
    groups.sort(key=lambda g: max(len(a) for a in g[1]), reverse=True)
    return {'inc_pat': inc_pat, 'exc_pat': exc_pat,
            'inc_names': inc_names, 'exc_names': exc_names,
            'groups': groups, 'priority': priority}


def match_channel(text, rules):
    """返回 (是否纳入, canonical 名)。canonical 用于 manifest 核对别名命中。"""
    r = rules
    raw = text or ''
    if any(p.search(raw) for p in r['exc_pat']):
        return False, None
    if any(n in raw for n in r['exc_names']):
        return False, None

    # 0) 优先正则：原始文本判定，保留 4k/8k/超高清 修饰词（专名优先于裸 CCTV 兜底）
    for canon, pats in r['priority']:
        if any(p.search(raw) for p in pats):
            return True, canon
    norm = normalize(raw)
    # 1) 别名表优先：每个纳入范围的频道都配有别名组
    for canon, nals in r['groups']:
        if any(a in norm for a in nals):
            return True, canon
    # 2) 范围正则（央卫大类兜底）
    if any(p.search(raw) for p in r['inc_pat']):
        return True, raw.strip()
    # 3) 子串规则
    if any(n in raw for n in r['inc_names']):
        return True, raw.strip()
    return False, None


# ---------------- 解析与裁剪 ----------------

def iter_root(data):
    """返回 (tv 属性, 根节点名)。根节点名用于拒绝 HTML 错误页/异常根节点。"""
    src = io.BytesIO(data)
    ctx = ET.iterparse(src, events=('start', 'end'))
    _, root = next(ctx)
    attrib, tag = dict(root.attrib), root.tag
    del ctx, root, src
    return attrib, tag


def collect_channels(data, rules):
    """第一遍：扫 <channel>，建立保留 id 集合与命中明细。"""
    src = io.BytesIO(data)
    ctx = ET.iterparse(src, events=('start', 'end'))
    _, root = next(ctx)
    keep_ids, kept, seen = set(), [], []
    for ev, el in ctx:
        if ev != 'end':
            continue
        if el.tag == 'channel':
            text = channel_text(el)
            cid = el.get('id') or ''
            ok, canon = match_channel(text, rules)
            if cid and ok:
                keep_ids.add(cid)
                kept.append(copy.deepcopy(el))
                seen.append({'id': cid, 'name': text.strip(), 'canonical': canon})
            el.clear()
            root.clear()
    return keep_ids, kept, seen


def collect_programmes(data, keep_ids, win_start, win_end, default_offset_hours):
    """第二遍：扫 <programme>，只留保留频道；时间按 window 交叠或完全取。"""
    src = io.BytesIO(data)
    ctx = ET.iterparse(src, events=('start', 'end'))
    _, root = next(ctx)
    kept, stamps = [], []
    for ev, el in ctx:
        if ev != 'end':
            continue
        if el.tag == 'programme':
            if el.get('channel') in keep_ids and overlaps(el, win_start, win_end, default_offset_hours):
                kept.append(copy.deepcopy(el))
                for key in ('start', 'stop'):
                    t = parse_xmltv_time(el.get(key), default_offset_hours)
                    if t:
                        stamps.append(t)
            el.clear()
            root.clear()
    return kept, stamps


def strip_generator(root_attrib, source_name):
    a = dict(root_attrib)
    a.pop('generator-info-url', None)
    a['generator-info-name'] = 'epg7d | %s' % source_name
    return a


def build_xml(root_attrib, channels, programmes):
    tv = ET.Element('tv', root_attrib)
    for c in channels:
        tv.append(c)
    for p in programmes:
        tv.append(p)
    try:
        ET.indent(tv, space='  ')
    except AttributeError:      # Python < 3.9
        pass
    return ET.tostring(tv, encoding='utf-8', xml_declaration=True)


def gzip_bytes(data):
    buf = io.BytesIO()
    with gzip.GzipFile(filename='', mode='wb', fileobj=buf, mtime=0, compresslevel=9) as f:
        f.write(data)
    return buf.getvalue()


# ---------------- 单源处理 ----------------

def try_source(source, filters, rules, win_start, win_end):
    name = source.get('name') or source.get('url', '?')
    url = source.get('url', '')
    if not url:
        raise RuntimeError('源 %s 缺少 url' % name)
    log('尝试源: %s -> %s' % (name, url))
    raw = fetch(url, timeout=int(source.get('timeout_seconds', 90)),
                retries=int(source.get('retry_count', 3)))
    data = decompress(raw)
    if not data.lstrip().startswith(b'<'):
        raise RuntimeError('下载内容不是 XML（前 32 字节: %r）' % data[:32])
    # HTML 错误页（403/防盗链/维护页）明确拒绝，不让其落到「频道数不足」的误导性报错
    if re.search(rb'<!DOCTYPE\s+html|<html[\s>]', data[:4096], re.I):
        raise RuntimeError('服务器返回 HTML 页面（可能存在访问限制）')
    data, sanitized = sanitize_control_chars(data)
    if sanitized:
        log('  已替换 %d 个 XML 1.0 禁止的控制字符' % sanitized)
    root_attrib, root_tag = iter_root(data)
    if root_tag != 'tv':
        raise RuntimeError('根节点应为 tv，实际为 %s' % (root_tag or '空'))
    off = int(filters.get('timezone_offset_hours', 8))
    keep_ids, channels, seen = collect_channels(data, rules)
    programmes, stamps = collect_programmes(data, keep_ids, win_start, win_end, off)

    v = filters.get('validation', {})
    # 单个源可覆盖全局阈值（多源规模差异），缺省沿用全局
    min_ch = int(source.get('min_channels', v.get('min_channels', 20)))
    min_pr = int(source.get('min_programmes', v.get('min_programmes', 500)))
    if len(channels) < min_ch:
        raise RuntimeError('频道数不足: %d < %d' % (len(channels), min_ch))
    if len(programmes) < min_pr:
        raise RuntimeError('节目数不足: %d < %d' % (len(programmes), min_pr))

    days = int(filters.get('window_days', 0))
    log('  频道 %d / 节目 %d，时间模式: %s' % (
        len(channels), len(programmes),
        '完全跟随数据源（不裁时间）' if days <= 0 else
        '窗口 %s ~ %s' % (win_start.strftime('%Y-%m-%d %H:%M %z'),
                        win_end.strftime('%Y-%m-%d %H:%M %z'))))
    # 别名命中核对（软校验：只打印）
    unaliased = [s for s in seen if s['canonical'] == s['name']]
    if unaliased:
        log('  经范围规则命中（未走别名表）: %d 个' % len(unaliased))

    xml = build_xml(strip_generator(root_attrib, name), channels, programmes)
    gz = gzip_bytes(xml)
    tz = dt.timezone(dt.timedelta(hours=off))
    first = min(stamps).astimezone(tz) if stamps else None
    last = max(stamps).astimezone(tz) if stamps else None
    coverage_days = ((last.date() - first.date()).days + 1) if first and last else 0

    manifest = {
        'schema': 2,
        'source_name': name,
        'source_url': url,
        'window_days': days if days > 0 else None,
        'window_mode': 'full_follow_source' if days <= 0 else 'fixed_window',
        'timezone_offset_hours': off,
        'window_start': win_start.strftime('%Y%m%d%H%M%S %z') if win_start else None,
        'window_end': win_end.strftime('%Y%m%d%H%M%S %z') if win_end else None,
        'coverage_days': coverage_days,
        'coverage_first': first.strftime('%Y%m%d%H%M%S %z') if first else None,
        'coverage_last': last.strftime('%Y%m%d%H%M%S %z') if last else None,
        'channel_count': len(channels),
        'programme_count': len(programmes),
        'sanitized_control_chars': sanitized,
        'channels': sorted(seen, key=lambda x: (x['canonical'], x['id'])),
        'canonical_counts': {c: sum(1 for s in seen if s['canonical'] == c)
                             for c in sorted({s['canonical'] for s in seen})},
        'sha256_xml': hashlib.sha256(xml).hexdigest(),
        'sha256_gz': hashlib.sha256(gz).hexdigest(),
        'files': ['epg_cc7d.xml', 'epg_cc7d.xml.gz', 'manifest.json'],
    }
    return {'xml': xml, 'gz': gz, 'manifest': manifest}


# ---------------- 主流程 ----------------

def main(argv=None):
    ap = argparse.ArgumentParser(description='EPG 央卫裁剪器')
    ap.add_argument('--config', default='config/sources.json')
    ap.add_argument('--filters', default='config/filters.json')
    ap.add_argument('--aliases', default='config/aliases.json')
    ap.add_argument('--out-dir', default='output')
    ap.add_argument('--now', default=None, help='测试用：固定"今天" YYYY-MM-DD（北京时间）')
    args = ap.parse_args(argv)

    cfg = load_json(args.config)
    filters = load_json(args.filters)
    aliases = load_json(args.aliases)
    rules = compile_rules(filters, aliases)

    now = None
    if args.now:
        tz = dt.timezone(dt.timedelta(hours=int(filters.get('timezone_offset_hours', 8))))
        now = dt.datetime.strptime(args.now, '%Y-%m-%d').replace(tzinfo=tz)
    win_start, win_end = make_window(
        int(filters.get('window_days', 0)),
        int(filters.get('timezone_offset_hours', 8)), now)

    sources = [s for s in cfg.get('sources', []) if s.get('enabled', False)]
    if not sources:
        log('ERROR: config/sources.json 中没有 enabled=true 的源')
        return 2
    if cfg.get('merge_sources', False):
        log('WARN: merge_sources=true 不受支持（避免多源混写），按「首个成功源」处理')

    result, errors = None, []
    for s in sources:
        try:
            result = try_source(s, filters, rules, win_start, win_end)
            log('采用源: %s' % (s.get('name') or s.get('url')))
            break
        except Exception as e:                       # noqa: BLE001 - 逐源容错，失败即换下一个
            msg = '%s: %s: %s' % (s.get('name') or '?', type(e).__name__, e)
            log('  源失败 -> ' + msg)
            errors.append(msg)

    if result is None:
        log('ERROR: 全部 %d 个源均失败，保留已有 output 不改动' % len(sources))
        for m in errors:
            log('  ' + m)
        return 1

    os.makedirs(args.out_dir, exist_ok=True)
    paths = {
        'epg_cc7d.xml': result['xml'],
        'epg_cc7d.xml.gz': result['gz'],
        'manifest.json': (json.dumps(result['manifest'], ensure_ascii=False,
                                     indent=2, sort_keys=True) + '\n').encode('utf-8'),
    }
    for fn, content in paths.items():
        p = os.path.join(args.out_dir, fn)
        with open(p, 'wb') as f:
            f.write(content)
        log('写出 %s (%d B)' % (p, len(content)))
    m = result['manifest']
    log('完成：channel=%d programme=%d coverage_days=%s sha256_gz=%s' % (
        m['channel_count'], m['programme_count'], m['coverage_days'], m['sha256_gz'][:16]))
    # 非致命陈旧告警（参考 taksssss/tv 的 3 天未更新检查）：
    # 上游若停更，输出仍是上次有效数据，只打日志，不改退出码、不覆盖 output。
    if m['coverage_last']:
        last = parse_xmltv_time(m['coverage_last'], m['timezone_offset_hours'])
        if last:
            tz = dt.timezone(dt.timedelta(hours=m['timezone_offset_hours']))
            today = dt.datetime.now(tz).date()
            age = (today - last.astimezone(tz).date()).days
            if age >= 3:
                log('WARN: 上游数据可能已停更，覆盖截止 %s，距今 %d 天（输出仍为源内实际数据）'
                    % (m['coverage_last'], age))
    return 0


if __name__ == '__main__':
    sys.exit(main())
