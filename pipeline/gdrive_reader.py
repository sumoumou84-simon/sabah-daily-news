#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sabah Daily News — Google Drive Markdown Input Reader & Parser
Architecture: Meta AI → Google Drive → GitHub Actions → Gemini → Sabah Daily News

Features:
- Locates today's Markdown news file in Google Drive by Asia/Kuala_Lumpur calendar date.
- Configurable file naming patterns (never hardcoded to a single static pattern).
- Configurable folder ID via config or environment variables.
- Dual authentication methods for GitHub Actions:
  1) OAuth 2.0 Refresh Token (GDRIVE_REFRESH_TOKEN, GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET)
  2) Service Account Key JSON (GDRIVE_SERVICE_ACCOUNT_KEY / GDRIVE_CREDENTIALS_JSON)
  3) Local filesystem fallback (GDRIVE_LOCAL_FILE_OVERRIDE / data/gdrive_inputs/) for offline runs.
- Read-only on Drive: preserves original files without modification.
- Saves traceable local input snapshots to reports/gdrive_snapshots/.
- Robust Markdown parser supporting variable news counts, multiline bodies, sources, links,
  and distinguishing between active news and future event forecasts.
- Zero external third-party dependencies (pure standard library: urllib.request, json, re, os).
- Fail-closed: missing, empty, or unreadable input halts cleanly without destroying production news.
"""

import os
import sys
import re
import json
import time
import hashlib
import logging
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field, asdict

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from collectors.base import RawArticle

logger = logging.getLogger("pipeline.gdrive_reader")
MYT = timezone(timedelta(hours=8))


SPORTS_CATEGORY_KEYWORDS = [
    "足球", "u16", "u17", "u18", "u19", "u20", "u23", "青年队", "迎战", "关岛", "大胜",
    "亚少杯", "亚青赛", "亚洲杯", "世界杯", "世预赛", "超级联赛", "进球", "球赛", "胜关岛",
    "国足", "马来虎", "射门", "点球", "角球", "足总", "足协", "足球赛", "绿茵", "球星",
    "前锋", "后卫", "门将", "英超", "欧冠", "西甲", "德甲", "意甲", "法甲", "羽球",
    "羽毛球", "钦庆", "世界排名", "跃升", "连夺两冠", "大师赛", "公开赛", "总决赛",
    "赖沛君", "许邦荣", "男双", "混双", "女双", "男单", "女单", "双打", "单打",
    "李梓嘉", "谢定峰", "苏伟译", "跳杀", "汤杯", "尤杯", "苏迪曼杯", "全英赛",
    "世锦赛", "大马混双", "大马男双", "大马女双", "友谊赛", "田径", "跳水", "游泳",
    "乒乓", "篮球", "网球", "排球", "藤球", "奥运"
]


_LEADING_LIST_INDEX_RE = re.compile(
    r'^(?:'
    r'\[\d{1,2}\]|【\d{1,2}】|\(\d{1,2}\)|（\d{1,2}）|'
    r'\d{1,2}(?:[\.\:：](?!\d)|[、\)）]|\s+-\s+)'
    r')\s*'
)

_CATEGORY_NAMES_PATTERN = r'(?:沙巴山打根|沙巴|全国新闻|全国|体育新闻|体育|综合新闻|综合)'
_EXPLICIT_INDEX_PATTERN = r'(?:\[\d{1,2}\]|【\d{1,2}】|\d{1,2}(?:[\.\:：](?!\d)|[、\)）]))'
_CATEGORY_PREFIX_RE = re.compile(
    rf'^(?:'
    rf'(?:\[{_CATEGORY_NAMES_PATTERN}\]|【{_CATEGORY_NAMES_PATTERN}】)\s*(?:{_EXPLICIT_INDEX_PATTERN})?|'
    rf'{_CATEGORY_NAMES_PATTERN}\s*{_EXPLICIT_INDEX_PATTERN}'
    rf')[\.\、\:：\s\-]*(.+)$'
)


def strip_leading_heading_prefix(text: str) -> str:
    """剥离 Markdown 标题符号与显式列表序号前缀，但保留标题开头的年份/数量数字（如 2027 年、16 岁、3.5 亿）"""
    t = (text or "").strip()
    for _ in range(3):
        prev = t
        t = re.sub(r'^[#\s\-\*•]+', '', t).strip()
        t = _LEADING_LIST_INDEX_RE.sub('', t).strip()
        if t == prev:
            break
    return t


def strip_title_brackets(title: str) -> str:
    """剥离新闻标题首尾的方括号、中文括号、书名号及多余序号前缀，同时保留标题开头的年份/数字"""
    t = (title or "").strip()
    for _ in range(5):
        prev = t
        t = strip_leading_heading_prefix(t)
        if (t.startswith("[") and t.endswith("]")) or \
           (t.startswith("【") and t.endswith("】")) or \
           (t.startswith("(") and t.endswith(")")) or \
           (t.startswith("（") and t.endswith("）")) or \
           (t.startswith("《") and t.endswith("》")):
            t = t[1:-1].strip()
        t = re.sub(r'^[\[【\(（《\s]+', '', t)
        t = re.sub(r'[\]】\)）》\s]+$', '', t)
        if t == prev:
            break
    return t.strip()


def normalize_event_core_title(title: str) -> str:
    """提取活动核心标题，去除标签、括号与标点符号用于去重相似度比对"""
    t = re.sub(r'\[.*?\]|【.*?】|\(.*?\)|（.*?）', '', title or '')
    t = re.sub(r'[^\w\u4e00-\u9fff]+', '', t.lower())
    return t.strip()


def compute_event_similarity(ev1_title: str, ev2_title: str) -> float:
    """计算两活动标题相似度"""
    t1 = normalize_event_core_title(ev1_title)
    t2 = normalize_event_core_title(ev2_title)
    if not t1 or not t2:
        return 0.0
    if t1 == t2 or t1 in t2 or t2 in t1:
        return 1.0
    import difflib
    return difflib.SequenceMatcher(None, t1, t2).ratio()


def parse_date_range(raw_date_str: str, default_date: str) -> Tuple[str, str]:
    """
    解析活动起始与结束日期（ISO 格式 YYYY-MM-DD）。
    若为单日活动，结束日期等于起始日期。
    """
    if not raw_date_str:
        return default_date, default_date

    def_year = default_date.split("-")[0] if "-" in default_date else "2026"

    # 1. 查找所有 ISO 格式 20XX-MM-DD
    iso_matches = re.findall(r'20\d\d-\d{2}-\d{2}', raw_date_str)
    if len(iso_matches) >= 2:
        return iso_matches[0], iso_matches[1]

    # 2. 匹配中文日期模式，如 11月14日到11月26日 / 11月14日 - 11月16日 / 11/14 - 11/16
    zh_matches = re.findall(r'(?:(\d{4})[年\-\/\.])?\s*(\d{1,2})[月\-\/\.]\s*(\d{1,2})[日号]?', raw_date_str)
    if len(zh_matches) >= 2:
        y1 = zh_matches[0][0] or def_year
        m1 = int(zh_matches[0][1])
        d1 = int(zh_matches[0][2])
        y2 = zh_matches[1][0] or y1
        m2 = int(zh_matches[1][1])
        d2 = int(zh_matches[1][2])
        return f"{y1}-{m1:02d}-{d1:02d}", f"{y2}-{m2:02d}-{d2:02d}"
    elif len(zh_matches) == 1:
        y1 = zh_matches[0][0] or def_year
        m1 = int(zh_matches[0][1])
        d1 = int(zh_matches[0][2])
        start_d = f"{y1}-{m1:02d}-{d1:02d}"
        m_end_day = re.search(r'[到至\-\—\~]\s*(\d{1,2})[日号]?', raw_date_str)
        if m_end_day:
            try:
                d2 = int(m_end_day.group(1))
                if d2 >= d1:
                    return start_d, f"{y1}-{m1:02d}-{d2:02d}"
            except Exception:
                pass
        if "为期" in raw_date_str:
            try:
                st_dt = datetime.strptime(start_d, "%Y-%m-%d").date()
                if re.search(r'为期(?:约)?(?:一|1)\s*个?月', raw_date_str):
                    return start_d, (st_dt + timedelta(days=30)).strftime("%Y-%m-%d")
                m_months = re.search(r'为期(?:约)?(\d+)\s*个?月', raw_date_str)
                if m_months:
                    return start_d, (st_dt + timedelta(days=int(m_months.group(1)) * 30)).strftime("%Y-%m-%d")
                m_days = re.search(r'为期(?:约)?(\d+)\s*(?:天|日)', raw_date_str)
                if m_days:
                    return start_d, (st_dt + timedelta(days=int(m_days.group(1)))).strftime("%Y-%m-%d")
                m_weeks = re.search(r'为期(?:约)?(\d+)\s*周', raw_date_str)
                if m_weeks:
                    return start_d, (st_dt + timedelta(weeks=int(m_weeks.group(1)))).strftime("%Y-%m-%d")
            except Exception:
                pass
        return start_d, start_d

    if iso_matches:
        return iso_matches[0], iso_matches[0]

    return default_date, default_date


def extract_event_keywords(text: str) -> set:
    """提取关键词集合，过滤掉无区分度的通用停用词"""
    if not text:
        return set()
    stopwords = {
        "活动", "举办", "沙巴", "山打根", "山打", "打根", "社区", "进行", "今日", "明日", "昨日",
        "时间", "地点", "主办", "单位", "官方", "通告", "预报", "通知", "公布",
        "市民", "参与", "出席", "现场", "2026", "2025", "acara", "program",
        "sandakan", "sabah", "rasmi", "notis", "大马", "市区", "提供", "包括",
        "相关", "前往", "欢迎", "人士", "民众", "大家", "各界", "详情", "联络"
    }
    en_words = re.findall(r'[a-zA-Z]{3,}', text.lower())
    zh_words = re.findall(r'[\u4e00-\u9fff]{2,}', text)
    keywords = set()
    for w in en_words:
        if w not in stopwords:
            keywords.add(w)
    for w in zh_words:
        if w not in stopwords:
            keywords.add(w)
            if len(w) >= 4:
                for i in range(len(w) - 1):
                    sub = w[i:i+2]
                    if sub not in stopwords and len(sub) >= 2:
                        keywords.add(sub)
    return keywords


def is_placeholder_location(loc: str) -> bool:
    """判断是否为非具体占位地点（如'待定'、'以主办单位公布地点为准'等）"""
    l = re.sub(r'[^\w\u4e00-\u9fff]+', '', (loc or '').lower())
    return not l or l in ['以主办单位公布为准', '以主办单位公布地点为准', '待定', 'tba', 'tbd', '未定', '现场公布', '官方公布为准']


def check_location_overlap(loc1: str, loc2: str) -> bool:
    """检查两个地点是否有地标关键词重叠（如 Harbour Mall、RDC 等）"""
    if is_placeholder_location(loc1) or is_placeholder_location(loc2):
        return False
    l1_clean = loc1.strip().lower()
    l2_clean = loc2.strip().lower()

    # 1. 常见重点地标直接比对
    special_locs = [
        'rdc', 'sepilok', '西必洛', 'harbour', 'mall', 'hakka', '客家',
        'sejati', 'kim fung', '金凤', 'hdok', 'mps', 'pasar', '巴刹',
        '大草场', '草场', '中华商会', '雨林探索中心'
    ]
    for sp in special_locs:
        if sp in l1_clean and sp in l2_clean:
            return True

    # 2. 关键词交集
    kw1 = extract_event_keywords(loc1)
    kw2 = extract_event_keywords(loc2)
    return len(kw1.intersection(kw2)) > 0


def check_core_terms_overlap(ev1: Dict[str, Any], ev2: Dict[str, Any]) -> bool:
    """检查两活动的核心标题与内容关键词重叠"""
    t1 = f"{ev1.get('name', '')} {ev1.get('desc', '')}"
    t2 = f"{ev2.get('name', '')} {ev2.get('desc', '')}"
    kw1 = extract_event_keywords(t1)
    kw2 = extract_event_keywords(t2)
    common = kw1.intersection(kw2)
    return len(common) > 0


def is_same_event_record(ev1: Dict[str, Any], ev2: Dict[str, Any]) -> bool:
    """
    按（起始日期 + 地点关键词/核心词重叠/核心标题相似度）综合去重判定是否为同一活动：
    1. 若起始日期（start_date）相同：
       - 地点关键词（如 Harbour Mall、RDC、客家公会等）重叠，即判定为同一活动；
       - 或核心词（如 义肢、市集、义诊、马拉松等）重叠，即判定为同一活动；
       - 或核心标题相似度 >= 0.50，即判定为同一活动。
    2. 若起始日期未严格对齐，但核心标题相似度极高 (>= 0.85)，亦视为同一活动。
    """
    d1 = ev1.get("full_date") or ev1.get("date") or ""
    d2 = ev2.get("full_date") or ev2.get("date") or ""
    sim = compute_event_similarity(ev1.get("name", ""), ev2.get("name", ""))

    if d1 and d2 and d1 == d2:
        loc1 = ev1.get("location", "")
        loc2 = ev2.get("location", "")
        if check_location_overlap(loc1, loc2):
            return True
        if check_core_terms_overlap(ev1, ev2):
            return True
        if sim >= 0.50:
            return True

    if sim >= 0.85:
        return True

    return False


# 虚假/已证实不实活动永久黑名单（全小写子串匹配，阻断解析、直通转换与归档合并复活）
BLOCKED_EVENT_KEYWORDS = [
    "kopi walk 2027 - sandakan",
    "kopi walk 2027",
    "kopi walk",
    "pulse events enterprise",
]


def is_blocked_event(item: Dict[str, Any]) -> bool:
    """判定活动是否命中永久黑名单（虚假/不实活动），防止同步或归档合并时再次复活。"""
    name = (item.get("name") or item.get("title") or "").lower()
    desc = (item.get("desc") or item.get("body") or "").lower()
    source = (item.get("source") or item.get("organizer") or "").lower()
    location = (item.get("location") or "").lower()
    combined = f"{name} {desc} {source} {location}"
    return any(kw in combined for kw in BLOCKED_EVENT_KEYWORDS)


def is_sandakan_event(item: Dict[str, Any]) -> bool:
    """
    地区与黑名单过滤：
    0. 命中永久黑名单的虚假/不实活动（如 KOPI WALK 2027 - SANDAKAN）一律坚决剔除；
    1. 若地点明确包含非山打根城市（如 亚庇、保佛、兵南邦 等）且未在山打根举行，则坚决剔除；
    2. 若全文包含外地城市标签且地点未明确指明山打根，坚决剔除；
    3. 保留明确山打根地标或通用合法活动。
    """
    if is_blocked_event(item):
        return False

    name = (item.get("name") or "").lower()
    location = (item.get("location") or "").lower()
    desc = (item.get("desc") or "").lower()
    source = (item.get("source") or item.get("organizer") or "").lower()
    full_text = f"{name} {location} {desc} {source}"

    non_sandakan_cities = [
        "亚庇", "kota kinabalu", "suria sabah", "likas", "imago",
        "保佛", "beaufort", "兵南邦", "penampang", "itcc",
        "斗湖", "tawau", "根地咬", "keningau",
        "纳闽", "labuan", "古达", "kudat", "仙本那", "semporna",
        "拿笃", "lahad datu", "必打丹", "putatan", "斗亚兰", "tuaran", "担波罗利", "tamparuli"
    ]

    has_sandakan_loc = any(k in location for k in ["山打根", "sandakan"])
    has_non_sandakan = any(city in full_text for city in non_sandakan_cities)

    if has_non_sandakan and not has_sandakan_loc:
        return False

    return True


def sync_events_archive(
    incoming_events: List[Dict[str, Any]],
    today_iso: str,
    archive_file: str = "data/events_archive.json"
) -> List[Dict[str, Any]]:
    """
    持久化归档引擎（data/events_archive.json）：
    1. 每次运行脚本解析当天新活动时，按（起始日期 + 核心标题相似度/去重键）合并进归档库；
    2. 若为首次收录的新活动，自动记录 first_seen_date 为今日日期（MYT）；若为已存在活动，保留原 first_seen_date 并刷新详情；
    3. 自动清理结束日期早于今日（MYT）的已过期活动；
    4. 排序规则：凡 first_seen_date == 今日 的活动，自动置顶排在最前面；次日（first_seen_date < 今日），自动褪去角标，按距离举办日期由近及远排列；
    5. 每张卡片计算精确 countdown_days。
    """
    try:
        today_date = datetime.strptime(today_iso, "%Y-%m-%d").date()
    except Exception:
        today_date = datetime.now(MYT).date()
        today_iso = today_date.strftime("%Y-%m-%d")

    # 读取持久化归档库
    archive_events: List[Dict[str, Any]] = []
    if os.path.exists(archive_file):
        try:
            with open(archive_file, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    archive_events = loaded
                elif isinstance(loaded, dict) and "events" in loaded:
                    archive_events = loaded["events"]
        except Exception as e:
            logger.warning(f"Failed to read {archive_file}: {e}")

    # 严格黑名单与地区过滤：剔除已拉黑的假活动，且只保留山打根活动
    archive_events = [e for e in archive_events if not is_blocked_event(e) and is_sandakan_event(e)]
    incoming_events = [e for e in incoming_events if not is_blocked_event(e) and is_sandakan_event(e)]

    # 归档库自身内部去重合并（按“起始日期 + 地标/核心词重叠或标题相似度 >= 0.50”合并冗余条目，保留最早的 first_seen_date）
    deduped_archive: List[Dict[str, Any]] = []
    for old_ev in archive_events:
        matched_idx = -1
        for idx, exist_ev in enumerate(deduped_archive):
            if is_same_event_record(old_ev, exist_ev):
                matched_idx = idx
                break
        if matched_idx >= 0:
            exist_item = deduped_archive[matched_idx]
            fs1 = exist_item.get("first_seen_date") or today_iso
            fs2 = old_ev.get("first_seen_date") or today_iso
            earliest_first_seen = min(fs1, fs2) if (fs1 and fs2) else (fs1 or fs2 or today_iso)
            for k, v in old_ev.items():
                if v and (k not in exist_item or not exist_item[k]):
                    exist_item[k] = v
            exist_item["first_seen_date"] = earliest_first_seen
        else:
            deduped_archive.append(dict(old_ev))

    # 合并更新（将当天新活动合并入去重后的归档库）
    merged_events: List[Dict[str, Any]] = [dict(e) for e in deduped_archive]
    for new_ev in incoming_events:
        matched_idx = -1
        for idx, old_ev in enumerate(merged_events):
            if is_same_event_record(new_ev, old_ev):
                matched_idx = idx
                break

        if matched_idx >= 0:
            # 已存在活动：保留原 first_seen_date 并刷新详情
            orig_first_seen = merged_events[matched_idx].get("first_seen_date") or today_iso
            updated = dict(merged_events[matched_idx])
            updated.update(new_ev)
            updated["first_seen_date"] = orig_first_seen
            if not updated.get("end_date"):
                updated["end_date"] = updated.get("full_date") or updated.get("date") or today_iso
            merged_events[matched_idx] = updated
        else:
            # 首次收录的新活动：记录 first_seen_date 为今日日期（MYT）
            item_copy = dict(new_ev)
            item_copy["first_seen_date"] = today_iso
            if not item_copy.get("end_date"):
                item_copy["end_date"] = item_copy.get("full_date") or item_copy.get("date") or today_iso
            merged_events.append(item_copy)

    # 自动清理结束日期早于今日（MYT）的已过期活动
    active_events: List[Dict[str, Any]] = []
    for ev in merged_events:
        end_d_str = ev.get("end_date") or ev.get("full_date") or ev.get("date") or today_iso
        try:
            ev_end_date = datetime.strptime(end_d_str, "%Y-%m-%d").date()
        except Exception:
            try:
                ev_end_date = datetime.strptime(ev.get("full_date", today_iso), "%Y-%m-%d").date()
            except Exception:
                ev_end_date = today_date

        if ev_end_date >= today_date:
            try:
                start_d = datetime.strptime(ev.get("full_date") or ev.get("date", today_iso), "%Y-%m-%d").date()
            except Exception:
                start_d = today_date

            if today_date >= start_d and today_date <= ev_end_date:
                c_days = 0
            elif today_date < start_d:
                c_days = (start_d - today_date).days
            else:
                c_days = 0

            ev["countdown_days"] = max(0, c_days)
            active_events.append(ev)

    # 排序规则：凡 first_seen_date == 今日 的活动自动置顶，其余按举办倒计时由近及远排列
    def sort_key(ev: Dict[str, Any]):
        is_today_new = (ev.get("first_seen_date") == today_iso)
        group = 0 if is_today_new else 1
        return (group, ev.get("countdown_days", 999), ev.get("full_date", ""))

    active_events.sort(key=sort_key)

    for idx, ev in enumerate(active_events, 1):
        ev["id"] = idx

    # 持久化写回 archive_file
    try:
        os.makedirs(os.path.dirname(os.path.abspath(archive_file)), exist_ok=True)
        with open(archive_file, "w", encoding="utf-8") as f:
            json.dump(active_events, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"Failed to persist {archive_file}: {e}")

    return active_events


@dataclass
class ParsedMarkdownStory:
    index: int
    title: str
    body: str
    category: str = "sabah"
    geo_scope: str = "sabah"
    sources: List[str] = field(default_factory=list)
    source_urls: List[str] = field(default_factory=list)
    date: str = ""
    is_event: bool = False
    event_metadata: Optional[Dict[str, Any]] = None
    raw_header: str = ""
    title_bm: str = ""
    body_bm: str = ""


@dataclass
class GDriveInputSnapshot:
    snapshot_id: str
    target_date: str
    source_file_name: str
    source_file_id: Optional[str]
    read_timestamp: str
    total_stories_found: int
    news_stories_count: int
    event_stories_count: int
    markdown_sha256: str
    source_modified_time: Optional[str] = None
    news_stories: List[Dict[str, Any]] = field(default_factory=list)
    event_stories: List[Dict[str, Any]] = field(default_factory=list)


def clean_status_tag(raw_status: str, default: str = "已确认") -> str:
    """
    提取【通告状态】单行关键词（如“提醒中”、“已确认”、“进行中”、“跟进中”），
    遇到换行、数字序号（如 2.）或下一章节标题立即截断，并过滤占位语。
    """
    if not raw_status:
        return default
    lines = [l.strip() for l in raw_status.splitlines() if l.strip()]
    if not lines:
        return default
    first_line = lines[0]
    first_line = re.sub(r'^(?:通告状态|状态)[：:]\s*', '', first_line).strip()

    # 截断下一章节标记、数字或占位提示
    for sep in [
        "第二部分", "第三部分", "第一部分", "未来活动", "重点新闻",
        "民生通告", "活动通告", "本板块留空", "本日留空", "本板块", "本日", "留空", "未核实到"
    ]:
        if sep in first_line:
            first_line = first_line.split(sep)[0].strip()

    # 正则优先提取常见规范状态词
    m = re.match(r'^((?:LIVE\s*)?[\u4e00-\u9fff]{2,8})', first_line, re.IGNORECASE)
    if m:
        cand = m.group(1).strip()
        if not any(k in cand for k in ["留空", "无通告", "暂无", "部分", "通告", "新闻"]):
            return cand

    # 截断数字序号、标点等
    clean_str = re.split(r'[\d\.\、\#\[\]\(\)\:\：\-\—\s]', first_line)[0].strip()
    if clean_str and not any(k in clean_str for k in ["留空", "无通告", "暂无", "部分", "通告", "新闻"]):
        return clean_str

    return default


class GDriveMarkdownReader:
    """
    Dedicated Google Drive Markdown ingestion engine for Sabah Daily News.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        gdrive_cfg = self.config.get("gdrive_input", {})
        self.enabled = gdrive_cfg.get("enabled", True)
        self.folder_id = os.getenv("GDRIVE_FOLDER_ID") or gdrive_cfg.get("folder_id", "")
        self.file_name_patterns = gdrive_cfg.get(
            "file_name_patterns",
            [
                "sabah_news_{date}.md",
                "sabah_daily_news_{date}.md",
                "meta_ai_news_{date}.md",
                "news_{date}.md",
                "{date}.md"
            ]
        )
        self.fallback_local_dir = os.path.join(
            BASE_DIR,
            gdrive_cfg.get("fallback_local_dir", "data/gdrive_inputs")
        )
        self.snapshot_dir = os.path.join(
            BASE_DIR,
            gdrive_cfg.get("snapshot_dir", "reports/gdrive_snapshots")
        )
        self.max_selected_articles = int(gdrive_cfg.get("max_selected_articles", 10))
        self.sandakan_priority = gdrive_cfg.get("sandakan_priority", True)
        self.read_retry_attempts = int(gdrive_cfg.get("read_retry_attempts", 4))
        self.read_retry_delay_seconds = int(gdrive_cfg.get("read_retry_delay_seconds", 60))
        self.last_source_modified_time: Optional[str] = None

    def get_today_myt_str(self) -> str:
        """Return current calendar date string (YYYY-MM-DD) in Asia/Kuala_Lumpur."""
        return datetime.now(MYT).strftime("%Y-%m-%d")

    def resolve_candidate_filenames(self, target_date: Optional[str] = None) -> List[str]:
        """Generate ordered list of candidate filenames for the target date, including revision variants."""
        date_str = target_date or self.get_today_myt_str()
        candidates = []
        revision_suffixes = [
            "_修正版", "（修正版）", "(修正版)", " 修正版", "_最新", "（最新）", "_v1.3", "_v13"
        ]
        base_patterns = list(self.file_name_patterns)

        # 1. Base pattern filenames (standard preferred order)
        for pat in base_patterns:
            fname = pat.replace("{date}", date_str)
            if fname not in candidates:
                candidates.append(fname)

        # 2. Add revision variants
        for pat in base_patterns:
            fname = pat.replace("{date}", date_str)
            if fname.lower().endswith(".md"):
                root = fname[:-3]
                for suff in revision_suffixes:
                    rev_name = f"{root}{suff}.md"
                    if rev_name not in candidates:
                        candidates.append(rev_name)
            else:
                for suff in revision_suffixes:
                    rev_name = f"{fname}{suff}"
                    if rev_name not in candidates:
                        candidates.append(rev_name)

        return candidates

    def _get_oauth_access_token(self) -> Optional[str]:
        """
        Exchange OAuth 2.0 refresh token for an access token via Google OAuth2 endpoint.
        Uses pure standard library urllib.request (zero third-party dependencies).
        """
        refresh_token = os.getenv("GDRIVE_REFRESH_TOKEN", "").strip()
        client_id = os.getenv("GDRIVE_CLIENT_ID", "").strip()
        client_secret = os.getenv("GDRIVE_CLIENT_SECRET", "").strip()

        if not (refresh_token and client_id and client_secret):
            return None

        token_url = "https://oauth2.googleapis.com/token"
        data = urllib.parse.urlencode({
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token"
        }).encode("utf-8")

        try:
            req = urllib.request.Request(token_url, data=data, method="POST")
            with urllib.request.urlopen(req, timeout=15) as resp:
                res_data = json.loads(resp.read().decode("utf-8"))
                access_token = res_data.get("access_token")
                if access_token:
                    logger.info("[GDRIVE AUTH] Successfully acquired OAuth access token via refresh token.")
                    return access_token
        except urllib.error.HTTPError as he:
            err_body = ""
            try:
                err_body = he.read().decode("utf-8")
            except Exception:
                pass
            if "invalid_grant" in err_body:
                logger.error(
                    "[GDRIVE OAUTH EXPIRED] Refresh token expired (invalid_grant)! "
                    "Google Cloud OAuth projects in 'Testing' mode automatically expire refresh tokens after 7 days. "
                    "To fix permanently: Go to Google Cloud Console -> APIs & Services -> OAuth consent screen -> Publish App (switch to 'In production')."
                )
            else:
                logger.warning(f"[GDRIVE AUTH HTTP ERROR] Failed to exchange refresh token: HTTP {he.code} - {err_body}")
        except Exception as e:
            logger.warning(f"[GDRIVE AUTH] Failed to exchange refresh token: {e}")
        return None

    def read_from_drive_api(
        self,
        candidate_names: List[str],
        folder_id: Optional[str] = None
    ) -> Optional[Tuple[str, str, Optional[str]]]:
        """
        Search for candidate files in Google Drive using Drive API v3.
        Prioritizes the latest modified version (orderBy='modifiedTime desc') and handles
        revised editions (_修正版 / 修正版 / v1.3).
        Returns (found_filename, file_content, file_id) or None.
        Enforces read-only access (GET requests only).
        """
        access_token = self._get_oauth_access_token()
        if not access_token:
            return None

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json"
        }

        # Extract target date string (e.g., 2026-11-12) from candidates
        target_date_match = None
        for c in candidate_names:
            m = re.search(r'20\d\d-\d{2}-\d{2}', c)
            if m:
                target_date_match = m.group(0)
                break
        target_date = target_date_match or self.get_today_myt_str()

        # Step A: Perform broad date-based search ordered by modifiedTime descending
        query_candidates = []
        if folder_id:
            query_candidates.append(f"'{folder_id}' in parents and trashed = false and name contains '{target_date}'")
        query_candidates.append(f"trashed = false and name contains '{target_date}'")

        found_drive_files = []
        for q_str in query_candidates:
            url = (
                f"https://www.googleapis.com/drive/v3/files?"
                f"q={urllib.parse.quote(q_str)}&"
                f"fields=files(id,name,mimeType,size,modifiedTime)&"
                f"orderBy={urllib.parse.quote('modifiedTime desc')}&"
                f"pageSize=20"
            )
            try:
                req = urllib.request.Request(url, headers=headers, method="GET")
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    f_list = data.get("files", [])
                    if f_list:
                        found_drive_files = f_list
                        logger.info(f"[GDRIVE QUERY SUCCESS] Found {len(f_list)} file(s) matching '{target_date}' in Drive.")
                        break
            except Exception as e:
                logger.warning(f"[GDRIVE QUERY ERROR] Query '{q_str}': {e}")

        def score_file(item: Dict[str, Any]) -> Tuple[int, int, str]:
            """
            Scoring function:
            - higher priority for revision keywords (_修正版, 修正版, v1.3, 最新)
            - higher priority for authentic markdown (.md) over Google Doc
            - sorted by modifiedTime descending
            """
            name = item.get("name", "")
            mod_time = item.get("modifiedTime", "")
            mime = item.get("mimeType", "")

            # Revision score
            rev_score = 0
            if any(k in name for k in ["修正版", "修正", "v1.3", "v13", "最新"]):
                rev_score = 10
            elif "西门看看网" in name:
                rev_score = 5

            # File type score (prefer .md or Google Doc)
            type_score = 2 if name.lower().endswith(".md") else (1 if mime == "application/vnd.google-apps.document" else 0)

            return (rev_score, type_score, mod_time)

        if found_drive_files:
            sorted_files = sorted(found_drive_files, key=score_file, reverse=True)
            for f_item in sorted_files:
                file_id = f_item.get("id")
                file_name = f_item.get("name", "")
                mime_type = f_item.get("mimeType", "")
                mod_time = f_item.get("modifiedTime", "")

                logger.info(f"[GDRIVE CANDIDATE] Inspecting: '{file_name}' (ID: {file_id}, mime: {mime_type}, mod: {mod_time})")

                # If authentic markdown file
                if mime_type != "application/vnd.google-apps.document" and file_name.lower().endswith(".md"):
                    download_url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
                    try:
                        dl_req = urllib.request.Request(download_url, headers=headers, method="GET")
                        with urllib.request.urlopen(dl_req, timeout=30) as dl_resp:
                            content = dl_resp.read().decode("utf-8")
                            if content and content.strip():
                                self.last_source_modified_time = mod_time or None
                                logger.info(f"[GDRIVE SUCCESS] Successfully downloaded authentic Markdown '{file_name}' (ID: {file_id})")
                                return file_name, content, file_id
                    except Exception as dl_err:
                        logger.warning(f"[GDRIVE DOWNLOAD ERROR] Failed downloading {file_name}: {dl_err}")

                # If Google Doc
                elif mime_type == "application/vnd.google-apps.document":
                    for export_mime in ["text/plain", "text/markdown"]:
                        export_url = f"https://www.googleapis.com/drive/v3/files/{file_id}/export?mimeType={urllib.parse.quote(export_mime)}"
                        try:
                            exp_req = urllib.request.Request(export_url, headers=headers, method="GET")
                            with urllib.request.urlopen(exp_req, timeout=30) as exp_resp:
                                exported_content = exp_resp.read().decode("utf-8")
                                if exported_content and exported_content.strip():
                                    self.last_source_modified_time = mod_time or None
                                    logger.info(f"[GDRIVE GDOC EXPORT SUCCESS] Exported Google Doc '{file_name}' as {export_mime}")
                                    out_fname = file_name if file_name.lower().endswith(".md") else f"{file_name}.md"
                                    return out_fname, exported_content, file_id
                        except Exception as exp_err:
                            logger.warning(f"[GDRIVE GDOC EXPORT RETRY] Export '{file_name}' as {export_mime} failed: {exp_err}")

        # Step B: Fallback to exact candidate name matching if broad query returned nothing
        for fname in candidate_names:
            query_parts = [
                f"name = '{fname}'",
                "trashed = false",
                "mimeType != 'application/vnd.google-apps.document'"
            ]
            if folder_id:
                query_parts.append(f"'{folder_id}' in parents")
            q_str = " and ".join(query_parts)

            url = f"https://www.googleapis.com/drive/v3/files?q={urllib.parse.quote(q_str)}&fields=files(id,name,mimeType,size,modifiedTime)&orderBy=modifiedTime+desc&pageSize=10"
            try:
                req = urllib.request.Request(url, headers=headers, method="GET")
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    files = data.get("files", [])
                    for f_item in files:
                        file_id = f_item.get("id")
                        file_name = f_item.get("name", "")
                        mime_type = f_item.get("mimeType", "")
                        mod_time = f_item.get("modifiedTime", "")

                        if mime_type == "application/vnd.google-apps.document" or not file_name.lower().endswith(".md"):
                            continue

                        logger.info(f"[GDRIVE FOUND] Located authentic markdown file '{file_name}' (ID: {file_id}) in Google Drive.")
                        download_url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
                        dl_req = urllib.request.Request(download_url, headers=headers, method="GET")
                        with urllib.request.urlopen(dl_req, timeout=30) as dl_resp:
                            content = dl_resp.read().decode("utf-8")
                            self.last_source_modified_time = mod_time or None
                            return file_name, content, file_id
            except Exception as e:
                logger.warning(f"[GDRIVE API SEARCH ERROR] Querying '{fname}': {e}")

        # Step C: Fallback to Google Docs exact name matching
        doc_candidates = []
        for fname in candidate_names:
            if fname not in doc_candidates:
                doc_candidates.append(fname)
            base_fname = re.sub(r'\.md$', '', fname, flags=re.IGNORECASE)
            if base_fname not in doc_candidates:
                doc_candidates.append(base_fname)

        for dname in doc_candidates:
            query_parts = [
                f"name = '{dname}'",
                "trashed = false",
                "mimeType = 'application/vnd.google-apps.document'"
            ]
            if folder_id:
                query_parts.append(f"'{folder_id}' in parents")
            q_str = " and ".join(query_parts)

            url = f"https://www.googleapis.com/drive/v3/files?q={urllib.parse.quote(q_str)}&fields=files(id,name,mimeType,size,modifiedTime)&orderBy=modifiedTime+desc&pageSize=10"
            try:
                req = urllib.request.Request(url, headers=headers, method="GET")
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    files = data.get("files", [])
                    for f_item in files:
                        file_id = f_item.get("id")
                        file_name = f_item.get("name", "")
                        mod_time = f_item.get("modifiedTime", "")
                        logger.info(f"[GDRIVE GDOC FOUND] Located Google Doc '{file_name}' (ID: {file_id}). Attempting export...")

                        exported_content = None
                        for export_mime in ["text/plain", "text/markdown"]:
                            export_url = f"https://www.googleapis.com/drive/v3/files/{file_id}/export?mimeType={urllib.parse.quote(export_mime)}"
                            try:
                                exp_req = urllib.request.Request(export_url, headers=headers, method="GET")
                                with urllib.request.urlopen(exp_req, timeout=30) as exp_resp:
                                    exported_content = exp_resp.read().decode("utf-8")
                                    if exported_content and exported_content.strip():
                                        logger.info(f"[GDRIVE GDOC EXPORT SUCCESS] Exported Google Doc '{file_name}' as {export_mime}")
                                        break
                            except Exception as exp_err:
                                logger.warning(f"[GDRIVE GDOC EXPORT RETRY] Export '{file_name}' as {export_mime} failed: {exp_err}")

                        if exported_content and exported_content.strip():
                            self.last_source_modified_time = mod_time or None
                            out_fname = file_name if file_name.lower().endswith(".md") else f"{file_name}.md"
                            return out_fname, exported_content, file_id
            except Exception as e:
                logger.warning(f"[GDRIVE GDOC SEARCH ERROR] Querying Google Doc '{dname}': {e}")

        return None

    def read_from_local_fallback(
        self,
        candidate_names: List[str]
    ) -> Optional[Tuple[str, str, Optional[str]]]:
        """
        Read markdown file from local override path or fallback directory.
        Used for offline development, local dry-runs, and emergency manual uploads.
        """
        # 1. Direct explicit override via environment variable
        self.last_source_modified_time = None
        env_override = os.getenv("GDRIVE_LOCAL_FILE_OVERRIDE", "").strip()
        if env_override:
            if os.path.exists(env_override):
                try:
                    with open(env_override, "r", encoding="utf-8") as f:
                        content = f.read()
                    logger.info(f"[LOCAL OVERRIDE] Successfully loaded markdown from: {env_override}")
                    return os.path.basename(env_override), content, "local_override"
                except Exception as e:
                    logger.warning(f"[LOCAL OVERRIDE ERROR] Reading {env_override}: {e}")
                    return None
            else:
                logger.warning(f"[LOCAL OVERRIDE NOT FOUND] Specified override file does not exist: {env_override}")
                return None

        # 2. Check fallback directories (fallback_local_dir, data/, reports/gdrive_snapshots/)
        check_dirs = [
            self.fallback_local_dir,
            os.path.join(BASE_DIR, "data"),
            self.snapshot_dir
        ]
        
        # Priority 1: Check candidate_names in order (revision names come first)
        for d in check_dirs:
            if not os.path.exists(d):
                continue
            for fname in candidate_names:
                fpath = os.path.join(d, fname)
                if os.path.isfile(fpath):
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            content = f.read()
                        logger.info(f"[LOCAL FALLBACK] Loaded markdown file from: {fpath}")
                        return fname, content, f"local_{fname}"
                    except Exception as e:
                        logger.warning(f"[LOCAL FALLBACK ERROR] Reading {fpath}: {e}")

        # Priority 2: Broad local search for any .md file containing the date string, sorted by mtime desc
        target_date_match = None
        for c in candidate_names:
            m = re.search(r'20\d\d-\d{2}-\d{2}', c)
            if m:
                target_date_match = m.group(0)
                break
        t_date = target_date_match or self.get_today_myt_str()

        local_files = []
        for d in check_dirs:
            if not os.path.exists(d):
                continue
            for item in os.listdir(d):
                if item.lower().endswith(".md") and t_date in item:
                    full_p = os.path.join(d, item)
                    if os.path.isfile(full_p):
                        is_rev = any(k in item for k in ["修正版", "修正", "v1.3", "v13", "最新"])
                        local_files.append((1 if is_rev else 0, os.path.getmtime(full_p), full_p, item))

        if local_files:
            local_files.sort(key=lambda x: (x[0], x[1]), reverse=True)
            best = local_files[0]
            try:
                with open(best[2], "r", encoding="utf-8") as f:
                    content = f.read()
                logger.info(f"[LOCAL FALLBACK BROAD] Loaded latest modified local markdown: {best[2]}")
                return best[3], content, f"local_{best[3]}"
            except Exception as e:
                logger.warning(f"[LOCAL FALLBACK ERROR] Reading {best[2]}: {e}")

        return None

    def read_markdown_content(
        self,
        target_date: Optional[str] = None
    ) -> Optional[Tuple[str, str, Optional[str]]]:
        """
        Unified markdown reader:
        Attempts local override -> Google Drive API -> local fallback.
        Returns (filename, content, file_id) or None.
        """
        date_str = target_date or self.get_today_myt_str()
        self.last_source_modified_time = None
        candidates = self.resolve_candidate_filenames(date_str)

        # 1. Local override check (offline priority if explicitly set)
        if os.getenv("GDRIVE_LOCAL_FILE_OVERRIDE"):
            res = self.read_from_local_fallback(candidates)
            if res:
                return res
            return None

        # 2. Bounded retry loop for Drive API / Local Fallback
        attempts = max(1, self.read_retry_attempts)
        for attempt in range(1, attempts + 1):
            # Attempt Google Drive API
            drive_res = self.read_from_drive_api(candidates, self.folder_id)
            if drive_res:
                return drive_res

            # Attempt local fallback directory
            local_res = self.read_from_local_fallback(candidates)
            if local_res:
                return local_res

            # If not found and more attempts remain, wait before next retry
            if attempt < attempts:
                wait_sec = self.read_retry_delay_seconds
                logger.info(
                    f"[GDRIVE RETRY] Markdown file for {date_str} not yet available in Drive "
                    f"(attempt {attempt}/{attempts}). Waiting {wait_sec}s before retry... (0 Gemini calls, 0 quota used)"
                )
                if wait_sec > 0:
                    time.sleep(wait_sec)

        logger.error(
            f"[GDRIVE FAIL-CLOSED] No matching markdown file found for date {date_str} "
            f"in Drive or local fallback after {attempts} attempts. Halting cleanly."
        )
        return None

    @staticmethod
    def clean_escapes(text: str) -> str:
        """Clean markdown backslash escapes (e.g. \【, \], \*, \_, \#, etc.)."""
        if not text:
            return ""
        return re.sub(r'\\([\[\]\(\)\{\}\*\_\#\+\-\.\!\:\：\【\】\<\>\\\|\~`\,])', r'\1', text)

    def convert_utilities_to_website_format(
        self,
        utilities: List[Dict[str, Any]],
        today_iso: str
    ) -> List[Dict[str, Any]]:
        """
        Convert extracted Part 1 municipal utilities to website format conforming to news_data.json.
        """
        cur_time_hm = datetime.now(MYT).strftime("%H:%M")
        formatted = []
        for idx, u in enumerate(utilities[:6]):
            u_type = u.get("notice_type", "市政民生")
            u_title = u.get("title", "")
            u_detail = u.get("detail", "")
            u_pub = u.get("publisher", "官方通告")
            u_status = clean_status_tag(u.get("status", "LIVE 抢修中"), "已确认")

            u_id = "M"
            comb_text = f"{u_type} {u_title} {u_pub}"
            if any(k in comb_text for k in ["气象", "天气", "暴雨", "雷雨", "降雨", "Cuaca", "MetMalaysia"]):
                u_id = "C"
            elif any(k in comb_text for k in ["水灾", "防汛", "洪涝", "洪水", "Banjir", "JPS", "水利"]):
                u_id = "F"
            elif any(k in comb_text for k in ["水务", "供水", "断水", "JANS", "水管", "水压"]):
                u_id = "W"
            elif any(k in comb_text for k in ["电力", "供电", "断电", "停电", "SESB", "电网"]):
                u_id = "E"
            elif any(k in comb_text for k in ["交通", "道路", "路况", "修路", "JPJ", "Trafik"]):
                u_id = "T"
            elif any(k in comb_text for k in ["医疗", "卫生", "医院", "Kesihatan", "Hospital"]):
                u_id = "H"
            elif any(k in comb_text for k in ["消拯", "消防", "Bomba"]):
                u_id = "B"
            elif any(k in comb_text for k in ["警", "治安", "PDRM", "ESSCOM"]):
                u_id = "P"
            elif any(k in comb_text for k in ["市政", "市议会", "MPS", "Pasar"]):
                u_id = "M"
            else:
                icons = ["M", "W", "E", "C", "F", "T"]
                u_id = icons[idx % len(icons)]

            is_live = "LIVE" in u_status.upper() or "抢修" in u_status or "预警" in u_status
            is_verified = not ("待核实" in u_status or "复核" in u_status)

            formatted.append({
                "id": u_id,
                "title": u_title,
                "titleBM": u_title,
                "label": f"{u_pub} {u_type}" if u_pub not in u_title else u_title[:30],
                "labelBM": f"{u_pub} {u_type}" if u_pub not in u_title else u_title[:30],
                "time": cur_time_hm,
                "status": u_status,
                "statusBM": clean_status_tag(u.get("statusBM") or u_status, u_status),
                "official_source_url": "https://www.sabah.gov.my/",
                "source_timestamp": f"{today_iso} {cur_time_hm}",
                "issue": u_detail,
                "issueBM": u_detail,
                "pressure": f"类型：{u_type} | 机构：{u_pub}",
                "pressureBM": f"Jenis: {u_type} | Agensi: {u_pub}",
                "recovery": f"通告状态：{u_status}",
                "recoveryBM": f"Status: {u_status}",
                "tanker": f"发布机构：{u_pub}",
                "tankerBM": f"Sumber: {u_pub}",
                "consult": "089-272161",
                "consult2": "Careline",
                "source": u_pub,
                "sourceBM": u_pub,
                "verified": is_verified,
                "is_live": is_live
            })
        return formatted

    def parse_version_1_3(
        self,
        markdown_text: str,
        default_date: str
    ) -> List[ParsedMarkdownStory]:
        """
        Dedicated Parser for Version 1.3 Pure Chinese News Format:
        Part 1: 民生通告 - 【通告类型】【通告标题】【详细内容】【发布机构】【状态】
        Part 2: 重点新闻 - (沙巴山打根, 全国新闻, 体育新闻, 综合) 标题 + 【正文】【来源】【状态】
               (Enforces news_items = news_items[:15])
        Part 3: 活动通告 - 【活动名称】【活动日期】【活动时间】【活动地点】【活动内容】【主办单位】
        Removes all BM bilingual splitting and URL extraction.
        """
        text = self.clean_escapes(markdown_text)
        tag_re = re.compile(r'(?:^|\s+|[-*•]?\s*)\*{0,2}【(通告类型|通告标题|详细内容|发布机构|正文|来源|状态|活动名称|活动日期|活动时间|活动地点|活动内容|主办单位|活动目的与亮点|参与与咨询方式|标题|新闻标题)】\*{0,2}[：:]?\s*')

        self.parsed_utilities = []
        news_items = []
        event_items = []

        current_cat = "sabah"
        current_geo = "sandakan"

        def match_sec(h_line: str):
            h = re.sub(r'^[#\s\d\.\、\-\*]+', '', h_line).strip()
            # 优先匹配开头的板块标签（杜绝全国新闻因包含“沙巴”被误判为沙巴新闻）
            m_p = re.match(r'^(?:\[|【)?(沙巴山打根|沙巴|全国新闻|全国|体育新闻|体育|综合新闻|综合)(?:\]|】)?', h)
            prefix = m_p.group(1) if m_p else h
            if "全国" in prefix:
                return "national", "national"
            elif "体育" in prefix:
                return "sports", "national"
            elif "综合" in prefix:
                return "general", "sabah"
            elif any(k in prefix for k in ["沙巴", "山打根"]):
                return "sabah", "sandakan" if "山打根" in prefix else "sabah"

            # 无明确前缀时的后备全局扫描
            if "全国" in h:
                return "national", "national"
            elif "体育" in h:
                return "sports", "national"
            elif "综合" in h:
                return "general", "sabah"
            elif any(k in h for k in ["沙巴", "山打根"]):
                return "sabah", "sandakan" if "山打根" in h else "sabah"
            return None

        # 1. 尝试以大章节（第一部分、第二部分、第三部分）对整篇文档做物理硬切分，彻底杜绝活动通告或尾部占位串入通告状态
        sec_re = re.compile(r'(?:^|\n)(?:#{1,3}\s*)?(第[一二三123]部分[^\n]*)', re.IGNORECASE)
        sec_matches = list(sec_re.finditer(text))

        sections = {}
        if len(sec_matches) >= 2:
            for i, sm in enumerate(sec_matches):
                stitle = sm.group(1).strip()
                s_start = sm.end()
                s_end = sec_matches[i+1].start() if i + 1 < len(sec_matches) else len(text)
                s_body = text[s_start:s_end].strip()
                if any(k in stitle for k in ["一", "1", "民生"]):
                    sections["part1"] = s_body
                elif any(k in stitle for k in ["二", "2", "新闻", "重点"]):
                    sections["part2"] = s_body
                elif any(k in stitle for k in ["三", "3", "活动"]):
                    sections["part3"] = s_body

        part1_text = sections.get("part1")
        part2_text = sections.get("part2")
        part3_text = sections.get("part3")

        # ----------------- Part 1: 民生通告解析 -----------------
        if part1_text:
            if re.search(r'(?:^|\n)#{1,4}\s+', part1_text):
                u_starts = list(re.finditer(r'(?:^|\n)#{1,4}\s+', part1_text))
            else:
                u_starts = list(re.finditer(r'(?:^|\n)(?:[-•*]?\s*\*{0,2}【通告类型】|\d{1,2}[\.、]?\s*(?:\n|(?=【)))', part1_text))
            u_blocks = []
            if u_starts:
                for i, m in enumerate(u_starts):
                    s_idx = m.start()
                    e_idx = u_starts[i+1].start() if i + 1 < len(u_starts) else len(part1_text)
                    b = part1_text[s_idx:e_idx].strip()
                    if b:
                        u_blocks.append(b)
            else:
                u_blocks = [b.strip() for b in part1_text.split("\n\n") if b.strip()]

            for b in u_blocks:
                matches = list(tag_re.finditer(b))
                if not matches:
                    continue
                tags = {}
                pre_tag_text = b[:matches[0].start()].strip()
                for i, m in enumerate(matches):
                    t_name = m.group(1)
                    s_pos = m.end()
                    e_pos = matches[i+1].start() if i + 1 < len(matches) else len(b)
                    tags[t_name] = b[s_pos:e_pos].strip()

                if "通告类型" in tags or "详细内容" in tags:
                    title_lines = [l.strip() for l in pre_tag_text.splitlines() if l.strip() and not re.match(r'^#{1,2}\s+', l.strip())]
                    h_title = title_lines[-1] if title_lines else ""
                    h_title_clean = strip_leading_heading_prefix(h_title)
                    u_title = tags.get("通告标题") or h_title_clean or "市政公用事业通告"
                    raw_st = tags.get("状态", "LIVE 抢修中")
                    u_status = clean_status_tag(raw_st, "已确认")
                    self.parsed_utilities.append({
                        "notice_type": tags.get("通告类型", "市政民生"),
                        "title": u_title,
                        "detail": tags.get("详细内容", ""),
                        "publisher": tags.get("发布机构", "官方发布"),
                        "status": u_status
                    })

        def _filter_body_list_starts(segment: str, starts: List[re.Match]) -> List[re.Match]:
            """过滤掉位于【正文】内部的编号列表项（如 1. ... / 2. ... / 10. ...），避免误切长报道正文。"""
            if len(starts) <= 1:
                return starts
            filtered = [starts[0]]
            for idx in range(1, len(starts)):
                m = starts[idx]
                prev_start = filtered[-1].start()
                next_start = starts[idx + 1].start() if idx + 1 < len(starts) else len(segment)
                prev_chunk = segment[prev_start:m.start()]
                curr_chunk = segment[m.start():next_start]
                line_head = m.group(0).lstrip()
                if re.match(r'^\d{1,2}[\.\、]\s+', line_head):
                    if ("【正文】" in prev_chunk) and ("【正文】" not in curr_chunk) and ("【新闻标题】" not in curr_chunk) and ("【标题】" not in curr_chunk):
                        continue
                filtered.append(m)
            return filtered

        def _normalize_multiline_body(raw_body: str) -> str:
            if not raw_body:
                return ""
            normalized = raw_body.replace("\r\n", "\n").replace("\r", "\n")
            normalized = re.sub(r'\n{3,}', '\n\n', normalized)
            return normalized.strip()

        # ----------------- Part 2: 重点新闻解析 -----------------
        if part2_text:
            explicit_news_header_re = re.compile(
                r'(?:^|\n)(?:'
                r'\[(?:沙巴山打根|沙巴|全国新闻|全国|体育新闻|体育|综合新闻|综合|民生|要闻|国际)\]\s*(?:\[\d{1,2}\])?[^\n]*|'
                r'【(?:沙巴山打根|沙巴|全国新闻|全国|体育新闻|体育|综合新闻|综合|民生|要闻|国际)】\s*(?:【\d{1,2}】|\[\d{1,2}\])?[^\n]*|'
                r'[-*•]?\s*\*{0,2}【(?:新闻标题|标题)】[^\n]*'
                r')'
            )
            if re.search(r'(?:^|\n)#{1,4}\s+', part2_text):
                n_starts = list(re.finditer(r'(?:^|\n)#{1,4}\s+', part2_text))
            elif explicit_news_header_re.search(part2_text):
                n_starts = list(explicit_news_header_re.finditer(part2_text))
            else:
                n_starts = list(re.finditer(
                    r'(?:^|\n)(?:'
                    r'(?:沙巴山打根|沙巴|全国新闻|全国|体育新闻|体育|综合新闻|综合|民生|要闻|国际)\s*\[\d{1,2}\][^\n]*|'
                    r'\d{1,2}[\.\、]\s+[^\n]*'
                    r')',
                    part2_text
                ))
                n_starts = _filter_body_list_starts(part2_text, n_starts)
            n_blocks = []
            if n_starts:
                for i, m in enumerate(n_starts):
                    s_idx = m.start()
                    e_idx = n_starts[i+1].start() if i + 1 < len(n_starts) else len(part2_text)
                    b = part2_text[s_idx:e_idx].strip()
                    if b:
                        n_blocks.append(b)
            else:
                n_blocks = [b.strip() for b in part2_text.split("\n\n") if b.strip()]

            for b in n_blocks:
                header_line = b.splitlines()[0].strip()
                matches = list(tag_re.finditer(b))

                if not matches:
                    cat_match = match_sec(header_line)
                    if cat_match:
                        current_cat, current_geo = cat_match
                    continue

                tags = {}
                pre_tag_text = b[:matches[0].start()].strip()
                for i, m in enumerate(matches):
                    t_name = m.group(1)
                    s_pos = m.end()
                    e_pos = matches[i+1].start() if i + 1 < len(matches) else len(b)
                    tags[t_name] = b[s_pos:e_pos].strip()

                if "正文" in tags:
                    title_lines = [l.strip() for l in pre_tag_text.splitlines() if l.strip() and not re.match(r'^#{1,2}\s+', l.strip())]
                    h_title = title_lines[-1] if title_lines else ""
                    h_title_clean = strip_leading_heading_prefix(h_title)

                    item_cat = current_cat
                    item_geo = current_geo
                    n_title = tags.get("标题") or tags.get("新闻标题") or h_title_clean or "重要新闻"

                    # 识别板块前缀并剥离（仅剥离显式板块标签/序号，避免误裁“沙巴/全国”正文首词或 2027 等年份）
                    m_prefix = _CATEGORY_PREFIX_RE.match(n_title)
                    if m_prefix:
                        prefix_match = match_sec(n_title)
                        if prefix_match:
                            item_cat, item_geo = prefix_match
                        n_title = m_prefix.group(1).strip()
                    else:
                        sec_match = match_sec(n_title)
                        if sec_match:
                            item_cat, item_geo = sec_match

                    # 清除可能残留的序号前缀与首尾方括号
                    n_title = strip_title_brackets(n_title)

                    # 体育类关键词自动将归类修正为 sports (体育快讯)
                    if any(k in n_title.lower() for k in SPORTS_CATEGORY_KEYWORDS):
                        item_cat = "sports"

                    raw_sources = tags.get("来源", "权威信源")
                    clean_sources = [s.strip() for s in re.split(r'[,，/、+及与|]', raw_sources) if s.strip() and not s.strip().startswith("http")]
                    if not clean_sources:
                        clean_sources = ["权威信源"]

                    raw_st = tags.get("状态", "已核实")
                    n_status = clean_status_tag(raw_st, "已核实")

                    news_items.append({
                        "title": n_title,
                        "body": _normalize_multiline_body(tags.get("正文", "")),
                        "sources": clean_sources,
                        "status": n_status,
                        "category": item_cat,
                        "geo_scope": item_geo
                    })

        # ----------------- Part 3: 活动通告解析 -----------------
        if part3_text:
            is_empty_placeholder = any(k in part3_text for k in ["留空", "未核实到", "未用旧活动凑数", "暂无活动", "本板块留空", "本日留空", "近期暂无", "暂无新增"])
            if not is_empty_placeholder:
                if re.search(r'(?:^|\n)#{1,4}\s+', part3_text):
                    e_starts = list(re.finditer(r'(?:^|\n)#{1,4}\s+', part3_text))
                elif re.search(r'(?:^|\n)\s*(?:\[\d{1,2}\]|\d{1,2}[\.、])', part3_text):
                    e_starts = list(re.finditer(r'(?:^|\n)\s*(?=\[\d{1,2}\]|\d{1,2}[\.、])', part3_text))
                else:
                    e_starts = list(re.finditer(r'(?:^|\n|(?<=\n))(?=[-•*]?\s*\*{0,2}【(?:活动名称|活动标题)】)', part3_text))
                e_blocks = []
                if e_starts:
                    for i, m in enumerate(e_starts):
                        s_idx = m.start()
                        e_idx = e_starts[i+1].start() if i + 1 < len(e_starts) else len(part3_text)
                        b = part3_text[s_idx:e_idx].strip()
                        if b:
                            e_blocks.append(b)
                else:
                    e_blocks = [b.strip() for b in part3_text.split("\n\n") if b.strip()]

                for b in e_blocks:
                    matches = list(tag_re.finditer(b))
                    if not matches:
                        continue
                    tags = {}
                    pre_tag_text = b[:matches[0].start()].strip()
                    for i, m in enumerate(matches):
                        t_name = m.group(1)
                        s_pos = m.end()
                        e_pos = matches[i+1].start() if i + 1 < len(matches) else len(b)
                        tags[t_name] = b[s_pos:e_pos].strip()

                    if "活动名称" in tags or "活动标题" in tags or "活动内容" in tags:
                        title_lines = [l.strip() for l in pre_tag_text.splitlines() if l.strip() and not re.match(r'^#{1,2}\s+', l.strip())]
                        h_title = title_lines[-1] if title_lines else ""
                        h_title_clean = strip_leading_heading_prefix(h_title)
                        e_name = tags.get("活动名称") or tags.get("活动标题") or h_title_clean or "社区活动"
                        e_name = strip_leading_heading_prefix(e_name)
                        e_name = strip_title_brackets(e_name)

                        raw_date = tags.get("活动日期", default_date)
                        clean_date, end_date = parse_date_range(raw_date, default_date)

                        raw_organizer = tags.get("主办单位", "官方通告")
                        clean_organizer = re.split(r'[\r\n]+', raw_organizer)[0].strip()
                        clean_organizer = re.split(r'(?:\[\d+\]|\d+[\.、])', clean_organizer)[0].strip()
                        clean_organizer = re.sub(r'[\s\-\—\–\|]+$', '', clean_organizer).strip()
                        raw_ev_src = tags.get("来源", "").strip()
                        if (not clean_organizer or clean_organizer == "暂未公布") and raw_ev_src:
                            clean_organizer = raw_ev_src
                        elif not clean_organizer:
                            clean_organizer = "官方通告"

                        desc_parts = [tags.get("活动内容", "").strip()]
                        highlights = tags.get("活动目的与亮点", "").strip()
                        participation = tags.get("参与与咨询方式", "").strip()
                        if highlights:
                            desc_parts.append(f"活动亮点：{highlights}")
                        if participation:
                            desc_parts.append(f"参与与咨询：{participation}")
                        ev_desc = "\n\n".join(p for p in desc_parts if p)
                        full_ev_text = f"{e_name} {ev_desc} {tags.get('活动地点', '')}"
                        m_tel = re.search(r'(?:电话|热线|联络|咨询|Tel|WhatsApp|Hubungi)?\s*[:：]?\s*(\+?60[\s\-]?\d{1,2}[\s\-]?\d{6,8}|0\d{1,2}[\s\-]?\d{6,8})', full_ev_text, re.IGNORECASE)
                        ev_tel = m_tel.group(1).strip() if m_tel else ""

                        ev_item = {
                            "name": e_name,
                            "date": clean_date,
                            "end_date": end_date,
                            "raw_date_str": raw_date,
                            "time": tags.get("活动时间", "09:00 AM - 04:00 PM"),
                            "location": tags.get("活动地点", "山打根社区中心"),
                            "desc": ev_desc,
                            "organizer": clean_organizer,
                            "tel": ev_tel
                        }
                        if is_sandakan_event(ev_item):
                            event_items.append(ev_item)

        # ----------------- 降级分支：如果未检测到第一/第二部分大章节标识 -----------------
        if not part1_text and not part2_text:
            fb_starts = list(re.finditer(
                r'(?:^|\n)(?:'
                r'#{1,4}\s+[^\n]*|'
                r'\[(?:沙巴山打根|沙巴|全国新闻|全国|体育新闻|体育|综合新闻|综合|民生|要闻|国际)\]\s*(?:\[\d{1,2}\])?[^\n]*|'
                r'【(?:沙巴山打根|沙巴|全国新闻|全国|体育新闻|体育|综合新闻|综合|民生|要闻|国际)】\s*(?:【\d{1,2}】|\[\d{1,2}\])?[^\n]*|'
                r'\d{1,2}[\.\、]\s+[^\n]*|'
                r'[-*•]?\s*\*{0,2}【(?:通告类型|活动名称|新闻标题|标题)】[^\n]*'
                r')',
                text
            ))
            fb_starts = _filter_body_list_starts(text, fb_starts)
            if fb_starts:
                blocks = []
                for i, m in enumerate(fb_starts):
                    s_idx = m.start()
                    e_idx = fb_starts[i+1].start() if i + 1 < len(fb_starts) else len(text)
                    b_seg = text[s_idx:e_idx].strip()
                    if b_seg:
                        blocks.append(b_seg)
            else:
                blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
            for b in blocks:
                b_clean = b.strip()
                if not b_clean:
                    continue

                header_line = b_clean.splitlines()[0]
                matches = list(tag_re.finditer(b))

                if not matches:
                    cat_match = match_sec(header_line)
                    if cat_match:
                        current_cat, current_geo = cat_match
                    continue

                tags = {}
                pre_tag_text = b[:matches[0].start()].strip()
                for i, m in enumerate(matches):
                    t_name = m.group(1)
                    s_pos = m.end()
                    e_pos = matches[i+1].start() if i + 1 < len(matches) else len(b)
                    tags[t_name] = b[s_pos:e_pos].strip()

                # 1. Part 1: 民生通告
                if "通告类型" in tags or "详细内容" in tags:
                    title_lines = [l.strip() for l in pre_tag_text.splitlines() if l.strip() and not re.match(r'^#{1,2}\s+', l.strip())]
                    h_title = title_lines[-1] if title_lines else ""
                    h_title_clean = strip_leading_heading_prefix(h_title)
                    u_title = tags.get("通告标题") or h_title_clean or "市政公用事业通告"
                    raw_st = tags.get("状态", "LIVE 抢修中")
                    u_status = clean_status_tag(raw_st, "已确认")
                    self.parsed_utilities.append({
                        "notice_type": tags.get("通告类型", "市政民生"),
                        "title": u_title,
                        "detail": tags.get("详细内容", ""),
                        "publisher": tags.get("发布机构", "官方发布"),
                        "status": u_status
                    })

                # 2. Part 2: 重点新闻
                elif "正文" in tags:
                    title_lines = [l.strip() for l in pre_tag_text.splitlines() if l.strip() and not re.match(r'^#{1,2}\s+', l.strip())]
                    h_title = title_lines[-1] if title_lines else ""
                    h_title_clean = strip_leading_heading_prefix(h_title)

                    item_cat = current_cat
                    item_geo = current_geo
                    n_title = tags.get("标题") or tags.get("新闻标题") or h_title_clean or "重要新闻"

                    # 识别板块前缀并剥离（仅剥离显式板块标签/序号，避免误裁“沙巴/全国”正文首词或 2027 等年份）
                    m_prefix = _CATEGORY_PREFIX_RE.match(n_title)
                    if m_prefix:
                        prefix_match = match_sec(n_title)
                        if prefix_match:
                            item_cat, item_geo = prefix_match
                        n_title = m_prefix.group(1).strip()
                    else:
                        sec_match = match_sec(n_title)
                        if sec_match:
                            item_cat, item_geo = sec_match

                    # 清除可能残留的序号前缀与首尾方括号
                    n_title = strip_title_brackets(n_title)

                    # 体育类关键词自动将归类修正为 sports (体育快讯)
                    if any(k in n_title.lower() for k in SPORTS_CATEGORY_KEYWORDS):
                        item_cat = "sports"

                    raw_sources = tags.get("来源", "权威信源")
                    clean_sources = [s.strip() for s in re.split(r'[,，/、+及与|]', raw_sources) if s.strip() and not s.strip().startswith("http")]
                    if not clean_sources:
                        clean_sources = ["权威信源"]

                    raw_st = tags.get("状态", "已核实")
                    n_status = clean_status_tag(raw_st, "已核实")

                    news_items.append({
                        "title": n_title,
                        "body": _normalize_multiline_body(tags.get("正文", "")),
                        "sources": clean_sources,
                        "status": n_status,
                        "category": item_cat,
                        "geo_scope": item_geo
                    })

                # 3. Part 3: 活动通告
                elif "活动名称" in tags or "活动标题" in tags or "活动内容" in tags:
                    title_lines = [l.strip() for l in pre_tag_text.splitlines() if l.strip() and not re.match(r'^#{1,2}\s+', l.strip())]
                    h_title = title_lines[-1] if title_lines else ""
                    h_title_clean = strip_leading_heading_prefix(h_title)
                    e_name = tags.get("活动名称") or tags.get("活动标题") or h_title_clean or "社区活动"
                    e_name = strip_leading_heading_prefix(e_name)
                    e_name = strip_title_brackets(e_name)

                    raw_date = tags.get("活动日期", default_date)
                    clean_date, end_date = parse_date_range(raw_date, default_date)

                    raw_organizer = tags.get("主办单位", "官方通告")
                    clean_organizer = re.split(r'[\r\n]+', raw_organizer)[0].strip()
                    clean_organizer = re.split(r'(?:\[\d+\]|\d+[\.、])', clean_organizer)[0].strip()
                    clean_organizer = re.sub(r'[\s\-\—\–\|]+$', '', clean_organizer).strip()
                    raw_ev_src = tags.get("来源", "").strip()
                    if (not clean_organizer or clean_organizer == "暂未公布") and raw_ev_src:
                        clean_organizer = raw_ev_src
                    elif not clean_organizer:
                        clean_organizer = "官方通告"

                    desc_parts = [tags.get("活动内容", "").strip()]
                    highlights = tags.get("活动目的与亮点", "").strip()
                    participation = tags.get("参与与咨询方式", "").strip()
                    if highlights:
                        desc_parts.append(f"活动亮点：{highlights}")
                    if participation:
                        desc_parts.append(f"参与与咨询：{participation}")
                    ev_desc = "\n\n".join(p for p in desc_parts if p)
                    full_ev_text = f"{e_name} {ev_desc} {tags.get('活动地点', '')}"
                    m_tel = re.search(r'(?:电话|热线|联络|咨询|Tel|WhatsApp|Hubungi)?\s*[:：]?\s*(\+?60[\s\-]?\d{1,2}[\s\-]?\d{6,8}|0\d{1,2}[\s\-]?\d{6,8})', full_ev_text, re.IGNORECASE)
                    ev_tel = m_tel.group(1).strip() if m_tel else ""

                    ev_item = {
                        "name": e_name,
                        "date": clean_date,
                        "end_date": end_date,
                        "raw_date_str": raw_date,
                        "time": tags.get("活动时间", "09:00 AM - 04:00 PM"),
                        "location": tags.get("活动地点", "山打根社区中心"),
                        "desc": ev_desc,
                        "organizer": clean_organizer,
                        "tel": ev_tel
                    }
                    if is_sandakan_event(ev_item):
                        event_items.append(ev_item)

        # 强制 news_items = news_items[:15] 截断限制
        news_items = news_items[:15]

        stories: List[ParsedMarkdownStory] = []
        idx = 1
        for item in news_items:
            stories.append(ParsedMarkdownStory(
                index=idx,
                title=item["title"],
                body=item["body"],
                category=item["category"],
                geo_scope=item["geo_scope"],
                sources=item["sources"],
                source_urls=[],
                date=default_date,
                is_event=False,
                event_metadata=None,
                raw_header=f"### {idx}. {item['title']}",
                title_bm=item["title"],
                body_bm=item["body"]
            ))
            idx += 1

        for item in event_items:
            stories.append(ParsedMarkdownStory(
                index=idx,
                title=item["name"],
                body=item["desc"],
                category="event",
                geo_scope="sandakan" if ("山打根" in item["location"] or "山打根" in item["name"]) else "sabah",
                sources=[item["organizer"]] if item.get("organizer") else ["官方发布"],
                source_urls=[],
                date=item["date"],
                is_event=True,
                event_metadata={
                    "time": item["time"],
                    "location": item["location"],
                    "organizer": item["organizer"],
                    "tel": item.get("tel", ""),
                    "end_date": item.get("end_date", item["date"]),
                    "raw_date_str": item.get("raw_date_str", "")
                },
                raw_header=f"### {item['name']}",
                title_bm=item["name"],
                body_bm=item["desc"]
            ))
            idx += 1

        return stories

    def parse_markdown(
        self,
        markdown_text: str,
        target_date: Optional[str] = None
    ) -> List[ParsedMarkdownStory]:
        """
        Versatile Markdown Parser for Sabah Daily News.
        Prioritizes Version 1.3 Pure Chinese format, with resilient fallback.
        """
        if not markdown_text or not markdown_text.strip():
            return []

        default_date = target_date or self.get_today_myt_str()
        cleaned_text = self.clean_escapes(markdown_text)

        # Check for Version 1.3 Pure Chinese format tags
        is_v13 = any(tag in cleaned_text for tag in ["【通告类型】", "【正文】", "【活动名称】", "【详细内容】", "【主办单位】"])
        if is_v13:
            return self.parse_version_1_3(cleaned_text, default_date)

        stories: List[ParsedMarkdownStory] = []

        # 1. Specialized numbered parser for Meta AI 5-section format (### 1. to ### 26.)
        pat_str = r'###\s+(\d+)[\.\、]\s+([^\n]+)(.*?)(?=(?:\n###\s+\d+[\.\、]|\n##\s+|\n\*\*今日统计|\Z))'
        numbered_pattern = re.compile(pat_str, re.DOTALL)
        numbered_matches = numbered_pattern.findall(markdown_text)

        if len(numbered_matches) >= 10:
            for num_str, raw_title, body_block in numbered_matches:
                s_idx = int(num_str)
                clean_title = raw_title.strip()

                if 1 <= s_idx <= 4:
                    cat = "sabah"
                    geo = "sandakan"
                    is_ev = False
                elif 5 <= s_idx <= 9:
                    cat = "event"
                    geo = "sandakan"
                    is_ev = True
                elif 10 <= s_idx <= 19:
                    cat = "sabah"
                    geo = "sandakan" if ("sandakan" in clean_title.lower() or "山打根" in clean_title) else "sabah"
                    is_ev = False
                elif 20 <= s_idx <= 23:
                    cat = "national"
                    geo = "national"
                    is_ev = False
                elif 24 <= s_idx <= 26:
                    cat = "sports"
                    geo = "national"
                    is_ev = False
                else:
                    cat = "sabah"
                    geo = "sabah"
                    is_ev = False

                sources = []
                source_urls = []
                event_meta = {}
                clean_body_lines = []
                title_bm_extracted = ""
                body_bm_lines = []

                for bline in body_block.strip().splitlines():
                    s_bline = bline.strip()
                    if not s_bline or s_bline == "---":
                        continue

                    # 1. Bilingual title/name extraction
                    m_bm_t = re.match(r'^\*{0,2}(?:BM\s*标题|BM\s*Title|Tajuk\s*BM|Title\s*BM|BM\s*名称|Nama\s*BM)[：:]?\*{0,2}[：:]?\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_bm_t:
                        title_bm_extracted = m_bm_t.group(1).strip("* ")
                        continue

                    m_zh_t = re.match(r'^\*{0,2}(?:中文标题|中文名称|Tajuk\s*Cina)[：:]?\*{0,2}[：:]?\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_zh_t:
                        clean_title = m_zh_t.group(1).strip("* ")
                        continue

                    # 2. Bilingual body extraction
                    m_bm_b = re.match(r'^\*{0,2}(?:BM\s*正文|BM\s*内容|BM\s*Detail|Butiran|Detail\s*BM|Kandungan\s*BM)[：:]?\*{0,2}[：:]?\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_bm_b:
                        body_bm_lines.append(m_bm_b.group(1).strip("* "))
                        continue

                    m_zh_b = re.match(r'^\*{0,2}(?:中文正文|正文|内容|详情|Detail)[：:]?\*{0,2}[：:]?\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_zh_b:
                        clean_body_lines.append(m_zh_b.group(1).strip("* "))
                        continue

                    m_src = re.match(r'^\*{0,2}(?:来源|信源|Source|Sumber|Penerbit)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_src:
                        src_val = m_src.group(1).strip("* ")
                        for s_part in re.split(r'[,，/、+及与|]', src_val):
                            s_clean = s_part.strip()
                            if s_clean and not re.match(r'^\d{1,2}/\d{1,2}', s_clean) and "持续" not in s_clean and len(s_clean) < 30:
                                if s_clean not in sources:
                                    sources.append(s_clean)
                        for u_match in re.findall(r'https?://[^\s\)\>]+', src_val):
                            if u_match not in source_urls:
                                source_urls.append(u_match)
                        continue

                    m_loc = re.match(r'^\*{0,2}(?:地点|Location|Tempat)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_loc:
                        event_meta["location"] = m_loc.group(1).strip("* ")
                        continue

                    m_time = re.match(r'^\*{0,2}(?:时间|Time|Masa)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_time:
                        event_meta["time"] = m_time.group(1).strip("* ")
                        continue

                    m_tel = re.match(r'^\*{0,2}(?:电话|联系|Tel|Hubungi|WhatsApp)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_tel:
                        event_meta["tel"] = m_tel.group(1).strip("* ")
                        continue

                    m_tag = re.match(r'^\*{0,2}(?:标签|Tag|Kategori)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', s_bline, re.IGNORECASE)
                    if m_tag:
                        event_meta["tag"] = m_tag.group(1).strip("* ")
                        continue

                    for u_match in re.findall(r'https?://[^\s\)\>]+', s_bline):
                        if u_match not in source_urls:
                            source_urls.append(u_match)

                    clean_body_lines.append(s_bline)

                body_text = "\n\n".join(clean_body_lines).strip()
                if not body_text:
                    body_text = clean_title

                if not sources:
                    sources = ["Facebook 官方渠道" if "FB" in body_block else "Meta AI 权威整理"]

                extracted_date = default_date
                if is_ev:
                    m_d = re.search(r'(\d{1,2})/(\d{1,2})', clean_title)
                    if m_d:
                        m_val = int(m_d.group(1))
                        d_val = int(m_d.group(2))
                        y_val = int(default_date.split("-")[0])
                        extracted_date = f"{y_val}-{m_val:02d}-{d_val:02d}"

                story = ParsedMarkdownStory(
                    index=s_idx,
                    title=clean_title,
                    body=body_text,
                    category=cat,
                    geo_scope=geo,
                    sources=sources,
                    source_urls=source_urls,
                    date=extracted_date,
                    is_event=is_ev,
                    event_metadata=event_meta if is_ev else None,
                    raw_header=f"### {s_idx}. {clean_title}",
                    title_bm=title_bm_extracted,
                    body_bm="\n\n".join(body_bm_lines).strip()
                )
                stories.append(story)

            return stories

        # 2. General Fallback Block-based Parser
        lines = markdown_text.strip().splitlines()
        current_header = ""
        current_lines: List[str] = []

        header_pattern = re.compile(
            r'^(#{1,4}\s+.*|'
            r'(?:\d{1,2}[\.\、]|\b(?:STORY|NEWS|ITEM)\s*\d+[:\.]?)\s+.*|'
            r'\\?\[(?:沙巴|全国|体育|综合|民生|要闻|本地).*|'
            r'【(?:沙巴|全国|体育|综合|民生|要闻|本地|通告).*|'
            r'\\?\[\d+\\?\].*)',
            re.IGNORECASE
        )
        blocks: List[Tuple[str, List[str]]] = []

        for line in lines:
            line_s = line.strip()
            if line_s.startswith("# ") and not line_s.startswith("##"):
                continue

            # Skip section headers (## Section 1, ## 一、, ## Section 2, etc.)
            if re.match(r'^##\s+(?:Section\s+\d+|[一二三四五六七八九十]+[、\.])', line_s, re.IGNORECASE):
                continue

            if header_pattern.match(line_s):
                if current_lines:
                    blocks.append((current_header, current_lines))
                    current_lines = []
                current_header = line_s
            else:
                if current_header or line_s:
                    current_lines.append(line)

        if current_header or current_lines:
            blocks.append((current_header, current_lines))

        if len(blocks) <= 1 and len(lines) > 20:
            hr_splits = re.split(r'\n\s*---\s*\n', markdown_text)
            if len(hr_splits) > 1:
                blocks = []
                for split_part in hr_splits:
                    part_lines = split_part.strip().splitlines()
                    if part_lines:
                        blocks.append((part_lines[0], part_lines[1:]))

        story_idx = 1
        bullet_pat = re.compile(r'^(?:[-+•]\s*|\*\s+)')

        for header, block_lines in blocks:
            full_block_text = "\n".join(block_lines).strip()
            if not header or not full_block_text:
                continue

            raw_title = header.lstrip("#").strip()
            clean_title = re.sub(
                r'^(?:\[\d{1,2}\][\.\、\:：\s\-]*|'
                r'\d{1,2}(?:[\.\:：](?!\d)|[、\)）]|\s+-\s+)\s*|'
                r'第\s*\d+\s*[条篇]\s*[\:\：\.\s]*|'
                r'活动\s*\d+[\:\：\.\s\-]*)',
                '',
                raw_title
            ).strip()

            title_in_body = None
            for bline in block_lines:
                clean_bline = bullet_pat.sub('', bline.strip()).strip()
                m_t = re.match(r'^\*{0,2}(?:标题|Title|Tajuk)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_t:
                    title_in_body = m_t.group(1).strip("* ")
                    break

            if title_in_body:
                title = title_in_body
            elif clean_title:
                title = clean_title
            else:
                title = f"沙巴新闻第 {story_idx} 条"

            sources = []
            source_urls = []
            extracted_date = default_date
            body_paragraphs = []
            body_bm_paragraphs = []
            title_bm_candidate = ""
            category_candidate = None
            is_event = False
            event_meta = {}

            header_lower = (header + " " + title).lower()
            if any(k in header_lower for k in ["活动预报", "活动日程", "未来活动", "event", "acara", "gotong-royong", "pesta", "峰会", "义诊", "即将举行"]):
                is_event = True

            for bline in block_lines:
                s_bline = bline.strip()
                if not s_bline or s_bline == "---":
                    continue

                clean_bline = bullet_pat.sub('', s_bline).strip()

                m_bm_t = re.match(r'^\*{0,2}(?:BM\s*标题|BM\s*Title|Tajuk\s*BM|Title\s*BM|BM\s*名称|Nama\s*BM)[：:]?\*{0,2}[：:]?\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_bm_t:
                    title_bm_candidate = m_bm_t.group(1).strip("* ")
                    continue

                m_zh_t = re.match(r'^\*{0,2}(?:中文标题|中文名称|Tajuk\s*Cina)[：:]?\*{0,2}[：:]?\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_zh_t:
                    title = m_zh_t.group(1).strip("* ")
                    continue

                m_bm_b = re.match(r'^\*{0,2}(?:BM\s*正文|BM\s*内容|BM\s*Detail|Butiran|Detail\s*BM|Kandungan\s*BM)[：:]?\*{0,2}[：:]?\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_bm_b:
                    body_bm_paragraphs.append(m_bm_b.group(1).strip("* "))
                    continue

                m_src = re.match(r'^\*{0,2}(?:来源|信源|Source|Sumber|Penerbit)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_src:
                    src_val = m_src.group(1).strip("* ")
                    for s in re.split(r'[,，/、+及与]', src_val):
                        s_clean = s.strip()
                        if s_clean and s_clean not in sources:
                            sources.append(s_clean)
                    continue

                m_url = re.match(r'^\*{0,2}(?:链接|原[文链]|URL|Link|Pautan|原始链接)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_url:
                    raw_url_val = m_url.group(1).strip("* ")
                    url_match = re.search(r'https?://[^\s\)\>]+', raw_url_val)
                    if url_match:
                        source_urls.append(url_match.group(0))
                    continue

                m_date = re.match(r'^\*{0,2}(?:日期|时间|Date|Tarikh)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_date:
                    date_val = m_date.group(1).strip("* ")
                    clean_d, end_d = parse_date_range(date_val, "")
                    if clean_d:
                        extracted_date = clean_d
                        event_meta["end_date"] = end_d
                        event_meta["raw_date_str"] = date_val
                        if extracted_date > default_date:
                            is_event = True
                    continue

                m_cat = re.match(r'^\*{0,2}(?:分类|类别|Category|Kategori)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_cat:
                    category_candidate = m_cat.group(1).strip("* ").lower()
                    if any(k in category_candidate for k in ["活动", "event", "acara"]):
                        is_event = True
                    continue

                m_loc = re.match(r'^\*{0,2}(?:地点|Location|Tempat)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_loc:
                    is_event = True
                    event_meta["location"] = m_loc.group(1).strip("* ")
                    continue

                m_time = re.match(r'^\*{0,2}(?:时间|Time|Masa)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_time and ":" in m_time.group(1):
                    event_meta["time"] = m_time.group(1).strip("* ")
                    continue

                m_tel = re.match(r'^\*{0,2}(?:电话|联系|Tel|Hubungi|WhatsApp)\*{0,2}[：:]?\*{0,2}[：:]\s*(.+)$', clean_bline, re.IGNORECASE)
                if m_tel:
                    event_meta["tel"] = m_tel.group(1).strip("* ")
                    continue

                m_body_tag = re.match(r'^\*{0,2}(?:中文正文|正文|内容|详情|Detail|Kandungan)\*{0,2}[：:]?\*{0,2}[：:]\s*(.*)$', clean_bline, re.IGNORECASE)
                if m_body_tag:
                    rem = m_body_tag.group(1).strip()
                    if rem:
                        body_paragraphs.append(rem)
                    continue

                embedded_links = re.findall(r'https?://[^\s\)\>]+', s_bline)
                for el in embedded_links:
                    if el not in source_urls:
                        source_urls.append(el)

                body_paragraphs.append(s_bline)

            full_body = "\n\n".join(body_paragraphs).strip()
            if not full_body:
                full_body = title

            if not sources:
                if "facebook" in full_body.lower() or "fb" in full_body.lower():
                    sources = ["Facebook 官方渠道"]
                else:
                    sources = ["Meta AI 权威整理"]

            combined_text = f"{title} {full_body}".lower()
            if is_event:
                cat = "event"
                geo = "sandakan" if "sandakan" in combined_text or "山打根" in combined_text else "sabah"
            else:
                # 优先解析显式板块中括号标签（如 [全国][1], [综合][2], [沙巴][3], [体育][1]）
                header_title = f"{header} {title}"
                if any(k in header_title for k in ["[全国]", "【全国】", "[大马]", "【大马】"]):
                    cat = "national"
                elif any(k in header_title for k in ["[综合]", "【综合】", "[科技]", "【科技】", "[百态]", "【百态】"]):
                    cat = "general"
                elif any(k in header_title for k in ["[体育]", "【体育】"]):
                    cat = "sports"
                elif any(k in header_title for k in ["[沙巴]", "【沙巴】"]):
                    cat = "sabah"
                elif category_candidate:
                    raw_cat = category_candidate.lower()
                    if any(k in raw_cat for k in ["沙巴", "sabah"]):
                        cat = "sabah"
                    elif any(k in raw_cat for k in ["全国", "national", "国会", "联邦"]):
                        cat = "national"
                    elif any(k in raw_cat for k in ["体育", "sports", "sukan"]):
                        cat = "sports"
                    elif any(k in raw_cat for k in ["综合", "general"]):
                        cat = "general"
                    else:
                        cat = "general"
                elif any(k in combined_text for k in ["sukan", "体育", "运动会", "badminton", "bola", "足球"]):
                    cat = "sports"
                elif any(k in combined_text for k in ["parlimen", "国会", "首相", "布城", "putrajaya", "联邦"]):
                    cat = "national"
                else:
                    cat = "sabah" if any(k in combined_text for k in ["sandakan", "山打根", "sabah", "沙巴", "亚庇", "斗湖"]) else "general"

                if "sandakan" in combined_text or "山打根" in combined_text or "mps" in combined_text:
                    geo = "sandakan"
                elif cat == "national":
                    geo = "national"
                elif cat == "general":
                    geo = "national"
                elif cat == "sports":
                    geo = "national"
                else:
                    geo = "sabah"

            story = ParsedMarkdownStory(
                index=story_idx,
                title=title,
                body=full_body,
                category=cat,
                geo_scope=geo,
                sources=sources,
                source_urls=source_urls,
                date=extracted_date,
                is_event=is_event,
                event_metadata=event_meta if is_event else None,
                raw_header=header,
                title_bm=title_bm_candidate,
                body_bm="\n\n".join(body_bm_paragraphs).strip()
            )
            stories.append(story)
            story_idx += 1

        return stories

    def select_top_stories_for_batch(
        self,
        stories: List[ParsedMarkdownStory],
        max_count: int = 26,
        include_events: bool = False
    ) -> List[ParsedMarkdownStory]:
        """
        Editorial Prioritization for Daily Single-Batch Gemini Request:
        - If include_events=True (Phase D-16 26-item single batch), preserves all 26 stories
          in their original order (1..26) across all 5 sections.
        - Otherwise, filters to active news stories and applies editorial priority.
        """
        if include_events or len(stories) <= max_count:
            # Phase D-16: preserve all stories up to max_count in original index order
            return stories[:max_count]

        news_stories = [s for s in stories if not s.is_event]
        if not news_stories:
            return []

        def priority_score(story: ParsedMarkdownStory) -> Tuple[int, int]:
            score = 0
            if story.geo_scope == "sandakan" or "山打根" in story.title or "sandakan" in story.title.lower():
                score += 100
            elif story.category == "sabah" or story.geo_scope == "sabah":
                score += 70
            elif story.category == "national":
                score += 40
            elif story.category == "sports":
                score += 30
            else:
                score += 20

            body_len = len(story.body)
            return (score, body_len)

        sorted_stories = sorted(news_stories, key=priority_score, reverse=True)
        selected = sorted_stories[:max_count]

        for i, s in enumerate(selected, 1):
            s.index = i

        return selected

    def convert_to_raw_articles(
        self,
        stories: List[ParsedMarkdownStory]
    ) -> List[RawArticle]:
        """
        Convert ParsedMarkdownStory instances to RawArticle objects
        for 100% drop-in compatibility with NewsSynthesizer.
        """
        raw_list = []
        for s in stories:
            dt = None
            if s.date:
                try:
                    dt = datetime.strptime(s.date, "%Y-%m-%d").replace(tzinfo=MYT)
                except Exception:
                    pass

            primary_src = s.sources[0] if s.sources else "Meta AI"
            primary_url = s.source_urls[0] if s.source_urls else "https://news.google.com"

            extra = {
                "corroborating_sources": s.sources,
                "source_urls": s.source_urls,
                "geo_scope": s.geo_scope,
                "story_index": s.index,
                "is_event": s.is_event,
                "event_metadata": s.event_metadata or {}
            }

            ra = RawArticle(
                title=s.title,
                url=primary_url,
                source=primary_src,
                published_at=dt,
                snippet=s.body[:150] if len(s.body) > 150 else s.body,
                category=s.category,
                body=s.body,
                extra=extra
            )
            raw_list.append(ra)

        return raw_list

    def convert_events_to_website_format(
        self,
        event_stories: List[ParsedMarkdownStory],
        target_date: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Convert event forecasts to website events structure (news_data.json['events']).
        """
        base_date_str = target_date or self.get_today_myt_str()
        try:
            today_date = datetime.strptime(base_date_str, "%Y-%m-%d").date()
        except Exception:
            today_date = datetime.now(MYT).date()

        formatted_events = []
        for idx, ev in enumerate(event_stories, 1):
            ev_date_str = ev.date or base_date_str
            try:
                ev_d = datetime.strptime(ev_date_str, "%Y-%m-%d").date()
                c_days = (ev_d - today_date).days
                month_s = f"{ev_d.month:02d}"
                day_s = f"{ev_d.day:02d}"
            except Exception:
                c_days = 3
                month_s = "11"
                day_s = "15"

            meta = ev.event_metadata or {}
            end_date_str = meta.get("end_date") or ev_date_str
            time_str = meta.get("time", "09:00 AM - 04:00 PM")
            loc_str = meta.get("location", "Sandakan Community Centre")
            tel_str = meta.get("tel", "089-272161")

            if is_blocked_event({
                "name": ev.title,
                "desc": ev.body,
                "location": loc_str,
                "source": ", ".join(ev.sources) if ev.sources else ""
            }):
                continue

            item = {
                "id": len(formatted_events) + 1,
                "month": month_s,
                "day": day_s,
                "full_date": ev_date_str,
                "end_date": end_date_str,
                "name": ev.title,
                "nameBM": f"Acara: {ev.title}",
                "time": time_str,
                "timeBM": time_str,
                "location": loc_str,
                "category": "市政民生" if "sandakan" in ev.geo_scope else "社区活动",
                "categoryBM": "Khidmat Komuniti",
                "badgeColor": "bg-[#14532d] text-[#86efac]",
                "desc": ev.body,
                "descBM": f"Maklumat acara komuniti: {ev.body[:200]}",
                "tel": tel_str,
                "source": ", ".join(ev.sources) if ev.sources else "官方预报",
                "sourceBM": ", ".join(ev.sources) if ev.sources else "Hebahan Rasmi",
                "countdown_days": max(0, c_days),
                "first_seen_date": base_date_str
            }
            formatted_events.append(item)

        return formatted_events

    def convert_stories_to_direct_output(
        self,
        stories: List[ParsedMarkdownStory],
        today_iso: str,
        archive_file: Optional[str] = None
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Direct Pass-Through Converter:
        Translates parsed Markdown stories directly into complete, validated website schemas
        (headlines and events) conforming 100% to news_data.json requirements without Gemini calls.
        """
        now_myt = datetime.now(MYT)
        now_iso = now_myt.isoformat()
        headlines: List[Dict[str, Any]] = []
        events: List[Dict[str, Any]] = []
        try:
            today_d = datetime.strptime(today_iso, "%Y-%m-%d").date()
        except Exception:
            today_d = now_myt.date()

        # 强制 news_items = news_items[:15] 截断限制
        news_stories = [s for s in stories if not s.is_event][:15]
        event_stories = [s for s in stories if s.is_event]

        for s in event_stories:
            meta = s.event_metadata or {}
            orig_date_str = s.date or today_iso
            end_date_str = meta.get("end_date") or orig_date_str
            try:
                ev_d = datetime.strptime(orig_date_str, "%Y-%m-%d").date()
            except Exception:
                ev_d = today_d
            try:
                ev_end_d = datetime.strptime(end_date_str, "%Y-%m-%d").date()
            except Exception:
                ev_end_d = ev_d

            if today_d >= ev_d and today_d <= ev_end_d:
                c_days = 0
            elif today_d < ev_d:
                c_days = (ev_d - today_d).days
            else:
                c_days = 0

            tag_str = meta.get("tag") or ("市政公益" if "sandakan" in s.geo_scope else "社区活动")
            b_color = "bg-[#14532d] text-[#86efac]"
            if "义诊" in tag_str or "健康" in tag_str:
                b_color = "bg-[#713f12] text-[#fde68a]"
            elif "峰会" in tag_str or "商贸" in tag_str:
                b_color = "bg-[#1e3a8a] text-[#93c5fd]"
            elif "文化" in tag_str:
                b_color = "bg-[#581c87] text-[#d8b4fe]"

            loc_str = meta.get("location") or "山打根社区中心"
            time_str = meta.get("time") or "08:00 AM - 05:00 PM"
            tel_str = meta.get("tel") or ""
            src_str = s.sources[0] if s.sources else "官方信源"

            if not is_sandakan_event({"name": s.title, "location": loc_str, "desc": s.body, "source": src_str}):
                continue

            events.append({
                "id": len(events) + 1,
                "month": f"{ev_d.month:02d}",
                "day": f"{ev_d.day:02d}",
                "full_date": orig_date_str,
                "end_date": end_date_str,
                "name": s.title,
                "nameBM": s.title,
                "time": time_str,
                "timeBM": time_str,
                "location": loc_str,
                "category": tag_str,
                "categoryBM": tag_str,
                "badgeColor": b_color,
                "desc": s.body,
                "descBM": s.body,
                "tel": tel_str,
                "source": src_str,
                "sourceBM": src_str,
                "countdown_days": max(0, c_days),
                "first_seen_date": today_iso
            })

        if archive_file:
            events = sync_events_archive(events, today_iso, archive_file=archive_file)

        for s in news_stories:
            h_idx = len(headlines) + 1
            raw_t = s.title.strip()
            cat = s.category or "general"
            # 严格根据标题显式标签二次校准分类
            if any(k in raw_t for k in ["[全国]", "【全国】", "[大马]", "【大马】"]):
                cat = "national"
            elif any(k in raw_t for k in ["[综合]", "【综合】", "[科技]", "【科技】", "[百态]", "【百态】"]):
                cat = "general"
            elif any(k in raw_t for k in ["[体育]", "【体育】"]):
                cat = "sports"
            elif any(k in raw_t for k in ["[沙巴]", "【沙巴】"]):
                cat = "sabah"

            # 剔除标题中冗余的显式板块与序号标签，并剥离首尾方括号、书名号等
            clean_t = re.sub(r'^\s*\\?\[(?:沙巴山打根|沙巴|全国|体育|综合|大马)\\?\]\s*\\?\[\d+\\?\]\s*', '', raw_t).strip()
            if not clean_t:
                clean_t = raw_t
            clean_t = strip_title_brackets(clean_t)

            # 体育类关键词自动将归类修正为 sports (体育快讯)
            if any(k in clean_t.lower() for k in SPORTS_CATEGORY_KEYWORDS):
                cat = "sports"

            primary_src = s.sources[0] if s.sources else "权威整理"

            headlines.append({
                "story_index": h_idx,
                "category": cat,
                "title": clean_t,
                "titleBM": clean_t,
                "detail": s.body,
                "detailBM": s.body,
                "source_url": "",
                "publisher": ", ".join(s.sources) if s.sources else primary_src,
                "source": primary_src,
                "sources": s.sources if s.sources else [primary_src],
                "url": "",
                "source_urls": [],
                "original_published_at": f"{s.date}T00:00:00+08:00" if s.date else f"{today_iso}T00:00:00+08:00",
                "geo_scope": s.geo_scope,
                "is_event": False,
                "event_metadata": {},
                "id": f"art_{cat}_{h_idx:02d}",
                "tag": "官方权威发布",
                "tagBM": "Disahkan Rasmi",
                "image_url": None,
                "collected_at": now_iso,
                "site_published_at": now_iso,
                "updated_at": now_iso,
                "is_updated": False,
                "validation_status": "VERIFIED"
            })

        return headlines, events

    def load_existing_snapshot(self, target_date: str) -> Optional[Dict[str, Any]]:
        """Load previously persisted snapshot JSON for target_date if present."""
        json_path = os.path.join(self.snapshot_dir, f"snapshot_{target_date}.json")
        if not os.path.isfile(json_path):
            return None
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning(f"[SNAPSHOT READ ERROR] Failed reading existing snapshot {json_path}: {e}")
            return None

    @staticmethod
    def is_snapshot_unchanged(
        existing_snapshot: Optional[Dict[str, Any]],
        new_snapshot: GDriveInputSnapshot
    ) -> bool:
        """
        Determine whether today's Google Drive source document is identical to the last persisted snapshot.
        Matches target_date, source_file_id, markdown_sha256, and (when both present) source_modified_time.
        """
        if not existing_snapshot or not new_snapshot:
            return False
        if existing_snapshot.get("target_date") != new_snapshot.target_date:
            return False
        if not new_snapshot.source_file_id or existing_snapshot.get("source_file_id") != new_snapshot.source_file_id:
            return False
        if not new_snapshot.markdown_sha256 or existing_snapshot.get("markdown_sha256") != new_snapshot.markdown_sha256:
            return False
        prev_mod = existing_snapshot.get("source_modified_time")
        curr_mod = new_snapshot.source_modified_time
        if prev_mod and curr_mod and prev_mod != curr_mod:
            return False
        return True

    def save_snapshot(
        self,
        snapshot: GDriveInputSnapshot,
        raw_markdown: str
    ) -> Tuple[str, str]:
        """
        Durably persist traceable local input snapshot for auditability.
        """
        os.makedirs(self.snapshot_dir, exist_ok=True)
        json_path = os.path.join(self.snapshot_dir, f"snapshot_{snapshot.target_date}.json")
        md_path = os.path.join(self.snapshot_dir, f"snapshot_{snapshot.target_date}.md")

        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(asdict(snapshot), f, ensure_ascii=False, indent=2)

        with open(md_path, "w", encoding="utf-8") as f:
            f.write(raw_markdown)

        logger.info(f"[SNAPSHOT SAVED] Persisted Google Drive snapshot to {json_path} & {md_path}")
        return json_path, md_path

    def fetch_and_parse_today(
        self,
        target_date: Optional[str] = None,
        persist_snapshot: bool = True
    ) -> Tuple[Optional[GDriveInputSnapshot], Optional[str]]:
        """
        Complete end-to-end ingestion:
        1. Reads today's Markdown from Google Drive (or local override/fallback).
        2. Parses into structured news stories and event forecasts.
        3. Persists local traceable snapshot (unless persist_snapshot=False).
        4. Returns (GDriveInputSnapshot, raw_markdown_text) or (None, None) on fail-closed.
        """
        date_str = target_date or self.get_today_myt_str()
        read_res = self.read_markdown_content(date_str)
        if not read_res:
            return None, None

        fname, content, file_id = read_res
        if not content or not content.strip():
            logger.error(f"[GDRIVE FAIL-CLOSED] Markdown file '{fname}' is empty.")
            return None, None

        logger.info(f"[GDRIVE CONTENT PREVIEW] Read '{fname}' (ID: {file_id}, {len(content)} chars). Head: {content[:300]!r}")

        stories = self.parse_markdown(content, date_str)
        if not stories:
            logger.error(f"[GDRIVE FAIL-CLOSED] No valid stories extracted from '{fname}'. Content preview:\n{content[:600]}")
            return None, None

        news_items = [s for s in stories if not s.is_event]
        news_items = news_items[:15]
        event_items = [s for s in stories if s.is_event]

        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        snapshot = GDriveInputSnapshot(
            snapshot_id=f"gdrive_snap_{date_str}_{content_hash[:8]}",
            target_date=date_str,
            source_file_name=fname,
            source_file_id=file_id,
            read_timestamp=datetime.now(MYT).isoformat(),
            total_stories_found=len(stories),
            news_stories_count=len(news_items),
            event_stories_count=len(event_items),
            markdown_sha256=content_hash,
            source_modified_time=self.last_source_modified_time,
            news_stories=[asdict(s) for s in news_items],
            event_stories=[asdict(s) for s in event_items]
        )

        if persist_snapshot:
            self.save_snapshot(snapshot, content)
        return snapshot, content
