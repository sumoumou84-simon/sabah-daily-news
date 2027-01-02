#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
《西门看看网》Pillow 杂志风封面动态合成引擎 (pipeline/cover_generator.py)
特性：
1. 智能分类匹配与同日防撞图（12~15条新闻零重复底图）
2. 画面上半部分（0%~55%）明亮主体避让
3. 画面下半部分（55%~100%）深海蓝渐进遮罩 (RGBA alpha 0 -> 225)
4. 左上角金黄色圆角胶囊徽章（板块标签）
5. 右上角半透明深色圆角日期邮戳 (MYT)
6. 底部 1~2 行超大粗体白色新闻标题 + 金黄色品牌水印《西门看看网 · 每日晨报》
7. 自动清理 7 天前旧封面
"""

import os
import sys
import math
import hashlib
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Dict, Any, Optional, Set, Tuple
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent.parent
BG_POOL_DIR = BASE_DIR / "assets" / "bg_pool"
COVERS_DIR = BASE_DIR / "assets" / "covers"

MYT = timezone(timedelta(hours=8))

def get_myt_now() -> datetime:
    return datetime.now(MYT)

# 板块中文标签基础映射
CATEGORY_BADGE_MAP = {
    "sabah": "沙巴要闻",
    "national": "全国要闻",
    "sports": "体育焦点",
    "general": "大马综合",
}

def determine_cover_badge(category: str, title: str, detail: str = "") -> str:
    """
    动态读取该条新闻的实际分类或标题地名：
    - 仅根据标题（沙巴板块在标题无地名时才回退扫描正文前 180 字）判断地区胶囊，
      避免全国综合长报道中顺带提及某州（如“雪兰莪”）时误盖地方徽章。
    """
    title_l = (title or "").lower()
    detail_head_l = (detail or "")[:180].lower()

    if category == "sports" or any(k in title_l for k in [
        "足球", "u16", "u17", "u18", "u19", "u20", "u23", "青年队", "迎战",
        "羽球", "羽毛球", "大师赛", "公开赛", "男双", "女双", "混双", "男单", "女单", "足总杯", "超级联赛"
    ]):
        return "体育焦点"
    elif category == "national":
        if "雪州" in title_l or "雪兰莪" in title_l:
            return "雪兰莪 · 全国"
        elif "森州" in title_l or "森美兰" in title_l:
            return "森美兰 · 全国"
        elif "吉隆坡" in title_l or "武吉免登" in title_l:
            return "吉隆坡 · 全国"
        elif "槟城" in title_l:
            return "槟城 · 全国"
        elif "柔佛" in title_l:
            return "柔佛 · 全国"
        elif "砂拉越" in title_l:
            return "砂拉越 · 全国"
        return "全国要闻"
    elif category == "general":
        if any(k in title_l for k in ["小米", "手机", "数码", "科技", "5g", "芯片", "人工智能", "数码产品"]):
            return "科技数码"
        return "大马综合"
    elif category == "sabah":
        for scope_text in (title_l, detail_head_l):
            if any(k in scope_text for k in ["山打根", "巴刹", "mps", "sim-sim", "森森"]):
                return "沙巴 · 山打根"
            elif any(k in scope_text for k in ["亚庇", "哥打京那巴鲁"]):
                return "沙巴 · 亚庇"
            elif "斗湖" in scope_text:
                return "沙巴 · 斗湖"
            elif "丹南" in scope_text or "rundum" in scope_text:
                return "沙巴 · 丹南"
            elif "根地咬" in scope_text:
                return "沙巴 · 根地咬"
            elif "仙本那" in scope_text:
                return "沙巴 · 仙本那"
            elif "拿笃" in scope_text:
                return "沙巴 · 拿笃"
            elif any(k in scope_text for k in ["特鲁必", "特鲁皮德", "telupid"]):
                return "沙巴 · 特鲁必"
        return "沙巴要闻"
    return "大马综合"


# 干扰词/比喻词清洗：在提取配图关键词前先剥离，杜绝误触发舞台、野餐、会议室等场景
MATCHING_NOISE_PHRASES = [
    "国际舞台", "世界舞台", "历史舞台", "政治舞台", "经济舞台", "登上舞台", "推向国际舞台",
    "特别报道", "逐项核实", "深度报道", "综合报道", "快讯",
    "家庭用户", "居民家庭", "每户家庭",
    "议员促请", "议员促", "州议员呼吁", "州议员促", "议员呼吁", "受促",
]


def sanitize_text_for_matching(text: str) -> str:
    """剥离中括号标签、报道套话与比喻性干扰词，降低关键词误触发率"""
    t = (text or "").lower()
    t = re.sub(r'\[[^\]]{1,12}\]', ' ', t)
    for phrase in MATCHING_NOISE_PHRASES:
        t = t.replace(phrase.lower(), ' ')
    t = re.sub(r'\s+', ' ', t).strip()
    return t


# 严格主题禁配黑名单：高敏/强特征主题绝不允许落入不相关或冒犯性画面
FORBIDDEN_SCENE_GUARDRAILS = [
    {
        "topic": "讣告与哀悼",
        "triggers": ["逝世", "去世", "离世", "病逝", "享年", "吊唁", "哀悼", "讣告", "追悼", "丧礼", "遇难", "身亡", "殉职"],
        "forbidden_patterns": [
            "stage_singing", "concert", "ballot", "family_in_community_park",
            "lanterns", "night_market", "soccer", "badminton", "sprinters",
            "digital_shield", "stock_market", "oil_palm", "local_pasar", "taxis", "officers_inspecting_bus"
        ],
    },
    {
        "topic": "水灾涨潮与桥面安全",
        "triggers": ["涨潮", "高潮", "海水淹没", "桥面", "下沉", "水灾", "洪灾", "豪雨", "暴雨", "季候风", "淹水", "水位", "疏散中心", "闪电水灾"],
        "forbidden_patterns": [
            "government_council", "roundtable", "handshake", "stage_singing",
            "ballot", "family_in_community_park", "digital_shield", "stock_market", "medical_staff"
        ],
    },
    {
        "topic": "电力电费与电网",
        "triggers": ["电费", "电价", "每度", "燃料调整", "电表", "用电", "停电", "断电", "电网", "电供", "变电站", "电缆", "电塔", "sesb", "tnb", "能源转型"],
        "forbidden_patterns": [
            "family_in_community_park", "stage_singing", "ballot", "digital_shield",
            "local_pasar", "medical_staff", "government_council"
        ],
    },
    {
        "topic": "供水水务工程",
        "triggers": ["供水", "水务", "水压", "断水", "制水", "输水管", "储水箱", "水管", "水质", "水槽车", "水务局", "jans", "jabatan air"],
        "forbidden_patterns": [
            "government_council", "roundtable", "family_in_community_park",
            "stage_singing", "ballot", "digital_shield", "medical_staff"
        ],
    },
    {
        "topic": "铁路快铁与公共交通票价",
        "triggers": ["klia ekspres", "ekspres", "铁道", "高铁", "列车", "火车", "快铁", "轻快铁", "捷运", "lrt", "mrt", "ktm", "erl", "机场快线", "票价调高", "单程票价"],
        "forbidden_patterns": [
            "digital_shield", "ballot", "stage_singing", "family_in_community_park", "medical_staff"
        ],
    },
    {
        "topic": "国家政策新措施与预算",
        "triggers": ["新措施", "新政", "财政预算", "预算案", "印花税", "所得税", "税率", "法令生效", "新规"],
        "forbidden_patterns": [
            "ballot", "medical_staff", "stage_singing", "family_in_community_park", "local_pasar"
        ],
    },
]

# 通用安全兜底白名单（仅当未命中任何主题规则时使用，严禁随机/按字母序落到投票箱、演唱会、数字盾牌、车祸等强特征画面）
NEUTRAL_FALLBACK_PATTERNS: Dict[str, List[str]] = {
    "sabah": [
        "sabah_state_administrative",
        "administrative_center_with_econo",
        "borneo_rainforest_twilight",
        "rainforest_at_twilight",
        "drivers_conversing_at_transport_hub",
    ],
    "national": [
        "governmental_pillars_and_modern",
        "administrative_center_with_econo",
        "handshake_in_corporate_boardroom",
        "stock_market_financial_chart",
    ],
    "general": [
        "administrative_center_with_econo",
        "governmental_pillars_and_modern",
        "handshake_in_corporate_boardroom",
        "taxis_lined_up_at_hub",
        "drivers_conversing_at_transport_hub",
    ],
    "sports": [
        "soccer_match_stadium",
        "badminton_athlete",
        "sprinters_bursting",
    ],
}

# 全局高优先级标题语义关键词映射规则 (命中时跨全库 assets/bg_pool/** 4 个子文件夹优先检索与抽取)
GLOBAL_KEYWORD_RULES = [
    # ------------------------------------------------------------------
    # 优先级 8.0: 讣告/悼念（绝对最高优先级，庄重自然/纪念建筑意象，绝不配舞台/庆典）
    # ------------------------------------------------------------------
    {
        "name": "讣告悼念纪念",
        "keywords": [
            "逝世", "去世", "离世", "病逝", "享年", "吊唁", "哀悼", "讣告",
            "追悼", "丧礼", "默哀", "悼念"
        ],
        "patterns": [
            "borneo_rainforest_twilight",
            "rainforest_at_twilight",
            "governmental_pillars_and_modern",
            "sabah_state_administrative",
            "administrative_center_with_econo",
        ],
        "priority": 8.0,
    },

    # ------------------------------------------------------------------
    # 优先级 7.5: 强视觉专属民生基础设施（电费电网、供水水务、铁路快铁、涨潮木桥/水灾）
    # ------------------------------------------------------------------
    {
        "name": "电费电价与电力电网",
        "keywords": [
            "电费", "电价", "每度", "燃料调整", "电表", "用电", "电网", "变电站",
            "电供", "电力", "断电", "停电", "sesb", "tnb", "能源转型", "电缆",
            "海底电缆", "东盟电网", "电塔"
        ],
        "patterns": [
            "power_transmission_towers",
            "power_towers_and_water_infrastru",
            "utility_workers_maintaining_powe",
            "utility_workers_managing_power_l",
            "utility_workers_repairing_power_",
        ],
        "priority": 7.5,
    },
    {
        "name": "供水系统与水务工程",
        "keywords": [
            "供水", "水务", "水压", "断水", "制水", "输水管", "储水箱", "水管",
            "水质", "水槽车", "水务局", "jans", "jabatan air", "水务工程"
        ],
        "patterns": [
            "image_20261109_210740",
            "image_20261109_210654",
            "power_towers_and_water_infrastru",
        ],
        "priority": 7.5,
    },
    {
        "name": "铁路机场快铁与轨道票价",
        "keywords": [
            "klia ekspres", "ekspres", "机场快线", "快铁", "轻快铁", "捷运",
            "铁道", "高铁", "列车", "火车", "lrt", "mrt", "ktm", "erl",
            "票价调高", "单程票价", "kl sentral"
        ],
        "patterns": [
            "train_and_airplane_crossing_skyline",
            "train_and_airplane_streaking_sky",
        ],
        "priority": 7.5,
    },
    {
        "name": "涨潮水村桥面与海水淹没",
        "keywords": [
            "涨潮", "高潮", "潮汐", "海水淹没", "桥面", "甘榜", "sim-sim", "森森",
            "水上屋", "木桥", "下沉", "海平面", "沿海低洼"
        ],
        "patterns": [
            "image_20261109_210226",
            "image_20261109_210247",
            "rainstorm_in_coastal_town",
            "tropical_rainstorm_in_coastal_town",
            "image_20261109_210433",
        ],
        "priority": 7.5,
    },

    # ------------------------------------------------------------------
    # 优先级 7.0: 金融股市、宏观政策新措施与财政税收
    # ------------------------------------------------------------------
    {
        "name": "金融股市大盘经济",
        "keywords": [
            "马股", "股市", "综指", "收低", "收高", "投资者", "外围走势", "汇率",
            "令吉", "股价", "金融", "银行", "大盘", "牛市", "熊市", "闭市",
            "挂牌", "上市", "财报", "企业财报", "klci", "富时", "证券", "债券",
            "隔夜政策利率", "opr", "通胀", "外资"
        ],
        "patterns": [
            "stock_market_financial_chart",
            "stock_market",
            "financial_chart",
            "administrative_center_with_econo",
            "golden_scales",
            "handshake_in_corporate_boardroom"
        ],
        "priority": 7.0,
    },
    {
        "name": "国家新措施政策预算与税费",
        "keywords": [
            "新措施", "新政", "财政预算", "预算案", "印花税", "所得税", "税率",
            "税收", "财政", "公账会", "拨款", "州收入", "国库", "储备金",
            "突破30亿", "收入突破", "超出原定目标", "经贸", "经济增长"
        ],
        "patterns": [
            "governmental_pillars_and_modern",
            "administrative_center_with_econo",
            "stock_market_financial_chart",
            "handshake_in_corporate_boardroom",
        ],
        "priority": 6.8,
    },

    # ------------------------------------------------------------------
    # 优先级 6.0: 专项高频场景精准隔离（足球、羽球、开学教育、航空直航、政务会议、巴刹、歌唱演出）
    # ------------------------------------------------------------------
    {
        "name": "足球赛事运动",
        "keywords": [
            "足球", "u16", "u17", "u18", "u19", "u20", "u23", "青年队", "迎战", "关岛", "大胜", "亚少杯", "亚青赛",
            "亚洲杯", "世界杯", "世预赛", "超级联赛", "联赛", "进球", "球赛", "胜关岛",
            "国足", "马来虎", "射门", "点球", "角球", "足总", "足总杯", "足协",
            "足球赛", "绿茵", "球星", "前锋", "后卫", "门将", "英超", "欧冠",
            "西甲", "德甲", "意甲", "法甲", "sabah fc", "jdt", "kuching city"
        ],
        "patterns": [
            "soccer_match_stadium_green_pitch",
            "soccer_match_stadium",
            "soccer_youth_match_floodlight",
            "football_match_players_competing",
            "soccer_player_executing_volley_kick",
            "soccer_player"
        ],
        "priority": 6.5,
    },
    {
        "name": "羽球赛事运动",
        "keywords": [
            "羽球", "羽毛球", "bam", "bwf", "钦庆", "世界排名", "跃升", "连夺两冠", "大师赛", "公开赛",
            "总决赛", "赖沛君", "许邦荣", "男双", "混双", "女双", "男单", "女单",
            "双打", "单打", "李梓嘉", "谢定峰", "苏伟译", "跳杀", "汤杯", "尤杯",
            "苏迪曼杯", "全英赛", "世锦赛", "大马混双", "大马男双", "大马女双", "羽总"
        ],
        "patterns": ["badminton_athlete", "athlete_performing_jumping_smash"],
        "priority": 6.5,
    },
    {
        "name": "学校教育与开学援助",
        "keywords": [
            "开学", "开学援助金", "学校", "学生", "教师", "华校", "独中",
            "教育部", "spm", "校舍", "校园", "升学"
        ],
        "patterns": ["students_raising_hands_in_classroom"],
        "priority": 6.2,
    },
    {
        "name": "机场航空与直航航线",
        "keywords": [
            "直航", "直飞", "航线", "航空", "航班", "机票", "亚航", "airasia",
            "机场", "客机", "民航", "搭客大厦", "跑道", "机舱", "停机坪"
        ],
        "patterns": ["airplane_taxiing_at_airport_term", "airplane_taxiing_on_airport_runway", "airplane_taxiing"],
        "priority": 6.2,
    },
    {
        "name": "政务会议官方商讨",
        "keywords": [
            "开会", "工作会议", "协调会", "会晤", "对话会", "圆桌会议", "座谈会",
            "官访", "汇报会", "政务会议", "联席会议", "闭门会议", "内阁会议",
            "双边会谈", "拜会", "常月会议", "例常会议", "防灾会议", "召开会议"
        ],
        "patterns": [
            "government_council_roundtable_meeting",
            "government_council_committee_meeting",
            "official_state_assembly_roundtable",
            "government_officials_roundtable_meeting",
            "handshake_in_corporate_boardroom",
            "administrative_center"
        ],
        "priority": 6.0,
    },
    {
        "name": "巴刹集市社区小贩",
        "keywords": [
            "巴刹", "pasar", "小贩", "摊贩", "金凤市场", "中央巴刹",
            "早市", "夜市", "菜市场", "湿巴刹", "商贩", "摊位", "菜市", "街市",
            "街坊", "民生小贩", "熟食档", "市集", "小商贩"
        ],
        "patterns": [
            "local_pasar_market_morning",
            "sandakan_central_market_pasar",
            "local_pasar_market_vendors",
            "morning_market_community_bazaar",
            "lanterns_glowing_at_night_market",
            "night_market_street"
        ],
        "priority": 6.0,
    },
    {
        "name": "歌唱演出舞台文艺",
        "keywords": [
            "歌唱赛", "歌唱", "歌唱选拔", "金杯赛", "演唱会", "歌手", "音乐会",
            "汇演", "文艺晚会", "合唱", "声乐", "才艺赛", "乐队演出"
        ],
        "patterns": [
            "stage_singing_contest_performance",
            "cultural_singing_contest_stage",
            "stage_vocal_performance_lights",
            "musical_stage_concert_celebration"
        ],
        "priority": 6.0,
    },
    {
        "name": "城市游行封路与夜间庆典灯光",
        "keywords": [
            "新年游行", "游行", "花车", "城市灯光", "灯光秀", "倒数", "封路",
            "武吉免登", "跨年", "烟花"
        ],
        "patterns": [
            "lanterns_glowing_at_night_market",
            "night_market_street_illustration",
            "train_and_airplane_streaking_sky",
            "taxis_lined_up_at_hub",
        ],
        "priority": 5.8,
    },

    # ------------------------------------------------------------------
    # 优先级 5.0: 司法反贪、治安排爆、道路基建、暴雨灾害与生态
    # ------------------------------------------------------------------
    {
        "name": "智能手机数码科技",
        "keywords": ["小米", "手机", "数码", "xiaomi", "apple", "5g", "芯片", "数码产品", "智能设备", "电子产品", "人工智能"],
        "patterns": ["digital_shield_and_circuit_nodes", "golden_digital_shield"],
        "priority": 5.0,
    },
    {
        "name": "法庭司法反贪",
        "keywords": [
            "法庭", "审讯", "反贪", "控状", "司法", "法院", "审理", "判决", "上诉", "律师",
            "提控", "官司", "法官", "合议庭", "净税收", "判刑", "入狱", "坐牢", "判监", "煽动", "控告", "起诉", "罪名", "定罪", "法令"
        ],
        "patterns": ["golden_scales_and_gavel", "golden_scales_of_justice", "golden_scales"],
        "priority": 5.0,
    },
    {
        "name": "历史路线自然生态",
        "keywords": [
            "丹南", "rundum", "历史路线", "自然景观", "历史与自然",
            "雨林", "热带雨林", "观鸟", "犀鸟", "生态", "神山", "森林", "林业", "野生动物", "动植物",
            "大象", "象群", "野象", "特鲁必", "特鲁皮德"
        ],
        "patterns": ["borneo_rainforest", "rainforest_at_twilight", "rhinoceros_hornbill"],
        "priority": 5.0,
    },
    {
        "name": "暴雨气象水灾",
        "keywords": [
            "水灾", "灾黎", "灾民", "水位", "淹水", "救援单位", "避难中心", "疏散中心", "暴雨", "洪灾", "积水",
            "季候风", "风潮", "气象", "救援艇", "救援船", "海浪", "雷暴", "豪雨", "强风", "狂风",
            "恶劣天气", "降雨", "气象局", "警报"
        ],
        "patterns": ["tropical_rainstorm", "rainstorm", "rescue-boat", "image_20261109_210317", "image_20261109_210433", "image_20261109_210247", "image_20261109_210226"],
        "priority": 5.5,
    },
    {
        "name": "未爆弹与现场排爆警戒",
        "keywords": ["未爆弹", "销毁", "千磅", "两枚", "炸弹", "排爆", "爆炸物", "弹头", "空投炸弹"],
        "patterns": ["officers_inspecting_bus_at_check"],
        "priority": 5.0,
    },
    {
        "name": "警方斗殴缉捕治安",
        "keywords": [
            "两派人马", "斗殴", "警方", "逮捕", "再拘", "拘捕", "贩毒", "毒品", "涉毒", "缉毒",
            "防暴", "伤亡", "命案", "嫌犯", "扣留", "打架", "械斗", "追捕", "落网", "扫荡",
            "突击", "盘查", "搜查", "抓捕", "警区", "联合行动"
        ],
        "patterns": ["investigators_outside_tropical", "investigators_at_tropical_villa"],
        "priority": 5.5,
    },
    {
        "name": "道路基建工程",
        "keywords": ["泛婆大道", "泛婆", "调查泛婆", "公路工程", "大道工程", "修路", "铺路", "大桥工程", "路段维修", "公路建设", "高架桥工程", "桥梁建设", "山坡修复"],
        "patterns": ["engineers_overlooking_highway", "drivers_conversing_at_transport_hub"],
        "priority": 5.0,
    },
    {
        "name": "田径短跑",
        "keywords": ["田径", "短跑", "起跑", "飞人", "金牌", "健儿", "跨栏", "百米", "接力", "短跑好手"],
        "patterns": ["sprinters_bursting"],
        "priority": 5.0,
    },

    # ------------------------------------------------------------------
    # 优先级 4.0: 外交商贸、国家旅游启动与内阁政局要闻
    # ------------------------------------------------------------------
    {
        "name": "外交经贸伙伴",
        "keywords": ["马法", "战略伙伴", "稀土", "出口管制", "放宽", "外交", "双边", "建交", "备忘录", "mou", "签约", "商业合作"],
        "patterns": ["handshake_in_corporate_boardroom", "governmental_pillars"],
        "priority": 4.5,
    },
    {
        "name": "国家旅游年与地标推广",
        "keywords": ["visit malaysia", "visit sabah", "旅游年", "旅游推广", "大马旅游"],
        "patterns": ["train_and_airplane_streaking_sky", "administrative_center_with_econo", "governmental_pillars_and_modern"],
        "priority": 4.5,
    },
    {
        "name": "内阁政局要闻",
        "keywords": ["安华", "政府稳固", "改组内阁", "内阁", "大臣", "辞职信", "御准", "首长", "首相", "国会", "州务大臣", "竞选", "助选", "政党", "部长", "州政府", "议席", "解散国会", "提前解散", "执政", "希盟", "国盟", "国阵", "沙盟"],
        "patterns": ["governmental_pillars", "administrative_center", "sabah_state_administrative", "handshake_in_corporate_boardroom", "golden_scales"],
        "priority": 4.0,
    },

    # ------------------------------------------------------------------
    # 优先级 3.0: 选举、海事、民生福利、医疗、农业、交通事故、网络安全、海洋
    # ------------------------------------------------------------------
    {
        "name": "选举投票与选情",
        "keywords": ["州选", "大选", "补选", "投票", "选民", "选委会", "胜选", "席位"],
        "patterns": ["ballots_cast_in_ballot_box", "casting_ballot_in_civic_hall"],
        "priority": 4.0,
    },
    {
        "name": "海上搜救与海事执法",
        "keywords": ["失踪", "寻人", "搜救", "海警", "水警", "海上", "海域", "渔船", "溺水", "巡逻艇", "截查", "走私", "偷渡"],
        "patterns": ["maritime_patrol_boat", "patrol_boat_scanning"],
        "priority": 4.0,
    },
    {
        "name": "民生福利与社区家庭",
        "keywords": ["福利", "主妇", "妇女", "弱势群体", "援助金", "津贴", "社区", "亲子", "公园"],
        "patterns": ["family_in_community_park"],
        "priority": 3.0,
    },
    {
        "name": "医疗卫生与医院",
        "keywords": ["医院", "医疗", "医生", "卫生部", "病患", "诊所", "疫苗", "骨痛热症"],
        "patterns": ["medical_staff_reviewing_digital"],
        "priority": 3.5,
    },
    {
        "name": "油棕种植与农业",
        "keywords": ["油棕", "棕油", "种植", "农业", "农民", "原产品", "园丘"],
        "patterns": ["oil_palm_plantation", "sabah_oil_palm_plantation"],
        "priority": 3.5,
    },
    {
        "name": "陆路交通与事故",
        "keywords": ["车祸", "碰撞", "路障", "查大巴", "长巴取缔", "截查长巴", "德士违规", "客货车事故", "翻车", "追尾", "交通违规", "交警执勤", "路检", "长巴", "德士"],
        "patterns": ["officers_inspecting_bus", "image_20261109_205524", "image_20261109_205602", "image_20261109_205757", "taxis_lined_up", "drivers_conversing"],
        "priority": 3.5,
    },
    {
        "name": "网络科技安全",
        "keywords": ["诈骗", "黑客", "网络安全", "防骗", "电诈", "网络犯罪", "信息安全", "科技教育"],
        "patterns": ["digital_shield", "golden_digital_shield"],
        "priority": 3.5,
    },
    {
        "name": "海洋海岛与珊瑚潜水",
        "keywords": ["海洋", "潜水", "珊瑚", "海龟", "海岛", "浮潜", "海洋公园"],
        "patterns": ["underwater_coral_reef", "split_ocean_coral_reef"],
        "priority": 3.5,
    },
]

# 备选字体查找列表
FONT_CANDIDATES = [
    # Windows
    "C:/Windows/Fonts/msyhbd.ttc",       # 微软雅黑 Bold
    "C:/Windows/Fonts/msyh.ttc",         # 微软雅黑
    "C:/Windows/Fonts/simhei.ttf",       # 黑体
    "C:/Windows/Fonts/NotoSansSC-VF.ttf",# Noto Sans SC
    "C:/Windows/Fonts/simsun.ttc",       # 宋体
    # Linux / Ubuntu (GitHub Actions)
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

_CACHED_FONT_PATH: Optional[str] = None

def get_best_font_path() -> Optional[str]:
    """探测并缓存最佳中文字体路径"""
    global _CACHED_FONT_PATH
    if _CACHED_FONT_PATH and os.path.exists(_CACHED_FONT_PATH):
        return _CACHED_FONT_PATH

    for fp in FONT_CANDIDATES:
        if os.path.exists(fp):
            _CACHED_FONT_PATH = fp
            return fp
    return None

def load_font(size: int, index: int = 0) -> ImageFont.FreeTypeFont:
    """加载指定字号的中文字体，失败时返回系统默认"""
    fp = get_best_font_path()
    if fp:
        try:
            return ImageFont.truetype(fp, size=size, index=index)
        except Exception:
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                pass
    return ImageFont.load_default()

def normalize_cover_date(date_str: Optional[str] = None) -> Tuple[str, str]:
    """
    统一将日期标准化为:
    1. display: 'YYYY.MM.DD · MYT' (印制在封面右上角邮戳)
    2. file_prefix: 'YYYYMMDD' (文件名前缀)
    确保每次运行都强制按当日最新日期重新渲染覆盖，绝不复用旧日期缓存
    """
    now = get_myt_now()
    if not date_str:
        return now.strftime("%Y.%m.%d · MYT"), now.strftime("%Y%m%d")

    m = re.search(r'(\d{4})[-./](\d{1,2})[-./](\d{1,2})', str(date_str))
    if m:
        y = m.group(1)
        m_val = int(m.group(2))
        d_val = int(m.group(3))
        return f"{y}.{m_val:02d}.{d_val:02d} · MYT", f"{y}{m_val:02d}{d_val:02d}"
    return now.strftime("%Y.%m.%d · MYT"), now.strftime("%Y%m%d")

def clean_old_covers(days: int = 7) -> int:
    """自动清理 covers 目录下超过指定天数的旧图片"""
    if not COVERS_DIR.exists():
        return 0
    now_ts = datetime.now().timestamp()
    limit_ts = now_ts - (days * 86400)
    cleaned = 0
    for f in COVERS_DIR.glob("*.jpg"):
        try:
            if f.stat().st_mtime < limit_ts:
                f.unlink()
                cleaned += 1
        except Exception:
            pass
    return cleaned

def create_bottom_gradient_mask(width: int = 1200, height: int = 675, navy_rgb: Tuple[int, int, int] = (10, 25, 47)) -> Image.Image:
    """
    创建深海蓝渐进遮罩层：
    画面上半部分（0%~55% 高度）完全透明（alpha=0），原图明亮主体 100% 完整展现；
    画面下半部分（55%~100% 高度）平滑过渡叠加深海蓝，RGBA 透明度平滑增至 225。
    """
    gradient = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(gradient)

    y_start = int(height * 0.55)  # 371px
    span = float(height - 1 - y_start)
    for y in range(y_start, height):
        t = min(1.0, (y - y_start) / span)
        # 使用平滑缓动曲线：保证 55% 处羽化无硬边，底部达到 225
        alpha = int(round((t ** 1.3) * 225))
        draw.line([(0, y), (width, y)], fill=(navy_rgb[0], navy_rgb[1], navy_rgb[2], alpha))

    return gradient

# 全局缓存单例渐变层以提升大批量合成性能
_CACHED_GRADIENT: Optional[Image.Image] = None

def get_gradient_layer() -> Image.Image:
    global _CACHED_GRADIENT
    if _CACHED_GRADIENT is None:
        _CACHED_GRADIENT = create_bottom_gradient_mask(1200, 675, (10, 25, 47))
    return _CACHED_GRADIENT

class CoverGenerator:
    """
    杂志风封面动态合成器
    """
    def __init__(self, bg_pool_dir: Optional[Path] = None, covers_dir: Optional[Path] = None):
        self.bg_pool_dir = bg_pool_dir or BG_POOL_DIR
        self.covers_dir = covers_dir or COVERS_DIR
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        self.used_images_today: Set[str] = set()
        self._load_all_pool_images()

    def _load_all_pool_images(self):
        """扫描并按板块归类所有可用底图，同时维护全库列表"""
        self.pool_map: Dict[str, List[Path]] = {
            "sabah": [],
            "national": [],
            "sports": [],
            "general": []
        }
        self.all_images: List[Path] = []
        if not self.bg_pool_dir.exists():
            return

        for cat in self.pool_map.keys():
            cat_dir = self.bg_pool_dir / cat
            if cat_dir.exists():
                imgs = [p for p in cat_dir.glob("*.jpg") if p.is_file()]
                sorted_imgs = sorted(imgs, key=lambda x: x.name)
                self.pool_map[cat] = sorted_imgs
                self.all_images.extend(sorted_imgs)

    def _get_forbidden_patterns(self, clean_title: str, clean_detail_head: str) -> Set[str]:
        """根据标题（及正文首段）高敏主题返回绝对禁止匹配的底图前缀/模式集合"""
        forbidden: Set[str] = set()
        for guard in FORBIDDEN_SCENE_GUARDRAILS:
            if any(t in clean_title for t in guard["triggers"]) or any(t in clean_detail_head for t in guard["triggers"]):
                for pat in guard["forbidden_patterns"]:
                    forbidden.add(pat.lower())
        return forbidden

    def select_background(self, category: str, title: str, detail: str = "") -> Path:
        """
        严格主题-视觉映射引擎（禁止通用/随机错配）：
        1. 先清洗标题与正文首段中的干扰词/比喻词（如“国际舞台”、“家庭用户”、“议员促”）；
        2. 触发高敏主题禁配黑名单（如讣告禁配舞台、涨潮禁配会议室、电费禁配野餐、铁路禁配盾牌）；
        3. 第一阶段仅按清洗后的【标题】做全局语义精准匹配，避免长报道正文旁支词劫持配图；
        4. 第二阶段仅在标题无命中时，才回退到正文前 220 字做辅助匹配；
        5. 第三阶段使用中性编辑白名单兜底（严禁按字母序落入投票箱/数字盾牌/演唱会等强特征图）；
        6. 全程保证同日 12~15 条新闻零撞图。
        """
        search_title = sanitize_text_for_matching(title)
        search_detail_head = sanitize_text_for_matching((detail or "")[:220])

        # 体育类关键词自动将归类修正为 sports
        is_sports_topic = any(kw in search_title for kw in [
            "足球", "u16", "u17", "u18", "u19", "u20", "u23", "青年队", "迎战", "球赛",
            "进球", "羽球", "羽毛球", "大师赛", "公开赛", "男双", "女双", "混双", "男单", "女单", "友谊赛", "足总杯", "超级联赛"
        ])
        if is_sports_topic:
            category = "sports"

        # 根据分类构建可用底图候选池（严禁体育与非体育混用，全国新闻禁选沙巴特有建筑/动植物）
        if category == "sports":
            available_pool = [img for img in self.pool_map.get("sports", []) if img.name not in self.used_images_today]
            if not available_pool:
                available_pool = self.pool_map.get("sports", [])
        else:
            available_pool = [img for img in self.all_images if img.parent.name != "sports" and img.name not in self.used_images_today]
            if category == "national":
                available_pool = [img for img in available_pool if not (img.name.lower().startswith("sabah_") or img.name.lower().startswith("borneo_"))]

        # 应用主题禁配护栏（从候选池中硬剔除不合规底图）
        forbidden_pats = self._get_forbidden_patterns(search_title, search_detail_head)
        if forbidden_pats:
            guarded_pool = [
                img for img in available_pool
                if not any(fp in img.name.lower() for fp in forbidden_pats)
            ]
            if guarded_pool:
                available_pool = guarded_pool

        def _score_against_text(text_to_match: str, use_priority: bool) -> Optional[Path]:
            best_cand: Optional[Path] = None
            best_score = 0.0
            for rule in GLOBAL_KEYWORD_RULES:
                hits = sum(1 for kw in rule["keywords"] if kw.lower() in text_to_match)
                if hits == 0:
                    continue
                priority = rule.get("priority", 1.0) if use_priority else min(rule.get("priority", 1.0), 4.0)
                rule_weight = (hits * 10.0) * priority
                patterns = rule["patterns"]
                for img in available_pool:
                    fname_lower = img.name.lower()
                    for pat_idx, pat in enumerate(patterns):
                        pat_lower = pat.lower()
                        if pat_lower in fname_lower:
                            pat_rank_bonus = (len(patterns) - pat_idx) * 8.0
                            score = (rule_weight * 10.0) + pat_rank_bonus
                            if fname_lower.startswith(pat_lower):
                                score += 6.0
                            if img.parent.name == category:
                                score += 12.0
                            if score > best_score:
                                best_score = score
                                best_cand = img
            return best_cand

        # ------------------------------------------------------------------
        # 步骤 1: 标题优先精准匹配（绝不被正文旁支词劫持）
        # ------------------------------------------------------------------
        best_candidate = _score_against_text(search_title, use_priority=True)

        # ------------------------------------------------------------------
        # 步骤 2: 标题无命中时，才回退到正文前 220 字做辅助匹配
        # ------------------------------------------------------------------
        if best_candidate is None and search_detail_head:
            best_candidate = _score_against_text(search_detail_head, use_priority=False)

        if best_candidate is not None:
            self.used_images_today.add(best_candidate.name)
            return best_candidate

        # ------------------------------------------------------------------
        # 步骤 3: 中性白名单安全兜底（禁止随机/字母序落到投票箱、演唱会、数字盾牌等）
        # ------------------------------------------------------------------
        cat = category if category in self.pool_map else "general"
        neutral_pats = NEUTRAL_FALLBACK_PATTERNS.get(cat, NEUTRAL_FALLBACK_PATTERNS["general"])
        for npat in neutral_pats:
            for img in available_pool:
                if npat in img.name.lower():
                    self.used_images_today.add(img.name)
                    return img

        # 跨板块中性兜底（非体育）
        if cat != "sports":
            all_neutral = (
                NEUTRAL_FALLBACK_PATTERNS["national"]
                + NEUTRAL_FALLBACK_PATTERNS["general"]
                + NEUTRAL_FALLBACK_PATTERNS["sabah"]
            )
            for npat in all_neutral:
                for img in available_pool:
                    if npat in img.name.lower():
                        self.used_images_today.add(img.name)
                        return img

        # 极端兜底：从剩余合规池中剔除强特征误配底图后选择
        cat_unused = [img for img in available_pool if img.parent.name == cat]
        hyper_specific_prefixes = (
            "airplane_", "maritime_patrol_boat", "patrol_boat", "split_ocean", "underwater_coral",
            "ballots_cast", "casting_ballot", "stage_singing", "digital_shield", "golden_digital_shield",
            "medical_staff", "students_raising_hands", "family_in_community_park",
            "local_pasar", "oil_palm", "sabah_oil_palm", "rhinoceros_hornbill", "image_20261109_205"
        )
        safe_unused = [img for img in cat_unused if not img.name.lower().startswith(hyper_specific_prefixes)]
        if safe_unused:
            cat_unused = safe_unused
        elif not cat_unused:
            cat_unused = available_pool or self.pool_map.get(cat, []) or self.all_images

        if not cat_unused:
            raise FileNotFoundError(f"底图库 assets/bg_pool/ 中没有可用图片！请先运行 scripts/import_bg_pool.py。")

        fallback_img = cat_unused[0]
        self.used_images_today.add(fallback_img.name)
        return fallback_img

    def wrap_title(self, text: str, font: ImageFont.FreeTypeFont, max_width: int = 1080) -> List[str]:
        """自适应将标题拆分为 1~2 行"""
        # 清除核实中括号等标签
        clean_text = re.sub(r'\[.*?\]', '', text).strip()

        # 测试单行是否放得下
        bbox = font.getbbox(clean_text)
        if (bbox[2] - bbox[0]) <= max_width:
            return [clean_text]

        # 拆分为 2 行：优先在中文标点（，：；、—）处折行，其次才考虑空格（避免拆开“1 月”、“2027 年”等数字+单位组合）
        total_len = len(clean_text)
        mid = total_len // 2
        break_point = mid
        punct_found = False
        for offset in range(max(1, total_len // 3)):
            for cand in [mid - offset, mid + offset]:
                if 0 < cand < total_len - 1 and clean_text[cand] in ["，", "：", "；", "、", "—"]:
                    break_point = cand + 1
                    punct_found = True
                    break
            if punct_found:
                break
        if not punct_found:
            for offset in range(max(1, total_len // 4)):
                for cand in [mid - offset, mid + offset]:
                    if 0 < cand < total_len - 1 and clean_text[cand] in [" ", "-"]:
                        # 避免在数字与中文时间/量词（如 1 月、2027 年、10 项）之间断行
                        if clean_text[cand] == " " and clean_text[cand - 1].isdigit() and clean_text[cand + 1] in "年月日项人名条度仙":
                            continue
                        break_point = cand + (0 if clean_text[cand] == " " else 1)
                        break
                if break_point != mid:
                    break

        line1 = clean_text[:break_point].strip()
        line2 = clean_text[break_point:].strip()

        # 校验 line1 和 line2 宽度，若超长加省略号
        def clamp_line(line_str: str) -> str:
            while len(line_str) > 4 and (font.getbbox(line_str + "...")[2] - font.getbbox(line_str + "...")[0]) > max_width:
                line_str = line_str[:-1]
            return line_str + ("..." if len(line_str) < len(clean_text) else "")

        b1 = font.getbbox(line1)
        if (b1[2] - b1[0]) > max_width:
            line1 = clamp_line(line1)

        b2 = font.getbbox(line2)
        if (b2[2] - b2[0]) > max_width:
            line2 = clamp_line(line2)

        return [line1, line2]

    def generate_cover(
        self,
        category: str,
        title: str,
        detail: str = "",
        date_str: Optional[str] = None,
        article_id: Optional[str] = None
    ) -> str:
        """
        动态合成一张 1200x675 杂志风封面并保存为 jpg
        返回相对于仓库根目录的路径，如 './assets/covers/cover_xxx.jpg'
        """
        # 规范化日期格式与前缀，确保封面右上角永远印制当日规范日期
        date_display, date_file_prefix = normalize_cover_date(date_str)

        # 1. 挑选底图
        bg_file = self.select_background(category, title, detail)
        self.last_selected_bg = bg_file

        # 2. 载入并缩放底图至 1200x675
        with Image.open(bg_file) as raw_img:
            if raw_img.mode != "RGB":
                raw_img = raw_img.convert("RGB")
            if raw_img.size != (1200, 675):
                raw_img = raw_img.resize((1200, 675), Image.Resampling.LANCZOS)
            canvas = raw_img.copy()

        # 3. 叠加底部深海蓝渐进遮罩（55%~100% 高度）
        canvas_rgba = canvas.convert("RGBA")
        gradient_layer = get_gradient_layer()
        canvas_composite = Image.alpha_composite(canvas_rgba, gradient_layer)

        # 创建用于绘制文字和矢量的图层
        draw_layer = Image.new("RGBA", (1200, 675), (0, 0, 0, 0))
        draw = ImageDraw.Draw(draw_layer)

        # 4. 左上角金黄色圆角胶囊徽章（根据实际分类与地名动态计算，解决硬编码）
        badge_text = determine_cover_badge(category, title, detail)
        badge_font = load_font(24)
        bb = badge_font.getbbox(badge_text)
        bw = bb[2] - bb[0]
        bh = bb[3] - bb[1]

        bx0, by0 = 48, 40
        b_pad_x, b_pad_y = 22, 10
        bx1 = bx0 + bw + (b_pad_x * 2)
        by1 = by0 + bh + (b_pad_y * 2)
        badge_radius = (by1 - by0) // 2

        # 绘制胶囊背景与文字
        draw.rounded_rectangle([bx0, by0, bx1, by1], radius=badge_radius, fill=(255, 214, 10, 245))
        # 居中文字
        bt_x = bx0 + b_pad_x - bb[0]
        bt_y = by0 + b_pad_y - bb[1]
        draw.text((bt_x, bt_y), badge_text, font=badge_font, fill=(15, 23, 42, 255))

        # 5. 右上角半透明深色圆角日期邮戳
        stamp_font = load_font(20)
        stamp_text = date_display
        sb = stamp_font.getbbox(stamp_text)
        sw = sb[2] - sb[0]
        sh = sb[3] - sb[1]

        s_pad_x, s_pad_y = 18, 10
        sx1 = 1200 - 48
        sx0 = sx1 - (sw + s_pad_x * 2)
        sy0 = 40
        sy1 = sy0 + sh + s_pad_y * 2
        stamp_radius = 12

        draw.rounded_rectangle([sx0, sy0, sx1, sy1], radius=stamp_radius, fill=(15, 23, 42, 185), outline=(255, 214, 10, 100), width=1)
        st_x = sx0 + s_pad_x - sb[0]
        st_y = sy0 + s_pad_y - sb[1]
        draw.text((st_x, st_y), stamp_text, font=stamp_font, fill=(248, 250, 252, 240))

        # 6. 底部新闻标题排版（自适应字号，确保 1~2 行内完美排布，无方块乱码）
        target_font_sizes = [50, 46, 42, 38]
        lines = []
        title_font = load_font(target_font_sizes[0])

        for fs in target_font_sizes:
            f_cand = load_font(fs)
            lines_cand = self.wrap_title(title, f_cand, max_width=1080)
            if len(lines_cand) <= 2:
                title_font = f_cand
                lines = lines_cand
                break
        if not lines:
            lines = self.wrap_title(title, title_font, max_width=1080)

        # 计算标题与品牌水印的垂直排版位置
        line_height = int(title_font.size * 1.35)
        total_title_h = len(lines) * line_height

        # 水印字体与文字
        brand_font = load_font(20)
        brand_text = "西门看看网 · 每日晨报"
        brb = brand_font.getbbox(brand_text)

        # 底部基准锚定：让品牌水印距底部约 36px
        brand_y = 675 - 38 - (brb[3] - brb[1])
        title_start_y = brand_y - total_title_h - 18

        # 绘制标题（带柔和阴影，确保在任何背景上极其清晰）
        for idx, line in enumerate(lines):
            ly = title_start_y + (idx * line_height)
            lx = 50
            # 阴影
            draw.text((lx + 2, ly + 2), line, font=title_font, fill=(0, 0, 0, 190))
            # 正文（纯白粗体）
            draw.text((lx, ly), line, font=title_font, fill=(255, 255, 255, 255))

        # 绘制品牌金色小字水印
        draw.text((52 + 1, brand_y + 1), brand_text, font=brand_font, fill=(0, 0, 0, 160))
        draw.text((52, brand_y), brand_text, font=brand_font, fill=(255, 214, 10, 255))

        # 合成最终图层并导出
        final_image = Image.alpha_composite(canvas_composite, draw_layer).convert("RGB")

        # 生成安全唯一文件名
        title_hash = hashlib.md5(title.encode("utf-8")).hexdigest()[:8]
        art_id_str = f"_{article_id}" if article_id else ""
        filename = f"cover_{date_file_prefix}_{category}{art_id_str}_{title_hash}.jpg"
        output_path = self.covers_dir / filename

        final_image.save(output_path, "JPEG", quality=85, optimize=True)
        rel_path = f"./assets/covers/{filename}"
        return rel_path

def generate_covers_for_headlines(headlines: List[Dict[str, Any]], date_str: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    为新闻列表批量生成专属封面，并注入 cover 与 cover_image 字段
    同时清理 7 天前旧封面
    """
    generator = CoverGenerator()
    cleaned = clean_old_covers(days=7)
    if cleaned > 0:
        print(f"[*] 自动清理 {cleaned} 张 7 天前历史旧封面")

    print(f"\n[+] 正在启动杂志风封面动态合成引擎 (共 {len(headlines)} 条新闻)...")
    for idx, item in enumerate(headlines, 1):
        cat = item.get("category", "general")
        title = item.get("title", "")
        detail = item.get("detail", "") or item.get("summary", "")
        art_id = str(item.get("id") or item.get("story_index") or idx)

        cover_path = generator.generate_cover(
            category=cat,
            title=title,
            detail=detail,
            date_str=date_str,
            article_id=art_id
        )
        item["cover"] = cover_path
        item["cover_image"] = cover_path
        bg_name = generator.last_selected_bg.name if hasattr(generator, "last_selected_bg") else ""
        print(f"    ✓ [{idx}/{len(headlines)}] [{cat}] {title[:20]}... -> {cover_path} (底图: {bg_name})")

    print(f"🎉 封面合成全部完成！当日已用不同底图: {len(generator.used_images_today)} 张（同日防撞图保证）\n")
    return headlines

if __name__ == "__main__":
    test_headlines = [
        {"category": "sports", "title": "李梓嘉止步熊本大师赛入选赛，大马男单调整再战", "detail": "羽球名将李梓嘉遗憾出局"},
        {"category": "sabah", "title": "山打根与兰瑙同步展开扫荡行动，71名涉案人员被扣留调查", "detail": "沙巴警方重拳出击联合盘查行动"},
        {"category": "national", "title": "沙巴40%净税收权益上诉案开审，联邦法院定判决日", "detail": "司法焦点法官合议庭"},
        {"category": "general", "title": "热带雨林生物多样性保育研讨会闭幕，犀鸟保护成重点", "detail": "生态保育"},
    ]
    res = generate_covers_for_headlines(test_headlines)
    print("生成结果:", [r["cover"] for r in res])
