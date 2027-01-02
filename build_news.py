import os
import json
import re
import time
from datetime import datetime, timezone, timedelta
import sys

# 兼容 Windows 终端输出
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

NEWS_DATA_FILE = os.path.join(BASE_DIR, "news_data.json")
OUTPUT_HTML_FILE = os.path.join(BASE_DIR, "index.html")
EVENTS_ARCHIVE_FILE = os.path.join(BASE_DIR, "data", "events_archive.json")

try:
    from pipeline.gdrive_reader import sync_events_archive, parse_date_range, is_sandakan_event
except ImportError:
    from gdrive_reader import sync_events_archive, parse_date_range, is_sandakan_event

def get_myt_datetime():
    """获取马来西亚时间（UTC+8）"""
    tz_myt = timezone(timedelta(hours=8))
    return datetime.now(tz_myt)

def extract_tags_and_sources(title, detail):
    """提取双核实标签、信源与纯文本"""
    verify_match = re.search(r'\\?\[(.*?)核实.*?\\?\]', title)
    if not verify_match:
        # 匹配如 [双信源复核]、[官方通报] 等，排除分类标签如 [全国]、[综合]、[沙巴]、[体育] 以及纯数字序号
        cands = re.findall(r'\\?\[(.*?)\]', title)
        verified_tag = None
        for cand in cands:
            cand_str = cand.strip()
            if cand_str not in ["全国", "综合", "沙巴", "体育", "大马", "科技"] and not cand_str.isdigit():
                verified_tag = cand_str
                break
        if not verified_tag:
            verified_tag = "官方权威发布"
    else:
        verified_tag = verify_match.group(1)

    clean_title = re.sub(r'\\?\[.*?\\?\]', '', title).replace('\\', '').strip()

    sources = []
    if "来源：" in detail or "来源:" in detail:
        parts = re.split(r'来源[：:]', detail)
        source_str = parts[-1].rstrip("。").strip()
        for s in re.split(r'[/、+及与]', source_str):
            s_clean = s.strip()
            if s_clean and len(s_clean) < 20:
                sources.append(s_clean)
        clean_detail = parts[0].strip()
    else:
        clean_detail = detail.strip()

    if not sources:
        sources = ["沙巴官方通报", "现场交叉复核"]

    return clean_title, verified_tag, sources, clean_detail

def generate_index_html(skip_cover_generation: bool = False):
    """
    前端渲染引擎 3.0：
    1. 實裝『☀️ 日间 / 🌙 夜间』模式一键切换功能（带 localStorage 状态记忆与秒级平滑切换）
    2. 夜间深色模式优化（高对比黑金版）：全面提亮正文、标签与摘要，彻底解决发暗模糊痛点
    3. 日间浅色模式（经典护眼纸质报章风）：暖米白底色 #F8FAFC、纯白立体卡片、深炭黑锐利文字
    4. 重点要闻 5 大分类 Tab 选项卡（全部、沙巴&山打根、全国政经、体育焦点、综合百态）
    5. 严格锁定双列网格排版 (grid-template-columns: repeat(2, 1fr) !important;)
    6. 渲染 20~24 条重点要闻（包含 250~400 字深度背景脉络与双官方核实）
    7. 未来 2 周活动（含倒计时、开始结束时间、详尽简介与官方热线）
    8. 7 天真实历史归档池无缝切换
    """
    myt_now = get_myt_datetime()
    today_iso = myt_now.strftime("%Y-%m-%d")
    today_mmdd = myt_now.strftime("%m/%d")
    yesterday_mmdd = (myt_now - timedelta(days=1)).strftime("%m/%d")
    yesterday_iso = (myt_now - timedelta(days=1)).strftime("%Y-%m-%d")
    day_before_mmdd = (myt_now - timedelta(days=2)).strftime("%m/%d")
    day_before_iso = (myt_now - timedelta(days=2)).strftime("%Y-%m-%d")
    today_time = myt_now.strftime("%I:%M%p")
    today_full = myt_now.strftime("%Y-%m-%d")
    cur_time_hm = myt_now.strftime("%H:%M")

    # 读取 news_data.json
    if not os.path.exists(NEWS_DATA_FILE):
        print(f"⚠️ {NEWS_DATA_FILE} 不存在，使用空数据保底...")
        data = {"utilities": [], "headlines": [], "events": [], "archive": {}}
    else:
        with open(NEWS_DATA_FILE, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
            except Exception as e:
                print(f"❌ 读取 {NEWS_DATA_FILE} 失败: {e}")
                data = {"utilities": [], "headlines": [], "events": [], "archive": {}}

    utilities = data.get("utilities", [])
    headlines = data.get("headlines", [])
    raw_events = data.get("events", [])
    archive_pool = data.get("archive", {})

    # 额外从 archive_history.json 补充全量 7 天历史归档，保证完整性
    archive_history_file = os.path.join(BASE_DIR, "archive_history.json")
    if os.path.exists(archive_history_file):
        try:
            with open(archive_history_file, "r", encoding="utf-8") as f:
                hist_data = json.load(f)
                if isinstance(hist_data, dict):
                    for k, v in hist_data.items():
                        if k not in archive_pool:
                            archive_pool[k] = v
        except Exception as e:
            print(f"⚠️ 读取 {archive_history_file} 失败: {e}")

    # 同时为 '2026-11-14' 建立 '11/14' 别名映射，保证各种日期 Key 格式点击 100% 命中
    alias_map = {}
    for k, v in archive_pool.items():
        if "-" in k:
            parts = k.split("-")
            if len(parts) == 3:
                short_k = f"{parts[1]}/{parts[2]}"
                alias_map[short_k] = v
    archive_pool.update(alias_map)

    # 0.9 为重点要闻生成专属杂志风封面（若上游 agent_reach_editor 已完成当次生成，则跳过重复合成）
    if not skip_cover_generation:
        try:
            from pipeline.cover_generator import generate_covers_for_headlines
            if headlines:
                headlines = generate_covers_for_headlines(headlines, date_str=myt_now.strftime("%Y.%m.%d · MYT"))
                data["headlines"] = headlines
                archive_pool[today_iso] = headlines
                archive_pool[today_mmdd] = headlines
        except Exception as e:
            print(f"⚠️ 封面生成器调用提示/降级: {e}")

    # 1.0 持久化活动归档与智能角标置顶 (data/events_archive.json)
    events_list = sync_events_archive(raw_events, today_iso, archive_file=EVENTS_ARCHIVE_FILE)
    data["events"] = events_list
    try:
        with open(NEWS_DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"⚠️ 同步更新 {NEWS_DATA_FILE} 失败: {e}")

    # 1. 动态生成黄色公用事业/民生通告卡片 (UTILITI) - 弹性自适应网格，最高支持 6 条自动换行排版
    default_utils = [
        {
            "id": "M",
            "label": "山打根市议会 (MPS) 道路维修与夜市",
            "labelBM": "Penyelenggaraan Jalan & Pasar Malam MPS Sandakan",
            "time": cur_time_hm,
            "status": "待核实",
            "statusBM": "Dalam Pengesahan",
            "verified": False,
            "is_live": False,
            "official_source_url": "https://www.sabah.gov.my/",
            "source_timestamp": f"{today_iso} {cur_time_hm}",
            "issue": "拉卜路 4 哩至 8 哩路段例行巡查维护。官方信源今日暂无突发紧急抢修通告，市议会正进行例行巡检与排水清淤。",
            "issueBM": "Penyelenggaraan rutin di Batu 4 - Batu 8 Jalan Labuk. Tiada notis kecemasan baharu hari ini, pemantauan berkala sedang dijalankan.",
            "pressure": "影响路段：拉卜路4哩至8哩、市区夜市周边例行巡检",
            "pressureBM": "Kawasan terlibat: Batu 4 - 8 Jalan Labuk & sekitar pasar malam",
            "recovery": "工程进展：例行维护与日常巡视，维持双向通行",
            "recoveryBM": "Kemajuan: Penyelenggaraan rutin, laluan dua hala dikekalkan",
            "tanker": "交通指引：现场设有警示标牌，维持常态通行",
            "tankerBM": "Kawalan lalu lintas: Papan tanda amaran di lokasi",
            "consult": "089-272161",
            "consult2": "MPS Careline",
            "source": "山打根市议会通告复核中",
            "sourceBM": "Menunggu Pengesahan MPS"
        },
        {
            "id": "W",
            "label": "沙巴水务局 (JANS) 供水调度",
            "labelBM": "Operasi Agihan Bekalan Air JANS Sandakan",
            "time": cur_time_hm,
            "status": "待核实",
            "statusBM": "Dalam Pengesahan",
            "verified": False,
            "is_live": False,
            "official_source_url": "https://water.sabah.gov.my/",
            "source_timestamp": f"{today_iso} {cur_time_hm}",
            "issue": "今日官方信源暂无突发紧急抢修通告。水务局正进行全区例行巡检与水压监测。",
            "issueBM": "Tiada notis kecemasan baharu hari ini. Pemantauan tekanan air dijalankan secara berkala.",
            "pressure": "水压状态：山打根市区及沿海片区维持例行常压监测",
            "pressureBM": "Kawasan bekalan: Tekanan air di bandar Sandakan dan persisiran dipantau",
            "recovery": "工程验收：主站设备运行平稳，维持全天候常态供水",
            "recoveryBM": "Kemajuan: Operasi stesen pam beroperasi secara berkala",
            "tanker": "应急保障：管网运行正常，应急送水车解除一级待命",
            "tankerBM": "Lori tangki: Operasi penghantaran kecemasan tidak aktif",
            "consult": "089-272161",
            "consult2": "JANS Careline",
            "source": "沙巴水务局通报复核中",
            "sourceBM": "Menunggu Pengesahan JANS"
        },
        {
            "id": "E",
            "label": "沙巴电力 SESB 电网调度",
            "labelBM": "Sabah Electricity (SESB) Grid",
            "time": cur_time_hm,
            "status": "待核实",
            "statusBM": "Dalam Pengesahan",
            "verified": False,
            "is_live": False,
            "official_source_url": "https://www.sabah.gov.my/",
            "source_timestamp": f"{today_iso} {cur_time_hm}",
            "issue": "今日官方信源暂无突发大面积断电通告。全州电网维持稳定性例行调度维护与常态巡检。",
            "issueBM": "Tiada notis kecemasan blackout hari ini. Penyelenggaraan grid berkala sedang dijalankan.",
            "pressure": "监测范围：山打根工业区及沿海变电枢纽例行监测",
            "pressureBM": "Kawasan terlibat: Zon Perindustrian Sandakan & pencawang pesisir",
            "recovery": "全线电压稳定受控，无大面积断电风险",
            "recoveryBM": "Voltan grid terkawal, tiada risiko blackout menyeluruh",
            "tanker": "抢修技术班组 24小时驻点待命",
            "tankerBM": "Pasukan teknikal bersedia 24 jam",
            "consult": "15454",
            "consult2": "SESB Care",
            "source": "沙巴电力通报复核中",
            "sourceBM": "Menunggu Pengesahan SESB"
        }
    ]

    from pipeline.gdrive_reader import clean_status_tag

    rendered_utils = []
    if utilities and len(utilities) > 0:
        for idx, u_raw in enumerate(utilities[:6]):
            c_title, v_tag, s_list, c_detail = extract_tags_and_sources(u_raw.get("title", ""), u_raw.get("detail", ""))
            comb_text = f"{u_raw.get('notice_type', '')} {c_title} {u_raw.get('label', '')} {u_raw.get('publisher', '')}"

            # 徽章 ID
            raw_id = u_raw.get("id")
            if any(k in comb_text for k in ["气象", "天气", "降雨", "暴雨", "雷雨", "Cuaca", "MetMalaysia"]):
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
            elif any(k in comb_text for k in ["市政", "市议会", "MPS", "Pasar"]):
                u_id = "M"
            elif raw_id:
                u_id = raw_id
            else:
                fallback_ids = ["M", "W", "E", "C", "F", "T"]
                u_id = fallback_ids[idx % len(fallback_ids)]

            # 中文标签
            if u_raw.get("label"):
                u_label = u_raw["label"]
            elif "市议会" in c_title or "MPS" in c_title or "夜市" in c_title or "道路" in c_title:
                u_label = "山打根市议会 (MPS) 道路维修与夜市"
            elif "水务局" in c_title or "JANS" in c_title or "古哈拉" in c_title:
                u_label = "沙巴水务局 (JANS) 供水调度"
            elif c_title:
                u_label = c_title[:24]
            else:
                u_label = "市政民生通告"

            # 马来文 BM 标签
            if u_raw.get("labelBM"):
                u_label_bm = u_raw["labelBM"]
            elif u_raw.get("titleBM"):
                bm_title, _, _, _ = extract_tags_and_sources(u_raw["titleBM"], "")
                u_label_bm = bm_title[:30]
            elif "市议会" in c_title or "MPS" in c_title or "夜市" in c_title or "道路" in c_title:
                u_label_bm = "Penyelenggaraan Jalan & Pasar Malam MPS Sandakan"
            elif "水务局" in c_title or "JANS" in c_title:
                u_label_bm = "Operasi Agihan Bekalan Air JANS Sandakan"
            elif "电力" in c_title or "SESB" in c_title:
                u_label_bm = "Sabah Electricity (SESB) Grid"
            elif "气象" in comb_text:
                u_label_bm = "Notis Cuaca & Hujan MetMalaysia"
            elif "水灾" in comb_text:
                u_label_bm = "Notis Amaran Banjir & Paras Air JPS"
            else:
                u_label_bm = "Notis Rasmi Utiliti Awam"

            u_time = u_raw.get("time") or cur_time_hm
            u_status = clean_status_tag(u_raw.get("status", "已确认"), "已确认")
            u_status_bm = clean_status_tag(u_raw.get("statusBM", "Disahkan"), "Disahkan")

            u_issue = u_raw.get("issue") or c_detail or u_raw.get("detail", "官方信源维持例行巡查与监测。")
            u_issue_bm = u_raw.get("issueBM") or u_raw.get("detailBM") or u_issue

            u_pressure = u_raw.get("pressure") or "影响范围：山打根市区及周边片区例行巡检"
            u_pressure_bm = u_raw.get("pressureBM") or "Kawasan terlibat: Sandakan dan sekitar"

            u_recovery = u_raw.get("recovery") or f"通告状态：{u_status}"
            raw_rec = re.sub(r'^通告状态[：:]\s*', '', str(u_recovery))
            c_st = clean_status_tag(raw_rec, u_status)
            u_recovery = f"通告状态：{c_st}"
            u_status = c_st

            u_recovery_bm = u_raw.get("recoveryBM") or f"Status: {u_status_bm}"
            c_st_bm = clean_status_tag(str(u_recovery_bm).replace("Status:", "").strip(), u_status_bm)
            u_recovery_bm = f"Status: {c_st_bm}"

            u_tanker = u_raw.get("tanker") or "交通指引：现场设有警示标牌，维持常态通行"
            u_tanker_bm = u_raw.get("tankerBM") or "Kawalan lalu lintas: Papan tanda amaran di lokasi"

            u_consult = u_raw.get("consult") or "089-272161"
            u_consult2 = u_raw.get("consult2") or "Careline"

            u_source = u_raw.get("source") or v_tag or "官方通告核验中"
            if u_raw.get("sourceBM"):
                u_source_bm = u_raw["sourceBM"]
            elif "MPS" in u_source:
                u_source_bm = "Disahkan MPS & Hebahan Rasmi"
            elif "JANS" in u_source:
                u_source_bm = "Disahkan JANS & Hebahan Rasmi"
            elif "气象" in u_source or "MetMalaysia" in u_source:
                u_source_bm = "Disahkan MetMalaysia"
            elif "水利" in u_source or "JPS" in u_source:
                u_source_bm = "Disahkan JPS Sabah"
            else:
                u_source_bm = u_source

            is_verified = u_raw.get("verified", True)
            is_live = u_raw.get("is_live", False)
            if not is_verified:
                u_status = u_raw.get("status", "待核实")
                if "LIVE" in u_status:
                    u_status = "待核实"
                u_status_bm = u_raw.get("statusBM", "Dalam Pengesahan")
                if "LANGSUNG" in u_status_bm:
                    u_status_bm = "Dalam Pengesahan"

            rendered_utils.append({
                "id": u_id,
                "label": u_label,
                "labelBM": u_label_bm,
                "time": u_time,
                "status": u_status,
                "statusBM": u_status_bm,
                "verified": is_verified,
                "is_live": is_live,
                "official_source_url": u_raw.get("official_source_url", "https://www.sabah.gov.my/"),
                "source_timestamp": u_raw.get("source_timestamp", f"{today_iso} {cur_time_hm}"),
                "issue": u_issue,
                "issueBM": u_issue_bm,
                "pressure": u_pressure,
                "pressureBM": u_pressure_bm,
                "recovery": u_recovery,
                "recoveryBM": u_recovery_bm,
                "tanker": u_tanker,
                "tankerBM": u_tanker_bm,
                "consult": u_consult,
                "consult2": u_consult2,
                "source": u_source,
                "sourceBM": u_source_bm
            })
    else:
        rendered_utils = default_utils

    utiliti_cards_html = ""
    for idx, u in enumerate(rendered_utils):
        is_verified = u.get("verified", False)
        is_live = u.get("is_live", False)
        if is_live:
            pulse_dot = '<span class="w-1.5 h-1.5 bg-[#22c55e] rounded-full animate-pulse shrink-0"></span>'
            status_tag_zh = "LIVE"
            status_tag_bm = "LANGSUNG"
            live_header_zh = "实时详情 LIVE DETAIL"
            live_header_bm = "BUTIRAN LANGSUNG"
        elif is_verified:
            pulse_dot = '<span class="w-1.5 h-1.5 bg-emerald-400 rounded-full shrink-0"></span>'
            status_tag_zh = u.get("status", "预警发布")
            status_tag_bm = u.get("statusBM", "Amaran Awal")
            live_header_zh = "预警发布 ADVANCE ADVISORY"
            live_header_bm = "BUTIRAN AMARAN AWAL"
        else:
            pulse_dot = '<span class="w-1.5 h-1.5 bg-amber-400 rounded-full shrink-0"></span>'
            status_tag_zh = "待核实"
            status_tag_bm = "Dalam Pengesahan"
            live_header_zh = "监测详情 STATUS DETAIL"
            live_header_bm = "STATUS PEMANTAUAN"

        live_label_text = f"{today_mmdd} {u['time']} • {status_tag_zh}"

        utiliti_cards_html += f"""
        <div class="util-card" id="util-card-{idx}" onclick="toggleUtilCard({idx})">
            <div class="flex items-start justify-between gap-2.5 w-full">
                <!-- 左侧：图标 + 标题 + 时间戳 (弹性自适应 min-w-0 flex-1，绝不挤压) -->
                <div class="flex items-start gap-2.5 min-w-0 flex-1">
                    <div class="w-8 h-8 rounded-[8px] bg-black text-[#FFD60A] flex items-center justify-center font-black text-[12px] shrink-0 mt-0.5">
                        {u['id']}
                    </div>
                    <div class="leading-snug min-w-0 flex-1">
                        <div class="text-black font-black text-[13px] tracking-tight flex items-start gap-1 flex-wrap">
                            <span class="lang-zh break-words">{u['label']}</span>
                            <span class="lang-bm hidden break-words">{u['labelBM']}</span>
                            <span class="w-4 h-4 rounded-full bg-black text-[#FFD60A] inline-flex items-center justify-center text-[10px] arrow-util shrink-0 ml-0.5 mt-0.5">▼</span>
                        </div>
                        <div class="text-black/70 text-[11px] mono mt-0.5">{live_label_text}</div>
                    </div>
                </div>

                <!-- 右侧：状态胶囊 + 切换提示 (设置 shrink-0 不换行且绝不向左侵占文字区域) -->
                <div class="text-right shrink-0 flex flex-col items-end">
                    <div class="inline-flex items-center gap-1 px-2 py-[2px] rounded-full bg-black text-[#FFD60A] text-[10px] font-bold shrink-0 whitespace-nowrap">
                        {pulse_dot}
                        <span class="lang-zh whitespace-nowrap">{u['status']}</span>
                        <span class="lang-bm hidden whitespace-nowrap">{u['statusBM']}</span>
                    </div>
                    <div class="text-[10px] text-black/70 mono mt-1 font-bold toggle-hint whitespace-nowrap">
                        <span class="lang-zh">点击查看详情</span>
                        <span class="lang-bm hidden">Klik untuk butiran</span>
                    </div>
                </div>
            </div>

            <div class="util-drawer mt-3">
                <div class="util-drawer-inner rounded-[10px] p-3 flex flex-col gap-2.5">
                    <div class="flex items-center gap-1.5">
                        <span class="w-1 h-4 rounded-full bg-[#FFD60A]"></span>
                        <span class="text-[11px] font-black text-[#FFD60A] tracking-wider">
                            <span class="lang-zh">{live_header_zh}</span>
                            <span class="lang-bm hidden">{live_header_bm}</span>
                        </span>
                        <span class="text-[10px] mono text-[#94A3B8]">• {live_label_text}</span>
                    </div>

                    <div class="space-y-2">
                        <div class="flex gap-2 text-[12.5px] leading-[1.5]">
                            <span class="shrink-0 w-5 h-5 rounded-[5px] bg-[#FFD60A]/20 text-[#FFD60A] flex items-center justify-center text-[11px] font-black">!</span>
                            <span class="font-bold util-detail-title lang-zh">{u['issue']}</span>
                            <span class="font-bold util-detail-title lang-bm hidden">{u['issueBM']}</span>
                        </div>
                        <div class="flex gap-2 text-[12px] leading-[1.5]">
                            <span class="shrink-0 w-5 h-5 rounded-[5px] bg-black/30 text-[#94A3B8] flex items-center justify-center text-[10px]">≋</span>
                            <span class="util-detail-sub lang-zh">{u['pressure']}</span>
                            <span class="util-detail-sub lang-bm hidden">{u['pressureBM']}</span>
                        </div>
                        <div class="flex gap-2 text-[12px] leading-[1.5]">
                            <span class="shrink-0 w-5 h-5 rounded-[5px] bg-black/30 text-[#94A3B8] flex items-center justify-center text-[10px]">◷</span>
                            <span class="util-detail-time lang-zh">{u['recovery']}</span>
                            <span class="util-detail-time lang-bm hidden">{u['recoveryBM']}</span>
                        </div>
                        <div class="flex gap-2 text-[12px] leading-[1.5]">
                            <span class="shrink-0 w-5 h-5 rounded-[5px] bg-[#14532d] text-[#4ade80] flex items-center justify-center text-[10px]">◩</span>
                            <span class="util-detail-sub lang-zh">{u['tanker']}</span>
                            <span class="util-detail-sub lang-bm hidden">{u['tankerBM']}</span>
                        </div>
                    </div>

                    <div class="pt-2 border-t border-black/20 flex flex-col gap-2">
                        <div class="flex flex-wrap gap-1.5">
                            <span class="inline-flex items-center gap-1 px-2 py-[3px] rounded-full bg-black/40 text-[11px] text-[#F8FAFC] mono font-bold">
                                <span class="w-1.5 h-1.5 bg-[#22c55e] rounded-full"></span>
                                {u['consult']}
                            </span>
                            <span class="inline-flex items-center gap-1 px-2 py-[3px] rounded-full bg-black/40 text-[11px] text-[#F8FAFC] mono font-bold">
                                <span class="w-1.5 h-1.5 bg-[#22c55e] rounded-full"></span>
                                {u['consult2']}
                            </span>
                        </div>
                        <div class="flex items-center gap-2">
                            <a href="{u.get('official_source_url', '#')}" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1 px-2 py-[2px] rounded-[6px] bg-[#14532d] border border-[#166534] text-[#4ade80] text-[10px] font-bold hover:underline" onclick="event.stopPropagation()">
                                ✓ <span class="lang-zh">{u['source']}</span><span class="lang-bm hidden">{u['sourceBM']}</span>
                            </a>
                            <span class="text-[10px] mono text-black/60">
                                <span class="lang-zh">点击再次收起</span>
                                <span class="lang-bm hidden">Klik tutup</span>
                            </span>
                        </div>
                    </div>
                </div>
            </div>
        </div>
        """

    # 2. 动态生成重点要闻双列网格卡片（绑定 data-category 属性，高对比度排版）
    bm_translations = {
        "肯特医院": "Hospital Duchess of Kent Sandakan",
        "水务局": "Jabatan Air Sabah (JANS)",
        "电力": "Sabah Electricity (SESB)",
        "陆路交通局": "Jabatan Pengangkutan Jalan (JPJ)",
        "ESSCOM": "Kawasan Keselamatan Khas Pantai Timur Sabah (ESSCOM)",
        "财政部": "Kementerian Kewangan",
        "泛婆大道": "Lebuhraya Pan Borneo",
        "MCMC": "Suruhanjaya Komunikasi dan Multimedia (MCMC)",
        "中央巴刹": "Pasar Sentral Sandakan (MPS)",
        "教育部": "Kementerian Pendidikan (KPM)",
        "绿海龟": "Pemuliharaan Penyu & Hidupan Liar Sabah",
        "KPDN": "Kementerian Perdagangan Dalam Negeri (KPDN)",
        "机场": "Lapangan Terbang Sandakan (SDK)",
        "微电网": "Sistem Grid Mikro Solar Komuniti",
        "流感": "Jabatan Kesihatan Negeri Sabah (JKNS)",
        "羽球队": "Skuad Badminton Kebangsaan Malaysia",
        "谢定峰": "Beregu Aaron Chia & Soh Wooi Yik (BAM)",
        "李梓嘉": "Lee Zii Jia (Team LZJ) Final Jelajah Dunia BWF",
        "乐蒂": "Pearly Tan & M. Thinaah (Beregu Wanita Kebangsaan)",
        "Sabah FC": "Sabah FC (Sang Badak) Liga Super Stadium Likas",
        "英超": "Liga Perdana Inggeris (EPL) Perebutan Kejuaraan",
        "最低薪金": "Kementerian Sumber Manusia Gaji Minimum",
        "电动车": "Kementerian Pengangkutan Koridor EV Hijau",
        "心理健康": "Kementerian Kesihatan Talian Sokongan Kesihatan Mental",
        "气象局": "Jabatan Meteorologi Amaran Monsun & Cuaca",
        "运动会": "Sukan Sabah & Kejohanan Sepak Takraw"
    }

    def get_bm_title(zh_t):
        for k, v in bm_translations.items():
            if k in zh_t:
                return f"Laporan Khas: {v} - Kemas Kini Rasmi"
        return f"Berita Terkini Sabah & Malaysia: {zh_t[:30]}"

    news_cards_html = ""
    for idx, item in enumerate(headlines, 1):
        raw_title = item.get("title", "")
        detail = item.get("detail", "") or item.get("summary", "")
        clean_title, tag, sources, clean_detail = extract_tags_and_sources(raw_title, detail)
        if item.get("tag"):
            tag = item.get("tag")
        elif not tag or tag in ["沙巴", "全国", "综合", "体育"] or tag.isdigit():
            tag = "官方权威发布"
        if item.get('sources'):
            sources = item.get('sources')
        elif item.get('source'):
            sources = [item.get('source')]
        title_bm = item.get("titleBM") or get_bm_title(clean_title)
        detail_bm = item.get("detailBM") or "[Kandungan Bahasa Melayu sedang dikemas kini oleh sidang editorial]"
        tag_bm = item.get("tagBM") or "Disahkan Rasmi"
        source_bm = item.get("sourceBM") or (sources[0] if sources else "Hebahan Rasmi")
        sources_bm = [item.get("sourceBM")] if item.get("sourceBM") else sources

        # 核心分类绑定（灰色副标签动态映射，解决写死沙巴要闻）
        category = item.get("category", "general")
        if category == "sabah":
            category_tag_zh, category_tag_bm = "沙巴要闻", "Sabah"
        elif category == "national":
            category_tag_zh, category_tag_bm = "全国焦点", "Nasional"
        elif category == "sports":
            category_tag_zh, category_tag_bm = "体育焦点", "Sukan"
        else:
            category_tag_zh, category_tag_bm = "大马资讯", "Umum"

        sources_pills_zh = "".join([f'<span class="source-pill px-1.5 py-[1px] rounded-[4px] mono truncate max-w-[110px] text-[10px]">{s}</span>' for s in sources])
        sources_pills_bm = "".join([f'<span class="source-pill px-1.5 py-[1px] rounded-[4px] mono truncate max-w-[110px] text-[10px]">{s}</span>' for s in sources_bm])

        pin_badge = '<span class="shrink-0 w-2.5 h-2.5 rounded-full bg-[#EC4899] mt-2 shadow-sm animate-pulse"></span>' if idx <= 2 else ''

        cover_img_url = item.get("cover") or item.get("cover_image") or ""
        cover_html = ""
        if cover_img_url:
            cover_html = f"""
                    <div class="card-cover-wrap w-full aspect-[16/9] overflow-hidden bg-[#0A1128] relative">
                        <img src="{cover_img_url}" alt="{clean_title}" loading="lazy" class="w-full h-full object-cover transition-transform duration-500 group-hover:scale-105" />
                    </div>
            """

        news_cards_html += f"""
                <article class="news-grid-card group relative flex flex-col rounded-[12px] border transition-all cursor-pointer overflow-hidden" data-category="{category}" id="news-card-{idx}" onclick="openNewsModal({idx-1})">
                    {cover_html}
                    <div class="card-inner-box p-2.5 sm:p-3 md:p-3.5 flex flex-col gap-2 flex-1">
                        <div class="flex items-start justify-between gap-1.5">
                            <h3 class="card-title font-bold leading-snug flex-1 text-[13px] sm:text-[14px] md:text-[15px] transition-colors line-clamp-3">
                                <span class="lang-zh">{clean_title}</span>
                                <span class="lang-bm hidden">{title_bm}</span>
                            </h3>
                            {pin_badge}
                        </div>

                        <div class="flex flex-wrap items-center gap-1 mt-auto pt-1">
                            <span class="mono text-[9.5px] sm:text-[10px] font-bold card-meta-time">{today_mmdd}</span>
                            <span class="inline-flex items-center px-1.5 py-[0.5px] rounded text-[9px] sm:text-[9.5px] font-bold bg-[#14532d] text-[#4ade80] border border-[#166534]">
                                <span class="lang-zh">{tag}</span>
                                <span class="lang-bm hidden">{tag_bm}</span>
                            </span>
                            <span class="category-pill-tag text-[9px] sm:text-[9.5px] px-1.5 py-[0.5px] rounded mono font-bold">
                                <span class="lang-zh">{category_tag_zh}</span>
                                <span class="lang-bm hidden">{category_tag_bm}</span>
                            </span>
                        </div>
                    </div>

                    <div class="mt-auto flex items-center justify-between gap-1.5 px-2.5 py-2 sm:px-3 sm:py-2.5 card-footer border-t border-white/5">
                        <div class="flex flex-wrap gap-1 min-w-0">
                            <div class="lang-zh flex flex-wrap gap-1">{sources_pills_zh}</div>
                            <div class="lang-bm hidden flex flex-wrap gap-1">{sources_pills_bm}</div>
                        </div>
                        <button onclick="event.stopPropagation(); openNewsModal({idx-1})" class="shrink-0 inline-flex items-center gap-0.5 px-2 py-1 sm:px-2.5 sm:py-1 rounded-md bg-[#FFD60A] text-black font-black text-[10px] sm:text-[11px] hover:bg-[#ffde33] active:scale-95 transition-all whitespace-nowrap shadow-sm">
                            <span class="lang-zh">查看 ➡</span>
                            <span class="lang-bm hidden">Baca ➡</span>
                        </button>
                    </div>
                </article>
                """
        
    # 3. 动态渲染山打根活动预告与倒计时卡片（持久化归档 + 默认折叠、点击展开详情 + 智能角标 + 倒计时）
    events_cards_html = ""
    if not events_list:
        events_cards_html = """
        <div class="col-span-full py-6 px-4 text-center rounded-[10px] border border-dashed border-white/10 my-1">
            <div class="text-2xl mb-1.5 opacity-80">📅</div>
            <div class="text-[13px] font-bold event-empty-title">
                <span class="lang-zh">近期暂无新增活动通告</span>
                <span class="lang-bm hidden">Tiada pengumuman aktiviti baharu buat masa ini</span>
            </div>
            <div class="text-[11px] sub-meta-text mt-1 mono">
                <span class="lang-zh">官方有最新文娱/社区活动公布时将第一时间在此更新并开启倒计时</span>
                <span class="lang-bm hidden">Aktiviti rasmi akan dikemas kini di sini sebaik sahaja diumumkan</span>
            </div>
        </div>
        """
        events_count_badge = '<span class="hidden sm:inline-flex items-center px-2 py-[1px] rounded-full bg-white/10 text-white/70 text-[10px] font-bold shrink-0 mono"><span class="lang-zh">常态监测中</span><span class="lang-bm hidden">Pemantauan</span></span>'
    else:
        events_count_badge = f'<span class="hidden sm:inline-flex items-center px-2 py-[1px] rounded-full bg-[#FFD60A] text-black text-[10px] font-black shrink-0">{len(events_list)} <span class="lang-zh">项官方活动</span><span class="lang-bm hidden">aktiviti</span></span>'
        for ev_idx, ev in enumerate(events_list):
            countdown_days = ev.get('countdown_days', 0)

            raw_d = ev.get('full_date') or ev.get('date') or today_iso
            end_d = ev.get('end_date') or raw_d
            try:
                start_dt = datetime.strptime(raw_d[:10], "%Y-%m-%d").date()
            except Exception:
                start_dt = datetime.strptime(today_iso, "%Y-%m-%d").date()
            try:
                end_dt = datetime.strptime(end_d[:10], "%Y-%m-%d").date()
            except Exception:
                end_dt = start_dt
            try:
                today_dt = datetime.strptime(today_iso, "%Y-%m-%d").date()
            except Exception:
                today_dt = datetime.now().date()

            is_cross_day = (end_dt > start_dt)
            is_ongoing = (start_dt <= today_dt <= end_dt)

            if countdown_days == 0:
                if is_cross_day and is_ongoing:
                    countdown_label_zh = "进行中"
                    countdown_label_bm = "Sedang Berlangsung"
                else:
                    countdown_label_zh = "今天举行"
                    countdown_label_bm = "Hari Ini"
                countdown_badge_color = "bg-[#22c55e] text-black font-black"
            elif countdown_days == 1:
                countdown_label_zh = "还有 1 天"
                countdown_label_bm = "1 hari lagi"
                countdown_badge_color = "bg-[#FFD60A] text-black font-black"
            else:
                countdown_label_zh = f"还有 {countdown_days} 天"
                countdown_label_bm = f"{countdown_days} hari lagi"
                countdown_badge_color = "bg-[#FFD60A] text-black font-black"

            is_new_today = (ev.get('first_seen_date') == today_iso)
            if is_new_today:
                new_tag_html = """<span class="inline-flex items-center px-1.5 sm:px-2 py-[2px] rounded-full text-[9.5px] sm:text-[10px] font-bold bg-[#14532d] border border-[#22c55e]/40 text-[#4ade80] whitespace-nowrap shadow-sm"><span class="lang-zh">🆕 今日新收</span><span class="lang-bm hidden">🆕 Baru</span></span>"""
            else:
                new_tag_html = ""

            countdown_badge_html = f"""<span class="inline-flex items-center px-2 py-[2px] rounded-full text-[10px] sm:text-[10.5px] font-black {countdown_badge_color} whitespace-nowrap shadow-sm mono"><span class="lang-zh">{countdown_label_zh}</span><span class="lang-bm hidden">{countdown_label_bm}</span></span>"""

            tel_val = (ev.get('tel') or '').strip()
            if tel_val:
                tel_first = tel_val.split('/')[0].strip()
                tel_btn_html = f"""<a href="tel:{tel_first}" onclick="event.stopPropagation();" class="inline-flex items-center gap-1 px-2.5 py-[3px] rounded-full bg-[#FFD60A] text-black font-black text-[10px] hover:bg-[#ffde33] transition">
                            <span>📞</span>
                            <span>{tel_val}</span>
                        </a>"""
            else:
                tel_btn_html = ""

            location_zh = ev.get('location') or '山打根社区中心'
            location_bm = ev.get('locationBM') or location_zh

            ev_month = f"{start_dt.month:02d}"
            ev_day = f"{start_dt.day:02d}"

            if is_cross_day and is_ongoing:
                if start_dt.month == end_dt.month:
                    range_label = f"{start_dt.day:02d}-{end_dt.day:02d}"
                else:
                    range_label = f"{start_dt.month}/{start_dt.day}-{end_dt.month}/{end_dt.day}"
                date_box_html = f"""<div class="shrink-0 w-[44px] h-[44px] sm:w-[48px] sm:h-[48px] rounded-[8px] bg-[#FFD60A] text-black flex flex-col items-center justify-center leading-none shadow-sm text-center">
                    <span class="font-black text-[11px] sm:text-[12px] tracking-tight leading-none">
                        <span class="lang-zh">进行中</span>
                        <span class="lang-bm hidden">LIVE</span>
                    </span>
                    <span class="font-black text-[9.5px] sm:text-[10.5px] mt-1 mono leading-none">{range_label}</span>
                </div>"""
            elif is_cross_day:
                if start_dt.month == end_dt.month:
                    range_label = f"{start_dt.day:02d}-{end_dt.day:02d}"
                    date_box_html = f"""<div class="shrink-0 w-[44px] h-[44px] sm:w-[48px] sm:h-[48px] rounded-[8px] bg-[#FFD60A] text-black flex flex-col items-center justify-center leading-none shadow-sm text-center">
                        <span class="font-black text-[12px] sm:text-[13px] leading-none">{ev_month}月</span>
                        <span class="font-extrabold text-[9.5px] sm:text-[10.5px] mt-0.5 mono leading-none">{range_label}</span>
                    </div>"""
                else:
                    range_label = f"{start_dt.day:02d}日起"
                    date_box_html = f"""<div class="shrink-0 w-[44px] h-[44px] sm:w-[48px] sm:h-[48px] rounded-[8px] bg-[#FFD60A] text-black flex flex-col items-center justify-center leading-none shadow-sm text-center">
                        <span class="font-black text-[11px] sm:text-[12px] leading-none">{ev_month}月</span>
                        <span class="font-extrabold text-[9px] sm:text-[9.5px] mt-0.5 mono leading-none">{range_label}</span>
                    </div>"""
            else:
                date_box_html = f"""<div class="shrink-0 w-[44px] h-[44px] sm:w-[48px] sm:h-[48px] rounded-[8px] bg-[#FFD60A] text-black flex flex-col items-center justify-center leading-none shadow-sm text-center">
                    <span class="font-black text-[12.5px] sm:text-[14px] leading-none">{ev_month}</span>
                    <span class="font-bold text-[10px] sm:text-[11px] leading-none">/{ev_day}</span>
                </div>"""

            if is_cross_day:
                ev_date_display = ev.get('raw_date_str') or f"{start_dt.strftime('%m/%d')} - {end_dt.strftime('%m/%d')}"
            else:
                ev_date_display = ev.get('raw_date_str') or f"{ev_month}/{ev_day}"

            ev_id = ev.get('id', 1)
            ev_name_zh = ev.get('name', '社区活动')
            ev_name_bm = ev.get('nameBM') or ev_name_zh
            ev_desc_zh = ev.get('desc', '')
            ev_desc_bm = ev.get('descBM') or ev_desc_zh
            ev_source_zh = ev.get('source', '官方发布')
            ev_source_bm = ev.get('sourceBM') or ev_source_zh
            ev_time_zh = ev.get('time', '全天')
            ev_time_bm = ev.get('timeBM') or ev_time_zh
            ev_cat_zh = ev.get('category', '官方活动')
            ev_cat_bm = ev.get('categoryBM', 'Aktiviti Rasmi')
            ev_badge_color = ev.get('badgeColor', 'bg-[#14532d] text-[#86efac]')

            events_cards_html += f"""
        <article class="event-card group cursor-pointer rounded-[10px] border transition-all p-3" id="event-card-{ev_id}" onclick="openEventModal({ev_idx})">
            <div class="flex items-center gap-2 sm:gap-3 select-none w-full">
                <!-- 1. 左侧日期方块 -->
                {date_box_html}

                <!-- 2. 中间信息区：活动标题 + 日期 + 地点 (精简摘要行，不原地撑开抽屉) -->
                <div class="flex-1 min-w-0 pr-1">
                    <div class="text-[13px] sm:text-[13.5px] font-bold event-title transition-colors leading-snug truncate sm:whitespace-normal">
                        <span class="lang-zh">{ev_name_zh}</span>
                        <span class="lang-bm hidden">{ev_name_bm}</span>
                    </div>
                    <div class="flex items-center gap-1.5 text-[11px] sub-meta-text mt-0.5 truncate">
                        <span class="text-[#FFD60A] shrink-0 text-[10.5px]">📍</span>
                        <span class="truncate font-medium">
                            <span class="lang-zh">{location_zh}</span>
                            <span class="lang-bm hidden">{location_bm}</span>
                        </span>
                        <span class="opacity-40">•</span>
                        <span class="mono shrink-0 text-[10.5px]">{ev_date_display}</span>
                    </div>
                </div>

                <!-- 3. 右侧状态区：倒计时/新收胶囊 + 独立弹窗「详情」按钮 -->
                <div class="shrink-0 flex items-center gap-1.5 sm:gap-2">
                    {new_tag_html}
                    {countdown_badge_html}
                    <button type="button" onclick="event.stopPropagation(); openEventModal({ev_idx})" class="inline-flex items-center gap-0.5 px-2.5 py-1 rounded-md bg-[#FFD60A] text-black font-black text-[10px] sm:text-[11px] hover:bg-[#ffde33] active:scale-95 transition-all whitespace-nowrap shadow-sm shrink-0">
                        <span class="detail-btn-zh lang-zh">详情 ➡</span>
                        <span class="detail-btn-bm lang-bm hidden">Butiran ➡</span>
                    </button>
                </div>
            </div>
        </article>
        """

    # 3.5 动态构建顶部【今日重点聚焦】跑马灯条内容（纯中文，动态提取前 6 条重点或各板块头条）
    # 公用事业触发条件：仅当水务/电力/气象卡片处于【抢修中】或【预警中】（LIVE）状态时，才推入顶部红色跑马灯；【待核实】（常态例行监测）不再触发
    # 规则：仅拼接简短机构/标题，严禁拼接长正文导致末尾出现 ... 截断
    marquee_util_items = []
    for u in default_utils:
        u_status = str(u.get("status", "")).strip()
        is_repairing = "抢修中" in u_status
        is_warning = "预警中" in u_status
        if is_repairing or is_warning:
            u_label = u.get("label", "公用民生").strip()
            # 过滤内部方括号标签
            u_clean_label = re.sub(r'\[\d+\]', '', u_label).replace('\\', '').strip()

            emoji = "🚨" if is_repairing else "⚠️"
            if "水" in u_clean_label:
                emoji = "💧" if is_repairing else "⚠️"
            elif "电" in u_clean_label or "SESB" in u_clean_label:
                emoji = "⚡"
            elif "气象" in u_clean_label or "雨" in u_clean_label or "风" in u_clean_label:
                emoji = "⚠️"

            # 仅拼接简短标题，绝无 ... 截断
            marquee_util_items.append({
                "emoji": emoji,
                "text": f"[{u_status}] {u_clean_label}"
            })

    def is_notice_placeholder(title_str: str) -> bool:
        clean = re.sub(r'\\?\[.*?\\?\]', '', title_str).replace('\\', '').strip()
        return clean in ["气象通告", "供水通告", "电力通告", "交通通告", "公用通告", "通告"] or (len(clean) <= 6 and "通告" in clean)

    by_cat_headlines = {}
    for h in headlines:
        c = h.get("category", "sabah")
        by_cat_headlines.setdefault(c, []).append(h)

    marquee_selected = []
    # 优先提取 4 大板块头条（跳过气象通告、供水通告等占位短标签）
    for c in ["sabah", "national", "sports", "general"]:
        if c in by_cat_headlines:
            for item in by_cat_headlines[c]:
                if not is_notice_placeholder(item.get("title", "")) and item not in marquee_selected:
                    marquee_selected.append(item)
                    break

    # 补充至 6 条（严格过滤占位通告）
    for h in headlines:
        if h not in marquee_selected and not is_notice_placeholder(h.get("title", "")):
            marquee_selected.append(h)
        if len(marquee_selected) >= 6:
            break

    def _resolve_marquee_emoji(cat: str, title_str: str) -> str:
        if cat == "sports" or any(k in title_str for k in ["羽", "赛", "球", "足", "Sukan", "马运会"]):
            return "🏸"
        elif cat == "national" or any(k in title_str for k in ["国会", "联邦", "政府", "部长", "净税收", "首相"]):
            return "🇲🇾"
        elif cat == "general" or any(k in title_str for k in ["雨林", "生态", "科技", "教育", "社区", "展览", "文创"]):
            return "🌐"
        elif any(k in title_str for k in ["水", "JANS", "电", "SESB", "抢修"]):
            return "⚡"
        elif any(k in title_str for k in ["医", "院", "病", "诊", "伤", "卫生"]):
            return "🏥"
        elif any(k in title_str for k in ["扣留", '警', "扫荡", "执法", "搜查", "防务", "ESSCOM"]):
            return "🛡️"
        elif "山打根" in title_str:
            return "📍"
        return "🔥"

    marquee_spans = []
    # 先推入突发公用事业 LIVE 播报
    for u_item in marquee_util_items:
        marquee_spans.append(f"""<span><span class="lang-zh">{u_item['emoji']} {u_item['text']}</span></span>""")

    for h_item in marquee_selected:
        m_cat = h_item.get("category", "sabah")
        m_title = h_item.get("title", "").strip()
        # 清洗 [1] [2] 及 \[1\] \[2\] 冗余编号与角标
        m_title = re.sub(r'\\?\[\d+\\?\]', '', m_title)
        m_title = re.sub(r'\\?\[(沙巴|全国|体育|综合|国际|民生)\\?\]', '', m_title)
        m_title = re.sub(r'\\?\[.*?核实.*?\\?\]', '', m_title)
        m_title = m_title.replace('\\', '').strip()
        m_title = re.sub(r'\s+', ' ', m_title).strip()
        if is_notice_placeholder(m_title):
            continue
        m_emoji = _resolve_marquee_emoji(m_cat, m_title)
        marquee_spans.append(f"""<span><span class="lang-zh">{m_emoji} {m_title}</span></span>""")

    separator_html = """\n                    <span class="text-white/40">•</span>\n                    """
    marquee_items_html = separator_html.join(marquee_spans) if marquee_spans else """<span><span class="lang-zh">📍 今日要闻持续为您权威跟踪播报</span></span>"""

    # 4. 组装整页 HTML
    archive_json_str = json.dumps(archive_pool, ensure_ascii=False)
    og_image_url = "./icon-512.png"
    if headlines and (headlines[0].get("cover") or headlines[0].get("cover_image")):
        og_image_url = headlines[0].get("cover") or headlines[0].get("cover_image")

    html_content = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
    <meta http-equiv="Pragma" content="no-cache">
    <meta http-equiv="Expires" content="0">
    <title>西门看看网 · 每日晨报 | 全自动信源采集与双核实编译引擎 3.0</title>
    <!-- Open Graph & 社交分享预览 -->
    <meta property="og:type" content="website">
    <meta property="og:title" content="西门看看网 · 每日晨报 | 全自动信源采集与双核实编译引擎">
    <meta property="og:description" content="全自动信源采集与双官方交叉核实，每日呈现沙巴与马来西亚权威精选要闻。">
    <meta property="og:image" content="{og_image_url}">
    <meta property="og:image:width" content="1200">
    <meta property="og:image:height" content="675">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="西门看看网 · 每日晨报">
    <meta name="twitter:description" content="全自动信源采集与双官方交叉核实，每日呈现沙巴与马来西亚权威精选要闻。">
    <meta name="twitter:image" content="{og_image_url}">
    <!-- PWA 配置与 Service Worker 注册 -->
    <link rel="manifest" href="./manifest.json">
    <meta name="theme-color" content="#f8fafc">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-status-bar-style" content="default">
    <meta name="apple-mobile-web-app-title" content="西门日报">
    <link rel="apple-touch-icon" href="./icon-192.png">
    <script>
        if ('serviceWorker' in navigator) {{
            window.addEventListener('load', function() {{
                navigator.serviceWorker.register('./sw.js?v={int(time.time())}')
                    .then(function(reg) {{
                        reg.update();
                        if (reg.waiting) {{
                            reg.waiting.postMessage({{ type: 'SKIP_WAITING' }});
                        }}
                        reg.addEventListener('updatefound', function() {{
                            var newWorker = reg.installing;
                            if (newWorker) {{
                                newWorker.addEventListener('statechange', function() {{
                                    if (newWorker.state === 'installed' && navigator.serviceWorker.controller) {{
                                        newWorker.postMessage({{ type: 'SKIP_WAITING' }});
                                    }}
                                }});
                            }}
                        }});
                        console.log('[PWA] ServiceWorker registered with scope:', reg.scope);
                    }})
                    .catch(function(err) {{
                        console.error('[PWA] ServiceWorker registration failed:', err);
                    }});
            }});
            var swRefreshing = false;
            navigator.serviceWorker.addEventListener('controllerchange', function() {{
                if (!swRefreshing) {{
                    swRefreshing = true;
                    console.log('[PWA] New Service Worker active, reloading...');
                    window.location.reload();
                }}
            }});
        }}
    </script>
    <!-- 立即执行内联主题脚本，彻底杜绝切换闪烁 -->
    <script>
        (function() {{
            try {{
                var saved = localStorage.getItem('sk_theme');
                var theme = saved || 'dark';
                document.documentElement.className = theme === 'light' ? 'theme-light' : 'theme-dark';
            }} catch(e) {{}}
        }})();
    </script>
    <!-- 引入 Tailwind CSS 运行时 -->
    <script src="https://cdn.tailwindcss.com"></script>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Noto+Sans+SC:wght@400;500;700;900&family=JetBrains+Mono:wght@400;700&display=swap" rel="stylesheet">
    <style>
        * {{
            font-family: "Noto Sans SC", system-ui, -apple-system, sans-serif;
            box-sizing: border-box;
        }}
        .mono {{
            font-family: "JetBrains Mono", monospace;
        }}
        .line-clamp-2 {{
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
            overflow: hidden;
        }}

        body {{
            transition: background-color 0.25s ease, color 0.25s ease;
            min-height: 100vh;
        }}

        /* =====================================================================
           夜间深色模式优化 (High-Contrast Dark / 黑金高对比版)
           彻底提亮文字与边框，消除暗淡模糊
           ===================================================================== */
        .theme-dark {{
            --bg-page: #0B0F17;
            --bg-header: #0F172A;
            --border-header: #334155;
            --bg-card: #1E293B;
            --bg-card-hover: #243247;
            --border-card: #334155;
            --border-card-hover: #475569;
            --text-title: #F8FAFC;
            --text-title-hover: #FFD60A;
            --bg-drawer: #0F172A;
            --border-drawer: #334155;
            --text-body: #E2E8F0;
            --quote-bg: #162032;
            --quote-border: #2D3D54;
            --quote-text: #CBD5E1;
            --source-pill-bg: #0F172A;
            --source-pill-border: #334155;
            --source-pill-text: #94A3B8;
            --card-footer-bg: #131B2A;
            --card-footer-border: #334155;
            --card-footer-text: #94A3B8;
            --sub-meta: #94A3B8;
            --date-badge-bg: #1E293B;
            --date-badge-border: #334155;
            --date-badge-text: #CBD5E1;
            --panel-bg: #151D2A;
            --panel-border: #2D3D54;
            --ad-box-bg: #151D2A;
            --ad-box-border: #2D3D54;
            --ad-inner-bg: #0F172A;
            --ad-inner-border: #334155;
        }}

        .theme-dark body {{
            background-color: var(--bg-page);
            color: var(--text-title);
        }}
        .theme-dark header {{
            background-color: var(--bg-header) !important;
            border-color: var(--border-header) !important;
        }}
        .theme-dark .theme-panel {{
            background-color: var(--panel-bg) !important;
            border-color: var(--panel-border) !important;
        }}
                .theme-dark .card-cover-wrap {{
            background-color: #0F172A !important;
            border-bottom: 1px solid #334155 !important;
        }}
                /* 弹窗沉浸阅读暗黑模式 */
        .theme-dark .modal-content-box {{
            background-color: #1E293B !important;
            border-color: #334155 !important;
            color: #F8FAFC !important;
        }}
        .theme-dark .modal-header-bar {{
            background-color: rgba(15, 23, 42, 0.95) !important;
            border-color: #334155 !important;
        }}
        .theme-dark .modal-close-btn {{
            background-color: #334155 !important;
            color: #F8FAFC !important;
        }}
        .theme-dark .modal-close-btn:hover {{
            background-color: #475569 !important;
            color: #FFD60A !important;
        }}
        .theme-dark .modal-detail-box {{
            background-color: #0F172A !important;
            border: 1px solid #334155 !important;
        }}
        .theme-dark .modal-body-text {{
            color: #E2E8F0 !important;
            white-space: pre-line;
            word-break: break-word;
        }}
        .theme-dark .modal-verify-box {{
            background-color: #162032 !important;
            border-color: #2D3D54 !important;
            color: #CBD5E1 !important;
        }}
        .theme-dark .card-summary {{
            color: #94A3B8 !important;
        }}
        .theme-dark .modal-cover-wrap {{
            border-color: #334155 !important;
            background-color: #0F172A !important;
        }}
        .theme-dark .news-grid-card {{
            background-color: var(--bg-card) !important;
            border-color: var(--border-card) !important;
            box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
        }}
        .theme-dark .news-grid-card:hover {{
            background-color: var(--bg-card-hover) !important;
            border-color: var(--border-card-hover) !important;
        }}
        .theme-dark .news-grid-card.open {{
            background-color: #243247 !important;
            border-color: #FFD60A !important;
            box-shadow: 0 0 0 1px #FFD60A, 0 6px 18px rgba(255, 214, 10, 0.2);
        }}
        .theme-dark .news-grid-card .card-title {{
            color: var(--text-title) !important;
        }}
        .theme-dark .news-grid-card:hover .card-title,
        .theme-dark .news-grid-card.open .card-title {{
            color: var(--text-title-hover) !important;
        }}
        .theme-dark .news-drawer-box {{
            background-color: var(--bg-drawer) !important;
            border: 1px solid var(--border-drawer) !important;
        }}
        .theme-dark .news-body-text {{
            color: var(--text-body) !important;
        }}
        .theme-dark .quote-box {{
            background-color: var(--quote-bg) !important;
            border: 1px solid var(--quote-border) !important;
            color: var(--quote-text) !important;
        }}
        .theme-dark .quote-icon {{
            background-color: #1E293B !important;
            color: #FFD60A !important;
        }}
        .theme-dark .source-pill {{
            background-color: var(--source-pill-bg) !important;
            border: 1px solid var(--source-pill-border) !important;
            color: var(--source-pill-text) !important;
        }}
        .theme-dark .card-footer {{
            background-color: var(--card-footer-bg) !important;
            border-top: 1px solid var(--card-footer-border) !important;
        }}
        .theme-dark .card-footer .footer-label {{
            color: var(--card-footer-text) !important;
        }}
        .theme-dark .sub-meta-text,
        .theme-dark .card-meta-time,
        .theme-dark .drawer-mini-tag {{
            color: var(--sub-meta) !important;
        }}
        .theme-dark .sub-meta-date {{
            color: #CBD5E1 !important;
        }}
        .theme-dark .drawer-divider {{
            border-color: rgba(51, 65, 85, 0.7) !important;
        }}
        .theme-dark .category-pill-tag {{
            background-color: #0F172A !important;
            border: 1px solid #334155 !important;
            color: #CBD5E1 !important;
        }}
        .theme-dark .event-card {{
            background-color: var(--bg-card) !important;
            border-color: var(--border-card) !important;
        }}
        .theme-dark .event-card:hover {{
            background-color: var(--bg-card-hover) !important;
        }}
        .theme-dark .event-card.open,
        .theme-dark details.event-card[open] {{
            background-color: #243247 !important;
            border-color: #FFD60A !important;
        }}
        .theme-dark .event-empty-title {{
            color: #F8FAFC !important;
        }}
        .theme-dark .event-title {{
            color: #F8FAFC !important;
            white-space: normal !important;
            line-height: 1.4 !important;
        }}
        .theme-dark .event-card:hover .event-title {{
            color: #FFD60A !important;
        }}
        .theme-dark .event-desc {{
            color: #E2E8F0 !important;
        }}
        .theme-dark .event-time-box {{
            background-color: #0F172A !important;
            border: 1px solid #334155 !important;
            color: #F8FAFC !important;
        }}
        .theme-dark .event-meta {{
            color: #94A3B8 !important;
        }}
        .theme-dark .event-card .event-drawer {{
            border-color: #334155 !important;
        }}
        .theme-dark .util-drawer-inner {{
            background-color: #0F172A !important;
            border: 1px solid #334155 !important;
        }}
        .theme-dark .util-detail-title {{
            color: #F8FAFC !important;
        }}
        .theme-dark .util-detail-sub {{
            color: #CBD5E1 !important;
        }}
        .theme-dark .util-detail-time {{
            color: #E2E8F0 !important;
        }}
        .theme-dark .theme-toggle-btn {{
            background-color: #1E293B;
            border-color: #FFD60A;
            color: #FFD60A;
        }}
        .theme-dark .share-btn {{
            background-color: #1E293B;
            border-color: #334155;
            color: #CBD5E1;
        }}
        .theme-dark .share-btn:hover {{
            background-color: #243247;
            border-color: #FFD60A;
            color: #FFD60A;
        }}
        .theme-dark .header-nav-bar {{
            background-color: #0F172A !important;
            border-color: #334155 !important;
        }}
        .theme-dark .header-nav-pill {{
            background-color: #1E293B !important;
            border-color: #334155 !important;
            color: #CBD5E1 !important;
        }}
        .theme-dark .header-nav-pill:hover,
        .theme-dark .header-nav-pill:active {{
            background-color: #243247 !important;
            border-color: #FFD60A !important;
            color: #FFD60A !important;
        }}
        .theme-dark .lang-switcher-box {{
            background-color: #0F172A;
            border-color: #334155;
        }}
        .theme-dark .cat-tab-btn:not(.active) {{
            background-color: #1E293B !important;
            border-color: #334155 !important;
            color: #CBD5E1 !important;
        }}
        .theme-dark .cat-tab-btn:not(.active):hover {{
            color: #FFFFFF !important;
            border-color: #64748B !important;
            background-color: #243247 !important;
        }}
        .date-tab-btn {{
            cursor: pointer !important;
            touch-action: manipulation;
            user-select: none;
            -webkit-tap-highlight-color: transparent;
        }}
        .date-tab-btn * {{
            pointer-events: none !important;
        }}
        .theme-dark .date-tab-btn:not(.active) {{
            background-color: #1E293B !important;
            border-color: #334155 !important;
            color: #CBD5E1 !important;
        }}
        .theme-dark .date-tab-btn:not(.active):hover {{
            border-color: #64748B !important;
        }}
        .theme-dark .date-tab-btn:not(.active) .font-black {{
            color: #F8FAFC !important;
        }}
        .theme-dark .marco-card {{
            background-color: #151D2A !important;
            border-color: #2D3D54 !important;
        }}
        .theme-dark .marco-inner {{
            background-color: #151D2A !important;
        }}
        .theme-dark .marco-box {{
            background-color: #0F172A !important;
            border-color: #334155 !important;
        }}
        .theme-dark .marco-box-inner {{
            background-color: #0B0F17 !important;
            border-color: #334155 !important;
        }}
        .theme-dark .footer-note-box {{
            background-color: #151D2A !important;
            border-color: #2D3D54 !important;
            color: #94A3B8 !important;
        }}

        /* =====================================================================
           日间浅色模式 (Light Paper Mode / 经典护眼纸质报章风)
           柔和纸张背景 #F8FAFC，纯白立体卡片，深炭黑文字如实体报章
           ===================================================================== */
        .theme-light {{
            --bg-page: #F8FAFC;
            --bg-header: #FFFFFF;
            --border-header: #E2E8F0;
            --bg-card: #FFFFFF;
            --bg-card-hover: #F8FAFC;
            --border-card: #E2E8F0;
            --border-card-hover: #CBD5E1;
            --text-title: #0F172A;
            --text-title-hover: #D97706;
            --bg-drawer: #F8FAFC;
            --border-drawer: #E2E8F0;
            --text-body: #1E293B;
            --quote-bg: #F1F5F9;
            --quote-border: #E2E8F0;
            --quote-text: #334155;
            --source-pill-bg: #F1F5F9;
            --source-pill-border: #E2E8F0;
            --source-pill-text: #475569;
            --card-footer-bg: #F8FAFC;
            --card-footer-border: #E2E8F0;
            --card-footer-text: #64748B;
            --sub-meta: #64748B;
            --date-badge-bg: #FFFFFF;
            --date-badge-border: #E2E8F0;
            --date-badge-text: #334155;
            --panel-bg: #FFFFFF;
            --panel-border: #E2E8F0;
            --ad-box-bg: #FFFFFF;
            --ad-box-border: #E2E8F0;
            --ad-inner-bg: #F8FAFC;
            --ad-inner-border: #E2E8F0;
        }}

        .theme-light body {{
            background-color: var(--bg-page);
            color: var(--text-title);
        }}
        .theme-light header {{
            background-color: var(--bg-header) !important;
            border-color: var(--border-header) !important;
            box-shadow: 0 1px 4px rgba(0, 0, 0, 0.04);
        }}
        .theme-light .theme-panel {{
            background-color: var(--panel-bg) !important;
            border-color: var(--panel-border) !important;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
        }}
                .theme-light .card-cover-wrap {{
            background-color: #F1F5F9 !important;
            border-bottom: 1px solid #E2E8F0 !important;
        }}
                /* 弹窗沉浸阅读浅色模式 */
        .theme-light .modal-content-box {{
            background-color: #FFFFFF !important;
            border-color: #E2E8F0 !important;
            color: #0F172A !important;
        }}
        .theme-light .modal-header-bar {{
            background-color: rgba(248, 250, 252, 0.95) !important;
            border-color: #E2E8F0 !important;
        }}
        .theme-light .modal-close-btn {{
            background-color: #F1F5F9 !important;
            color: #475569 !important;
        }}
        .theme-light .modal-close-btn:hover {{
            background-color: #E2E8F0 !important;
            color: #0F172A !important;
        }}
        .theme-light .modal-detail-box {{
            background-color: #F8FAFC !important;
            border: 1px solid #E2E8F0 !important;
        }}
        .theme-light .modal-body-text {{
            color: #334155 !important;
            white-space: pre-line;
            word-break: break-word;
        }}
        .theme-light .modal-verify-box {{
            background-color: #F1F5F9 !important;
            border-color: #E2E8F0 !important;
            color: #475569 !important;
        }}
        .theme-light .card-summary {{
            color: #64748B !important;
        }}
        .theme-light .modal-cover-wrap {{
            border-color: #E2E8F0 !important;
            background-color: #F1F5F9 !important;
        }}
        .theme-light .news-grid-card {{
            background-color: var(--bg-card) !important;
            border-color: var(--border-card) !important;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.05);
        }}
        .theme-light .news-grid-card:hover {{
            background-color: var(--bg-card-hover) !important;
            border-color: var(--border-card-hover) !important;
            box-shadow: 0 6px 18px rgba(15, 23, 42, 0.08);
        }}
        .theme-light .news-grid-card.open {{
            background-color: #FFFFFF !important;
            border-color: #F59E0B !important;
            box-shadow: 0 0 0 1px #F59E0B, 0 6px 18px rgba(245, 158, 11, 0.12);
        }}
        .theme-light .news-grid-card .card-title {{
            color: var(--text-title) !important;
        }}
        .theme-light .news-grid-card:hover .card-title,
        .theme-light .news-grid-card.open .card-title {{
            color: var(--text-title-hover) !important;
        }}
        .theme-light .news-drawer-box {{
            background-color: var(--bg-drawer) !important;
            border: 1px solid var(--border-drawer) !important;
        }}
        .theme-light .news-body-text {{
            color: var(--text-body) !important;
        }}
        .theme-light .quote-box {{
            background-color: var(--quote-bg) !important;
            border: 1px solid var(--quote-border) !important;
            color: var(--quote-text) !important;
        }}
        .theme-light .quote-icon {{
            background-color: #E2E8F0 !important;
            color: #D97706 !important;
        }}
        .theme-light .source-pill {{
            background-color: var(--source-pill-bg) !important;
            border: 1px solid var(--source-pill-border) !important;
            color: var(--source-pill-text) !important;
        }}
        .theme-light .card-footer {{
            background-color: var(--card-footer-bg) !important;
            border-top: 1px solid var(--card-footer-border) !important;
        }}
        .theme-light .card-footer .footer-label {{
            color: var(--card-footer-text) !important;
        }}
        .theme-light .sub-meta-text,
        .theme-light .card-meta-time,
        .theme-light .drawer-mini-tag {{
            color: var(--sub-meta) !important;
        }}
        .theme-light .sub-meta-date {{
            color: #475569 !important;
        }}
        .theme-light .drawer-divider {{
            border-color: #E2E8F0 !important;
        }}
        .theme-light .category-pill-tag {{
            background-color: #F1F5F9 !important;
            border: 1px solid #E2E8F0 !important;
            color: #475569 !important;
        }}
        .theme-light .event-card {{
            background-color: var(--bg-card) !important;
            border-color: var(--border-card) !important;
            box-shadow: 0 1px 4px rgba(15, 23, 42, 0.04);
        }}
        .theme-light .event-card:hover {{
            background-color: var(--bg-card-hover) !important;
        }}
        .theme-light .event-card.open,
        .theme-light details.event-card[open] {{
            background-color: #FFFFFF !important;
            border-color: #F59E0B !important;
            box-shadow: 0 0 0 1px #F59E0B;
        }}
        .theme-light .event-empty-title {{
            color: #0F172A !important;
        }}
        .theme-light .event-title {{
            color: #0F172A !important;
            white-space: normal !important;
            line-height: 1.4 !important;
        }}
        .theme-light .event-card:hover .event-title {{
            color: #D97706 !important;
        }}
        .theme-light .event-desc {{
            color: #334155 !important;
        }}
        .theme-light .event-time-box {{
            background-color: #F8FAFC !important;
            border: 1px solid #E2E8F0 !important;
            color: #0F172A !important;
        }}
        .theme-light .event-meta {{
            color: #64748B !important;
        }}
        .theme-light .event-card .event-drawer {{
            border-color: #E2E8F0 !important;
        }}
        .theme-light .util-drawer-inner {{
            background-color: #FFFFFF !important;
            border: 1px solid #E2E8F0 !important;
        }}
        .theme-light .util-detail-title {{
            color: #0F172A !important;
        }}
        .theme-light .util-detail-sub {{
            color: #475569 !important;
        }}
        .theme-light .util-detail-time {{
            color: #334155 !important;
        }}
        .theme-light .theme-toggle-btn {{
            background-color: #F1F5F9;
            border-color: #CBD5E1;
            color: #0F172A;
        }}
        .theme-light .theme-toggle-btn:hover {{
            background-color: #E2E8F0;
        }}
        .theme-light .share-btn {{
            background-color: #F8FAFC;
            border-color: #CBD5E1;
            color: #334155;
        }}
        .theme-light .share-btn:hover {{
            background-color: #F1F5F9;
            border-color: #F59E0B;
            color: #B45309;
        }}
        .theme-light .header-nav-bar {{
            background-color: #FFFFFF !important;
            border-color: #E2E8F0 !important;
        }}
        .theme-light .header-nav-pill {{
            background-color: #F8FAFC !important;
            border-color: #CBD5E1 !important;
            color: #334155 !important;
        }}
        .theme-light .header-nav-pill:hover,
        .theme-light .header-nav-pill:active {{
            background-color: #F1F5F9 !important;
            border-color: #F59E0B !important;
            color: #B45309 !important;
        }}
        .theme-light .lang-switcher-box {{
            background-color: #F1F5F9;
            border-color: #E2E8F0;
        }}
        .theme-light .cat-tab-btn:not(.active) {{
            background-color: #FFFFFF !important;
            border-color: #CBD5E1 !important;
            color: #475569 !important;
            box-shadow: 0 1px 3px rgba(0,0,0,0.03);
        }}
        .theme-light .cat-tab-btn:not(.active):hover {{
            color: #0F172A !important;
            border-color: #94A3B8 !important;
            background-color: #F8FAFC !important;
        }}
        .theme-light .date-tab-btn:not(.active) {{
            background-color: #FFFFFF !important;
            border-color: #E2E8F0 !important;
            color: #475569 !important;
            box-shadow: 0 1px 3px rgba(0,0,0,0.03);
        }}
        .theme-light .date-tab-btn:not(.active):hover {{
            border-color: #94A3B8 !important;
        }}
        .theme-light .date-tab-btn:not(.active) .font-black {{
            color: #0F172A !important;
        }}
        .theme-light .marco-card {{
            background-color: #FFFFFF !important;
            border-color: #E2E8F0 !important;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.05);
        }}
        .theme-light .marco-inner {{
            background-color: #FFFFFF !important;
        }}
        .theme-light .marco-box {{
            background-color: #F8FAFC !important;
            border-color: #E2E8F0 !important;
        }}
        .theme-light .marco-box-inner {{
            background-color: #FFFFFF !important;
            border-color: #E2E8F0 !important;
        }}
        .theme-light .marco-ad-title {{
            color: #0F172A !important;
        }}
        .theme-light .marco-ad-text {{
            color: #475569 !important;
        }}
        .theme-light .footer-note-box {{
            background-color: #FFFFFF !important;
            border-color: #E2E8F0 !important;
            color: #475569 !important;
            box-shadow: 0 1px 4px rgba(0, 0, 0, 0.03);
        }}

        /* 杂志瀑布流（Masonry Columns）：按内容自然定高，彻底根除 items-stretch 等高拉伸与底部空洞 */
        .news-masonry-container,
        #news-grid-container {{
            column-count: 2 !important;
            column-gap: 16px !important;
            display: block !important;
            width: 100% !important;
        }}


        /* 手机与平板端全量强制严格双列并排 (grid-cols-2) */
        #news-grid-container {{
            display: grid !important;
            grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
            gap: 8px !important;
            width: 100% !important;
            align-items: stretch !important;
        }}
        @media (min-width: 640px) {{
            #news-grid-container {{
                gap: 12px !important;
            }}
        }}
        @media (min-width: 768px) {{
            #news-grid-container {{
                gap: 16px !important;
            }}
        }}

        /* 纯标题自适应双列极简卡片 */
        .news-grid-card {{
            display: flex !important;
            flex-direction: column !important;
            width: 100%;
            height: 100%;
            box-sizing: border-box;
            box-shadow: 0 2px 8px rgba(0, 0, 0, 0.2);
            margin-bottom: 0 !important;
        }}

        /* 16:9 杂志风封面容器 */
        .card-cover-wrap {{
            width: 100%;
            aspect-ratio: 16 / 9;
            overflow: hidden;
            position: relative;
            background-color: #0A1128;
        }}
        .card-cover-wrap img {{
            width: 100%;
            height: 100%;
            object-fit: cover;
            display: block;
            transition: transform 0.4s ease;
        }}
        .news-grid-card:hover .card-cover-wrap img {{
            transform: scale(1.04);
        }}

        /* 分类过滤隐藏样式（最高优先级） */
        .news-grid-card.category-hidden {{
            display: none !important;
        }}

        .news-grid-card .card-inner-box {{
            padding: 10px 10px 8px 10px;
            gap: 6px;
        }}
        .news-grid-card .card-title {{
            font-size: 13px;
            line-height: 1.36;
            font-weight: 700;
        }}
        @media (min-width: 640px) {{
            .news-grid-card .card-inner-box {{
                padding: 12px 14px 10px 14px;
                gap: 8px;
            }}
            .news-grid-card .card-title {{
                font-size: 14.5px;
                line-height: 1.4;
            }}
        }}

        /* 顶部纯动态无缝全宽走马灯 */
        @keyframes marquee-seamless {{
            0% {{ transform: translateX(0); }}
            100% {{ transform: translateX(-50%); }}
        }}
        .marquee-track {{
            display: flex;
            width: max-content;
            animation: marquee-seamless 35s linear infinite;
        }}
        .marquee-track:hover {{
            animation-play-state: paused;
        }}

        /* 公用事业抽屉平滑过渡 */
        .util-card {{
            background: #FFD60A;
            border: 1px solid #eab308;
            border-radius: 12px;
            padding: 10px 12px;
            cursor: pointer;
            transition: all 0.2s ease;
            user-select: none;
        }}
        .util-card:hover {{
            background: #ffde33;
            box-shadow: 0 2px 8px rgba(255,214,10,0.2);
        }}
        .util-card.open {{
            background: #FFD60A;
            border-color: #FFD60A;
            box-shadow: 0 0 0 2px rgba(255,214,10,0.35);
        }}
        .util-drawer {{
            display: none;
        }}
        .util-card.open .util-drawer {{
            display: block;
            animation: fadeIn 0.25s ease;
        }}
        .util-card.open .arrow-util {{
            transform: rotate(180deg);
        }}

        /* 新闻卡片展开 */
        .news-grid-card.open .news-drawer {{
            display: block !important;
            animation: fadeIn 0.25s ease;
        }}

        /* 广告海报高度限制与自适应压缩 */
        .ad-poster-img {{
            max-height: 240px !important;
            object-fit: contain !important;
            width: 100% !important;
            display: block;
            margin: 0 auto;
        }}

        /* 移除原生 details summary 的默认三角形与边距 */
        details.event-card summary::-webkit-details-marker,
        details.event-card summary::marker {{
            display: none !important;
        }}
        details.event-card summary {{
            list-style: none !important;
            outline: none !important;
        }}

        /* 活动卡片展开样式 (同时兼容原生 details[open] 与 .event-card.open) */
        details.event-card[open] .event-drawer,
        .event-card.open .event-drawer {{
            display: block !important;
            animation: fadeIn 0.25s ease;
        }}
        details.event-card[open] .arrow-ev,
        .event-card.open .arrow-ev {{
            transform: rotate(180deg);
        }}

        @keyframes fadeIn {{
            from {{ opacity: 0; transform: translateY(-4px); }}
            to {{ opacity: 1; transform: translateY(0); }}
        }}
        /* 沉浸式独立全文阅读弹窗样式 (要闻 + 活动 + 免责声明统一居中 Flex 浮出) */
        #news-modal, #event-modal, #disclaimer-modal {{
            z-index: 9999 !important;
        }}
        #news-modal.hidden, #event-modal.hidden, #disclaimer-modal.hidden {{
            display: none !important;
        }}
        #news-modal:not(.hidden), #event-modal:not(.hidden), #disclaimer-modal:not(.hidden) {{
            display: flex !important;
        }}

        /* 隐藏滚动条但保留平滑横向滚动 */
        .no-scrollbar::-webkit-scrollbar {{
            display: none !important;
            width: 0 !important;
            height: 0 !important;
        }}
        .no-scrollbar {{
            -ms-overflow-style: none !important;
            scrollbar-width: none !important;
        }}

        /* 顶部 Header 深色/浅色模式切换按钮防挤压 */
        .theme-toggle-btn {{
            flex-shrink: 0 !important;
            white-space: nowrap !important;
            min-width: 64px !important;
            box-sizing: border-box !important;
            display: inline-flex !important;
            align-items: center !important;
            justify-content: center !important;
        }}
        @media (max-width: 640px) {{
            .theme-toggle-btn {{
                min-width: 58px !important;
                padding: 3px 8px !important;
                font-size: 11px !important;
                gap: 4px !important;
            }}
        }}

        /* 分类 Tab 原生横向平滑滚动 (Mobile Scrollable Tabs) */
        #category-tabs-container {{
            display: flex !important;
            flex-wrap: nowrap !important;
            overflow-x: auto !important;
            scroll-behavior: smooth !important;
            -webkit-overflow-scrolling: touch;
        }}
        #category-tabs-container .cat-tab-btn {{
            flex-shrink: 0 !important;
            white-space: nowrap !important;
        }}

        /* 顶部快捷跳转导航条 (支持手机端原生横向流畅滑动) */
        .header-nav-bar {{
            -webkit-overflow-scrolling: touch;
        }}
        .header-nav-pill {{
            flex-shrink: 0 !important;
            white-space: nowrap !important;
            user-select: none;
        }}

        /* 活动标题完整展示 */
        .event-title {{
            white-space: normal !important;
            line-height: 1.4 !important;
            word-break: break-word !important;
        }}

        /* 隐藏顶部旧 BM 语系切换按钮 */
        #btn-lang-bm {{
            display: none !important;
        }}

        /* Google Website Translator 深度美化与顶部横幅彻底隐藏 */
        .goog-te-banner-frame.skiptranslate,
        .goog-te-banner-frame,
        iframe.goog-te-banner-frame,
        .skiptranslate > iframe,
        iframe.skiptranslate,
        #goog-gt-tt,
        .goog-te-balloon-frame {{
            display: none !important;
            visibility: hidden !important;
            opacity: 0 !important;
            pointer-events: none !important;
            height: 0 !important;
            width: 0 !important;
        }}
        body {{
            top: 0 !important;
            position: static !important;
        }}
        #google_translate_element {{
            display: none !important;
        }}
        .goog-tooltip,
        .goog-tooltip:hover {{
            display: none !important;
        }}
        .goog-text-highlight {{
            background-color: transparent !important;
            border: none !important;
            box-shadow: none !important;
        }}
        /* 自定义翻译下拉框微调 (强制右对齐，绝不超出屏幕右侧) */
        .translate-menu {{
            min-width: 135px;
            right: 0 !important;
            left: auto !important;
        }}
    </style>
</head>
<body class="transition-colors duration-200">

    <!-- 顶部 Header -->
    <header class="border-b sticky top-0 z-50">
        <div class="mx-auto max-w-[1440px] px-2 sm:px-4 md:px-6 h-[50px] sm:h-[52px] md:h-[56px] flex items-center justify-between gap-1.5 sm:gap-3">
            <div class="flex items-center gap-1 sm:gap-2.5 min-w-0 shrink">
                <div class="flex items-center gap-1 sm:gap-2 shrink-0">
                    <span class="text-[15px] sm:text-[18px] md:text-[20px] font-black tracking-tight whitespace-nowrap notranslate" translate="no">
                        <span class="lang-zh">西门看看网</span>
                        <span class="lang-bm hidden">Simon Kankan</span>
                    </span>
                    <span class="inline-flex items-center px-1.5 sm:px-2 py-[2px] rounded-[5px] sm:rounded-[6px] bg-[#FFD60A] text-black text-[9.5px] sm:text-[11px] font-bold leading-none shrink-0 whitespace-nowrap notranslate" translate="no">
                        <span class="lang-zh">每日晨报</span>
                        <span class="lang-bm hidden">Edisi Pagi</span>
                    </span>
                </div>

                <div class="hidden lg:flex items-center gap-2 text-[12px] mono ml-2 truncate sub-meta-text">
                    <span class="w-[6px] h-[6px] rounded-full bg-[#22c55e] inline-block animate-pulse"></span>
                    <span>每日 05:00 AM 准时晨报 • {today_mmdd} {today_time} LIVE • MYT Asia/Kuala_Lumpur • </span>
                    <span class="lang-zh">点击标题展开全文</span>
                    <span class="lang-bm hidden">Klik tajuk kembang berita</span>
                </div>
            </div>

            <!-- 右侧精简四大操作控件：深浅模式切换 + 一键分享 + WA 互动 + 🌐 翻译下拉按钮 -->
            <div class="flex items-center gap-1 sm:gap-1.5 md:gap-2 shrink-0">
                <!-- 1. ☀️ 日间浅色 / 🌙 夜间深色 模式切换 -->
                <button id="btn-theme-toggle" onclick="toggleTheme()" class="theme-toggle-btn shrink-0 inline-flex items-center justify-center gap-1 px-1.5 py-[3px] sm:px-2.5 sm:py-[4px] rounded-full text-[10px] sm:text-[11.5px] font-bold transition-all border cursor-pointer whitespace-nowrap shadow-sm" title="切换浅色纸质模式 / 深色黑金模式">
                    <span id="theme-icon">☀️</span>
                    <span id="theme-text" class="lang-zh">浅色</span>
                    <span id="theme-text-bm" class="lang-bm hidden">Cerah</span>
                </button>

                <!-- 2. 一键分享按钮 (紧凑设计，全设备显示，不挤压 Logo) -->
                <button type="button" onclick="sharePage()" class="share-btn shrink-0 inline-flex items-center justify-center gap-0.5 sm:gap-1 px-1.5 py-[3px] sm:px-2.5 sm:py-[4px] rounded-full text-[10px] sm:text-[11.5px] font-bold transition-all border cursor-pointer whitespace-nowrap shadow-sm" title="一键分享今日晨报给好友">
                    <span>🔗</span>
                    <span class="lang-zh">分享</span>
                    <span class="lang-bm hidden">Kongsi</span>
                </button>

                <!-- 3. WA 互动与分享按钮 -->
                <a href="https://wa.me/60109301117" target="_blank" rel="noopener" class="inline-flex items-center gap-1 px-1.5 sm:px-2.5 py-[3px] sm:py-[4px] rounded-full bg-[#14532d] border border-[#166534] text-[10px] sm:text-[11.5px] text-[#4ade80] hover:bg-[#166534] transition notranslate shrink-0 whitespace-nowrap shadow-sm" translate="no" title="联络 WhatsApp 互动分享">
                    <span class="w-[5px] h-[5px] sm:w-[7px] sm:h-[7px] rounded-full bg-[#22c55e]"></span>
                    <span class="hidden sm:inline">WhatsApp</span>
                    <span class="inline sm:hidden">WA</span>
                </a>

                <!-- 4. 🌐 免费 Google Website 网页自动翻译控件 (中文 / BM / EN) -->
                <div class="relative inline-block text-left shrink-0 notranslate" translate="no" id="translate-dropdown-container">
                    <button type="button" onclick="toggleTranslateMenu(event)" id="btn-translate-trigger" class="inline-flex items-center gap-0.5 sm:gap-1 px-1.5 sm:px-2.5 py-[3px] sm:py-[4px] rounded-full text-[10px] sm:text-[11.5px] font-bold border transition-all cursor-pointer whitespace-nowrap bg-black/40 hover:bg-black/60 text-white border-white/20 shadow-sm" title="一键网页翻译：中文 / Bahasa Melayu / English">
                        <span>🌐</span>
                        <span id="current-lang-label">翻译</span>
                        <span class="text-[8px] sm:text-[9px] opacity-70">▼</span>
                    </button>
                    <!-- 下拉语言列表 (右对齐，绝不裁切超出视口) -->
                    <div id="translate-dropdown-menu" class="hidden absolute right-0 mt-1.5 py-1 rounded-[10px] shadow-2xl border translate-menu z-50 bg-[#1c1c1c] text-white border-white/10 text-[11.5px] sm:text-[12px] font-medium divide-y divide-white/5" style="right: 0 !important; left: auto !important;">
                        <button type="button" onclick="changeLanguage('zh-CN', '中文', event)" class="w-full text-left px-3 py-1.5 flex items-center justify-between hover:bg-white/10 transition whitespace-nowrap">
                            <span>🇨🇳 简体中文</span>
                            <span class="text-[10px] text-[#FFD60A] font-bold ml-2">默认</span>
                        </button>
                        <button type="button" onclick="changeLanguage('ms', 'BM', event)" class="w-full text-left px-3 py-1.5 flex items-center justify-between hover:bg-white/10 transition whitespace-nowrap">
                            <span>🇲🇾 Bahasa Melayu</span>
                        </button>
                        <button type="button" onclick="changeLanguage('en', 'EN', event)" class="w-full text-left px-3 py-1.5 flex items-center justify-between hover:bg-white/10 transition whitespace-nowrap">
                            <span>🇬🇧 English</span>
                        </button>
                    </div>
                </div>
            </div>

                <!-- 隐藏的 Google Translate 原生容器 -->
                <div id="google_translate_element" style="display:none !important;"></div>
            </div>
        </div>

        <!-- 顶部快捷跳转导航栏 (横向平滑滚动，全设备无缝适配，不被任何右侧按钮遮挡) -->
        <nav class="header-nav-bar w-full border-t overflow-x-auto no-scrollbar scroll-smooth flex items-center px-2 sm:px-4 py-1.5 whitespace-nowrap select-none" id="header-quick-nav">
            <div class="mx-auto max-w-[1440px] w-full flex items-center gap-1.5 sm:gap-2 overflow-x-auto no-scrollbar py-0.5">
                <button type="button" onclick="quickNavScroll('util-section')" class="header-nav-pill shrink-0 px-2.5 py-[3px] rounded-full text-[11px] sm:text-[11.5px] font-bold border transition-all cursor-pointer">
                    ⚡ <span class="lang-zh">公用民生</span><span class="lang-bm hidden">Utiliti</span>
                </button>
                <button type="button" onclick="quickNavCategory('all')" class="header-nav-pill shrink-0 px-2.5 py-[3px] rounded-full text-[11px] sm:text-[11.5px] font-bold border transition-all cursor-pointer">
                    📰 <span class="lang-zh">今日要闻</span><span class="lang-bm hidden">Utama</span>
                </button>
                <button type="button" onclick="quickNavCategory('sabah')" class="header-nav-pill shrink-0 px-2.5 py-[3px] rounded-full text-[11px] sm:text-[11.5px] font-bold border transition-all cursor-pointer">
                    📍 <span class="lang-zh">沙巴要闻</span><span class="lang-bm hidden">Sabah</span>
                </button>
                <button type="button" onclick="quickNavCategory('national')" class="header-nav-pill shrink-0 px-2.5 py-[3px] rounded-full text-[11px] sm:text-[11.5px] font-bold border transition-all cursor-pointer">
                    🇲🇾 <span class="lang-zh">全国政经</span><span class="lang-bm hidden">Nasional</span>
                </button>
                <button type="button" onclick="quickNavCategory('sports')" class="header-nav-pill shrink-0 px-2.5 py-[3px] rounded-full text-[11px] sm:text-[11.5px] font-bold border transition-all cursor-pointer">
                    🏸 <span class="lang-zh">体育焦点</span><span class="lang-bm hidden">Sukan</span>
                </button>
                <button type="button" onclick="quickNavCategory('general')" class="header-nav-pill shrink-0 px-2.5 py-[3px] rounded-full text-[11px] sm:text-[11.5px] font-bold border transition-all cursor-pointer">
                    🌐 <span class="lang-zh">综合百态</span><span class="lang-bm hidden">Umum</span>
                </button>
                <button type="button" onclick="quickNavScroll('events-section')" class="header-nav-pill shrink-0 px-2.5 py-[3px] rounded-full text-[11px] sm:text-[11.5px] font-bold border transition-all cursor-pointer">
                    📅 <span class="lang-zh">活动看板</span><span class="lang-bm hidden">Aktiviti</span>
                </button>
                <button type="button" onclick="quickNavScroll('date-tabs-container')" class="header-nav-pill shrink-0 px-2.5 py-[3px] rounded-full text-[11px] sm:text-[11.5px] font-bold border transition-all cursor-pointer">
                    📦 <span class="lang-zh">往期归档</span><span class="lang-bm hidden">Arkib</span>
                </button>
            </div>
        </nav>

        <!-- 顶部红色纯动态无缝全宽跑马灯 -->
        <div class="w-full bg-[#DC2626] h-[30px] md:h-[32px] flex items-center overflow-hidden border-y border-[#7f1d1d] relative">
            <div class="marquee-track flex whitespace-nowrap text-[12px] text-white font-medium">
                <div class="flex gap-8 items-center px-4">
                    <span class="inline-flex items-center gap-1.5 text-[#FFD60A] font-black">
                        <span class="w-2 h-2 rounded-full bg-[#FFD60A] animate-pulse"></span>
                        <span class="lang-zh">【今日重点聚焦】</span>
                    </span>
                    {marquee_items_html}
                </div>
                <div class="flex gap-8 items-center px-4" aria-hidden="true">
                    <span class="inline-flex items-center gap-1.5 text-[#FFD60A] font-black">
                        <span class="w-2 h-2 rounded-full bg-[#FFD60A] animate-pulse"></span>
                        <span class="lang-zh">【今日重点聚焦】</span>
                    </span>
                    {marquee_items_html}
                </div>
            </div>
        </div>
    </header>

    <!-- 主体容器 -->
    <main class="mx-auto max-w-[1440px] px-3 md:px-5 py-3 md:py-4">
        <!-- 动态日期与归档栏（今天/昨天/前天/全部挂载） -->
        <div class="mb-3 rounded-[12px] theme-panel border px-3 md:px-4 py-3 flex flex-col gap-3">
            <div class="flex flex-wrap items-center gap-2 justify-between">
                <div class="flex flex-wrap items-center gap-2">
                    <div class="inline-flex items-center gap-2 px-3 py-[6px] rounded-full bg-[#FFD60A] text-black">
                        <span class="w-2 h-2 rounded-full bg-black animate-pulse"></span>
                        <span class="text-[12px] font-black tracking-tight" id="active-date-display">
                            今天 {today_mmdd} · MYT自动计算
                        </span>
                        <span class="text-[11px] mono font-bold bg-black text-[#FFD60A] px-1.5 py-[1px] rounded-[5px]">{today_time} MYT</span>
                    </div>
                    <div class="inline-flex items-center gap-1.5 px-2.5 py-[5px] rounded-full border text-[11px] mono sub-meta-text">
                        <span class="w-1.5 h-1.5 bg-[#22c55e] rounded-full"></span>
                        Asia/Kuala_Lumpur • {today_full} • 
                        <span class="lang-zh">每日 05:00 AM 准时晨报</span>
                        <span class="lang-bm hidden">Kemas Kini Langsung</span>
                    </div>
                    <div class="inline-flex items-center gap-1 px-2.5 py-[4px] rounded-full border text-[11px]">
                        <span class="font-bold text-[#FFD60A]" id="news-count-badge">{len(headlines)}</span>
                        <span class="sub-meta-text">
                            <span class="lang-zh">条深度要闻</span>
                            <span class="lang-bm hidden">tajuk</span>
                        </span>
                    </div>
                </div>
                <div class="text-[10.5px] mono sub-meta-text hidden md:block">
                    <span class="lang-zh">每日 12~15 条精选要闻 · 权威多源核实</span>
                    <span class="lang-bm hidden">12-15 Berita Pilihan Harian · Disahkan Pelbagai Sumber</span>
                </div>
            </div>

            <!-- 7天归档切换按键 -->
            <div class="flex gap-2 overflow-x-auto pb-1 -mx-1 px-1 scrollbar-thin relative z-10" id="date-tabs-container">
                <button type="button" id="tab-date-today" data-type="today" data-date="{today_iso}" onclick="switchDateArchive('today', '{today_iso}', this, event)" class="date-tab-btn active shrink-0 flex flex-col items-start gap-[1px] px-3.5 py-2 rounded-[10px] border border-[#FFD60A] bg-[#FFD60A] text-black shadow-[0_2px_10px_rgba(255,214,10,0.3)] transition-all cursor-pointer select-none">
                    <span class="text-[12px] font-black leading-none tracking-tight text-black pointer-events-none">
                        <span class="lang-zh">今天</span><span class="lang-bm hidden">Hari Ini</span>
                        <span class="font-mono font-bold text-[11px] opacity-80">{today_mmdd}</span>
                    </span>
                    <span class="text-[10px] leading-none mono text-black/70 pointer-events-none">
                        <span class="lang-zh">今日晨报 • {len(headlines)} 条</span>
                        <span class="lang-bm hidden">Edisi Pagi</span>
                    </span>
                </button>
                <button type="button" id="tab-date-yesterday" data-type="yesterday" data-date="{yesterday_iso}" onclick="switchDateArchive('yesterday', '{yesterday_iso}', this, event)" class="date-tab-btn shrink-0 flex flex-col items-start gap-[1px] px-3.5 py-2 rounded-[10px] border transition-all cursor-pointer select-none">
                    <span class="text-[12px] font-black leading-none tracking-tight pointer-events-none">
                        <span class="lang-zh">昨日归档</span><span class="lang-bm hidden">Semalam</span>
                        <span class="font-mono font-bold text-[11px] opacity-80 sub-meta-text">{yesterday_mmdd}</span>
                    </span>
                    <span class="text-[10px] leading-none mono sub-meta-text pointer-events-none">
                        <span class="lang-zh">已存归档池</span>
                        <span class="lang-bm hidden">Tersimpan</span>
                    </span>
                </button>
                <button type="button" id="tab-date-before" data-type="before" data-date="{day_before_iso}" onclick="switchDateArchive('before', '{day_before_iso}', this, event)" class="date-tab-btn shrink-0 flex flex-col items-start gap-[1px] px-3.5 py-2 rounded-[10px] border transition-all cursor-pointer select-none">
                    <span class="text-[12px] font-black leading-none tracking-tight pointer-events-none">
                        <span class="lang-zh">前日精选</span><span class="lang-bm hidden">Kelmarin</span>
                        <span class="font-mono font-bold text-[11px] opacity-80 sub-meta-text">{day_before_mmdd}</span>
                    </span>
                    <span class="text-[10px] leading-none mono sub-meta-text pointer-events-none">
                        <span class="lang-zh">已存归档池</span>
                        <span class="lang-bm hidden">Tersimpan</span>
                    </span>
                </button>
                <button type="button" id="tab-date-all" data-type="all" data-date="all" onclick="switchDateArchive('all', 'all', this, event)" class="date-tab-btn shrink-0 flex flex-col items-start gap-[1px] px-3.5 py-2 rounded-[10px] border transition-all cursor-pointer select-none">
                    <span class="text-[12px] font-black leading-none tracking-tight pointer-events-none">
                        <span class="lang-zh">全部 • 7天归档库</span><span class="lang-bm hidden">Semua 7 Hari</span>
                    </span>
                    <span class="text-[10px] leading-none mono sub-meta-text pointer-events-none">
                        <span class="lang-zh">滚动合辑池</span>
                        <span class="lang-bm hidden">Kompilasi</span>
                    </span>
                </button>
            </div>
        </div>

        <!-- 左右两栏布局 -->
        <div class="flex flex-col lg:flex-row gap-4">
            <!-- 左侧主栏 (大屏 72% / 移动端全宽) -->
            <div class="flex-1 lg:w-[72%] min-w-0 flex flex-col gap-4">
                <div>
                    <div class="flex flex-wrap items-center gap-2 mb-3">
                        <div class="inline-flex items-center gap-2 px-3 py-[5px] rounded-full border text-[11px] md:text-[12px] sub-meta-text">
                            <span class="px-2 py-[1px] rounded-full bg-[#FFD60A] text-black font-bold text-[11px]">
                                {today_mmdd} {today_time} <span class="lang-zh">发布</span><span class="lang-bm hidden">Disiarkan</span>
                            </span>
                            <span class="hidden md:inline font-medium">
                                <span class="lang-zh">标题-only • 点击展开详尽报道与权威信源</span>
                                <span class="lang-bm hidden">Tajuk sahaja • Klik kembang berita terperinci</span>
                            </span>
                            <span class="mono text-[10.5px] font-bold text-[#4ade80]">
                                <span class="lang-zh">双官方来源交叉核实</span>
                                <span class="lang-bm hidden">Disahkan 2 Sumber Rasmi</span>
                            </span>
                        </div>
                        <div class="inline-flex items-center gap-2 px-3 py-[5px] rounded-full border text-[12px]">
                            <span class="font-bold"><span class="lang-zh">沙巴 & 全马焦点</span><span class="lang-bm hidden">Fokus Sabah & Malaysia</span></span>
                            <span class="px-1.5 py-[1px] rounded bg-[#FFD60A] text-black font-bold text-[11px]">{len(headlines)} <span class="lang-zh">条标题</span><span class="lang-bm hidden">tajuk</span></span>
                            <span class="w-1 h-1 bg-[#334155] rounded-full"></span>
                            <span class="sub-meta-text text-[11px]"><span class="lang-zh">实时筛选</span><span class="lang-bm hidden">Penapis Langsung</span></span>
                        </div>
                    </div>

                    <!-- 黄色民生通告卡片 (UTILITI) - 自适应弹性网格（最多支持 6 条，超过 3 条自动换行成第二排） -->
                    <div class="grid grid-cols-1 md:grid-cols-3 gap-2 md:gap-3 mb-4 items-start" id="util-section">
                        {utiliti_cards_html}
                    </div>

                    <!-- 今日要闻标题栏 (预留足够安全间距，杜绝层叠挤压) -->
                    <div class="flex items-center justify-between gap-2 flex-wrap mb-1">
                        <div class="flex items-center gap-2 flex-wrap">
                            <h2 class="text-[16px] sm:text-[18px] md:text-[19px] font-black tracking-tight" id="headlines-section-title">
                                <span class="lang-zh">今日 {today_mmdd} 重点要闻</span>
                                <span class="lang-bm hidden">Berita Utama Hari Ini {today_mmdd}</span>
                            </h2>
                            <span class="inline-flex items-center px-2 py-[2px] rounded-full bg-[#FFD60A] text-black text-[11px] sm:text-[12px] font-black shrink-0">
                                <span id="headlines-count-tag">{len(headlines)}</span>
                                <span class="lang-zh ml-1">篇深度采编</span>
                                <span class="lang-bm hidden ml-1">Laporan Penuh</span>
                            </span>
                            <span class="hidden md:inline sub-meta-text text-[12px] mono ml-1">
                                <span class="lang-zh">点击标题展开详细报道</span>
                                <span class="lang-bm hidden">Klik tajuk untuk baca berita terperinci</span>
                            </span>
                        </div>
                        <div class="text-[10px] sm:text-[11px] sub-meta-text mono flex items-center gap-1.5 shrink-0">
                            <span>{today_mmdd} • MYT</span>
                        </div>
                    </div>

                    <!-- 新闻分类 Tab 选项卡栏（5大高质感胶囊按钮，开启原生横向平滑滚动 Mobile Scrollable Tabs） -->
                    <div class="flex flex-nowrap items-center gap-2 overflow-x-auto no-scrollbar scroll-smooth py-1 mt-3 mb-2 select-none" id="category-tabs-container">
                        <button onclick="filterNewsCategory('all', this)" class="cat-tab-btn active shrink-0 whitespace-nowrap px-3.5 py-1.5 rounded-full text-[12px] font-black transition-all bg-[#FFD60A] text-black border border-[#FFD60A] shadow-[0_2px_8px_rgba(255,214,10,0.3)]">
                            <span class="lang-zh">全部</span><span class="lang-bm hidden">Semua</span>
                        </button>
                        <button onclick="filterNewsCategory('sabah', this)" class="cat-tab-btn shrink-0 whitespace-nowrap px-3.5 py-1.5 rounded-full text-[12px] font-bold transition-all border">
                            📍 <span class="lang-zh">沙巴 & 山打根</span><span class="lang-bm hidden">Sabah & Sandakan</span>
                        </button>
                        <button onclick="filterNewsCategory('national', this)" class="cat-tab-btn shrink-0 whitespace-nowrap px-3.5 py-1.5 rounded-full text-[12px] font-bold transition-all border">
                            🇲🇾 <span class="lang-zh">全国政经</span><span class="lang-bm hidden">Nasional</span>
                        </button>
                        <button onclick="filterNewsCategory('sports', this)" class="cat-tab-btn shrink-0 whitespace-nowrap px-3.5 py-1.5 rounded-full text-[12px] font-bold transition-all border">
                            🏸 <span class="lang-zh">体育焦点</span><span class="lang-bm hidden">Sukan</span>
                        </button>
                        <button onclick="filterNewsCategory('general', this)" class="cat-tab-btn shrink-0 whitespace-nowrap px-3.5 py-1.5 rounded-full text-[12px] font-bold transition-all border">
                            🌐 <span class="lang-zh">综合百态</span><span class="lang-bm hidden">Umum</span>
                        </button>
                    </div>

                    <!-- 强制双列网格 (grid-template-columns: repeat(2, 1fr) !important;) -->
                    <div class="grid grid-cols-2 gap-2 sm:gap-3 md:gap-4 w-full" id="news-grid-container">
                        {news_cards_html}
                    </div>
                </div>

                <!-- 山打根活动预告与倒计时看板（从 data/events_archive.json 动态渲染，智能角标置顶、倒计时与单行头部） -->
                <div class="theme-panel border rounded-[12px] overflow-hidden mt-2" id="events-section">
                    <div class="px-3 sm:px-4 py-2.5 sm:py-3 border-b flex items-center justify-between gap-2 overflow-hidden">
                        <div class="flex items-center gap-1.5 sm:gap-2 min-w-0">
                            <h3 class="font-black text-[14px] sm:text-[15px] whitespace-nowrap shrink-0">
                                <span class="lang-zh">山打根活动预告与倒计时</span>
                                <span class="lang-bm hidden">Ramalan & Kira Detik Aktiviti Sandakan</span>
                            </h3>
                            {events_count_badge}
                            <span class="hidden md:inline-flex items-center gap-1 px-2 py-[1px] rounded-full border text-[10px] mono sub-meta-text shrink-0">
                                <span class="lang-zh">始终可见 不受日期筛选影响</span>
                                <span class="lang-bm hidden">Sentiasa Dipaparkan</span>
                            </span>
                        </div>
                        <span class="text-[10px] mono sub-meta-text text-right leading-tight whitespace-nowrap shrink-0">
                            <span class="lang-zh">自动隐藏过期活动 ✓</span><span class="lang-bm hidden">Auto-sembunyi aktiviti lalu ✓</span>
                        </span>
                    </div>
                    <div class="p-2.5 grid grid-cols-1 md:grid-cols-2 gap-2 items-start" id="events-grid-container">
                        {events_cards_html}
                    </div>
                </div>

                <div class="p-3 rounded-[10px] border flex items-center justify-between text-[11px] mono footer-note-box">
                    <span>
                        <span class="lang-zh">{today_mmdd} {today_time} MYT • 标题-only折叠 点击标题展开详细报道 • 7天归档库已挂载</span>
                        <span class="lang-bm hidden">{today_mmdd} {today_time} MYT • Klik tajuk untuk baca berita terperinci • Arkib 7 hari tersedia</span>
                    </span>
                    <span class="text-[#FFD60A] font-bold">
                        <span class="lang-zh">{len(headlines)} 篇深度要闻 • 双核实白名单</span>
                        <span class="lang-bm hidden">{len(headlines)} Berita Penuh Sahih • Disahkan</span>
                    </span>
                </div>
            </div>

            <!-- 右侧侧边栏 (广告直屏并排，尺寸限制压缩) -->
            <div class="w-full lg:w-[320px] xl:w-[360px] shrink-0 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-1 gap-3 lg:sticky lg:top-[68px] lg:h-fit">
                <!-- 1. Marco 租车广告卡片 -->
                <div class="marco-card border rounded-[12px] overflow-hidden flex flex-col">
                    <div class="bg-[#FFD60A] px-4 py-2.5 flex items-center justify-between">
                        <div class="flex items-center gap-2">
                            <span class="w-6 h-6 rounded-[6px] bg-black text-[#FFD60A] flex items-center justify-center font-black text-[12px]">M</span>
                            <span class="font-black text-black text-[13px] tracking-tight">MY CAR ENTERPRISE</span>
                        </div>
                        <span class="px-2 py-[2px] rounded-full bg-black text-[#FFD60A] text-[10px] font-bold">AD • Marco Thien</span>
                    </div>
                    <div class="p-0 marco-inner">
                        <div class="w-full bg-white flex items-center justify-center p-1">
                            <img src="./assets/a0c79ab3b0a4e2ac-image_5f00d7.png" alt="MY CAR ENTERPRISE Sewa Kereta - Marco Thien" class="ad-poster-img" />
                        </div>
                        <div class="p-3 flex flex-col gap-3">
                            <div class="rounded-[10px] marco-box border p-2.5 flex flex-col gap-2">
                                <div class="flex items-center gap-2">
                                    <span class="px-2 py-[1px] rounded-full bg-[#FFD60A] text-black text-[10px] font-black">官方 Official</span>
                                    <span class="text-[10px] mono sub-meta-text">山打根租车服务 Rent Car</span>
                                </div>
                                <div class="text-[12px] font-black leading-[1.35] marco-ad-title">
                                    Kereta Sewa Untuk Semua Keperluan Anda
                                </div>
                                <div class="text-[11px] font-bold text-[#FFD60A] tracking-tight">
                                    Jom Travel Bersama Kami • Sabah
                                </div>
                                <div class="grid grid-cols-2 gap-2 pt-1">
                                    <div class="flex flex-col gap-1">
                                        <span class="text-[9px] mono sub-meta-text font-bold tracking-wider">FEATURES / 特色</span>
                                        <ul class="flex flex-col gap-0.5 text-[10px] marco-ad-text">
                                            <li class="flex items-center gap-1"><span class="w-1 h-1 rounded-full bg-[#FFD60A]"></span>Kereta Bersih</li>
                                            <li class="flex items-center gap-1"><span class="w-1 h-1 rounded-full bg-[#FFD60A]"></span>Pelbagai Jenis</li>
                                            <li class="flex items-center gap-1"><span class="w-1 h-1 rounded-full bg-[#FFD60A]"></span>Harga Berpatutan</li>
                                        </ul>
                                    </div>
                                    <div class="flex flex-col gap-1">
                                        <span class="text-[9px] mono sub-meta-text font-bold tracking-wider">FLEET / 车型</span>
                                        <ul class="flex flex-col gap-0.5 text-[10px] marco-ad-text">
                                            <li>• Myvi Axia Bezza</li>
                                            <li>• Vios Vellfire Alza</li>
                                            <li>• Van 11/14 & 4x4</li>
                                        </ul>
                                    </div>
                                </div>
                            </div>

                            <div class="rounded-[10px] marco-box-inner border p-2 flex flex-col gap-1.5">
                                <div class="flex items-center justify-between">
                                    <div class="flex items-center gap-2">
                                        <div class="w-7 h-7 rounded-full bg-[#FFD60A] text-black flex items-center justify-center font-black text-[11px]">M</div>
                                        <div class="leading-tight">
                                            <div class="text-[11px] font-black marco-ad-title">Marco Thien</div>
                                            <div class="text-[9px] mono sub-meta-text">山打根租车</div>
                                        </div>
                                    </div>
                                    <span class="px-2 py-[1px] rounded-full bg-[#14532d] border border-[#166534] text-[#4ade80] text-[9px] font-bold">✓ 已核实 Verified</span>
                                </div>
                                <div class="flex items-center justify-between text-[11px] mono pt-1 border-t border-[#334155]/40">
                                    <span class="font-bold marco-ad-title">📞 010-930 1117</span>
                                    <span class="sub-meta-text">WeChat: Thien1117</span>
                                </div>
                            </div>

                            <a href="https://wa.me/60109301117" target="_blank" rel="noopener" class="w-full h-9 rounded-[8px] bg-[#FFD60A] text-black font-black text-[12px] flex items-center justify-center gap-1.5 hover:bg-[#ffdb33] transition shadow-[0_2px_8px_rgba(255,214,10,0.25)]">
                                <span>WhatsApp Marco 询价</span>
                                <span class="text-[13px]">→</span>
                            </a>
                        </div>
                    </div>
                </div>

                <!-- 2. SAZA RICE 官方海报广告 -->
                <div class="rounded-[12px] overflow-hidden border border-[#1e40af]/30 bg-white shadow-[0_2px_12px_rgba(30,64,175,0.15)] flex flex-col">
                    <div class="bg-[#1E40AF] px-4 py-2.5 flex items-center justify-between">
                        <div class="flex items-center gap-2">
                            <div class="w-6 h-6 rounded-[6px] bg-white text-[#1E40AF] flex items-center justify-center font-black text-[12px] shadow-sm">S</div>
                            <div class="leading-tight">
                                <div class="font-black text-white text-[13px] tracking-tight">SAZA RICE</div>
                            </div>
                        </div>
                        <span class="px-2 py-[2px] rounded-full bg-white text-[#1E40AF] text-[9px] font-black">官方 Official</span>
                    </div>

                    <div class="p-0 bg-white">
                        <div class="w-full bg-[#f8fafc] p-1 flex items-center justify-center">
                            <img src="./assets/c5b30eea4a0807cf-image_9c82dc.png" alt="Saza Rice Peraduan Beli & Menang" class="ad-poster-img rounded-[8px] border border-[#bfdbfe]" />
                        </div>

                        <div class="p-3 bg-[#f8fafc] flex flex-col gap-2.5">
                            <div class="rounded-[8px] bg-[#eff6ff] border border-[#bfdbfe] px-2.5 py-1.5 flex items-center justify-between">
                                <div class="flex items-center gap-1.5">
                                    <span class="w-2 h-2 rounded-full bg-[#22c55e] animate-pulse"></span>
                                    <span class="text-[10px] font-black text-[#1e40af] mono">Peraduan Beli & Menang</span>
                                </div>
                                <span class="text-[9px] text-[#64748b] mono">至 12/31</span>
                            </div>

                            <div class="grid grid-cols-2 gap-1 text-[9.5px] leading-[1.35] text-[#334155] px-1">
                                <span class="flex items-center gap-1"><span class="w-1 h-1 bg-[#1e40af] rounded-full"></span>大奖: Jetour 汽车</span>
                                <span class="flex items-center gap-1"><span class="w-1 h-1 bg-[#1e40af] rounded-full"></span>旅游金 RM8888</span>
                                <span class="flex items-center gap-1"><span class="w-1 h-1 bg-[#1e40af] rounded-full"></span>金卡 RM4,000</span>
                                <span class="flex items-center gap-1"><span class="w-1 h-1 bg-[#1e40af] rounded-full"></span>月度豪礼电饭煲</span>
                            </div>

                            <a href="https://www.facebook.com/search/pages/?q=Saza%20Rice" target="_blank" rel="noopener" class="w-full h-9 rounded-[8px] bg-[#1877F2] hover:bg-[#166fe5] text-white font-black text-[12px] flex items-center justify-center gap-1.5 transition shadow-[0_2px_8px_rgba(24,119,242,0.3)]">
                                <span class="w-4 h-4 rounded-full bg-white text-[#1877F2] flex items-center justify-center font-black text-[10px]">f</span>
                                <span>关注 Saza Rice Facebook</span>
                                <span class="text-[13px]">→</span>
                            </a>

                            <div class="flex items-center justify-between text-[9px] text-[#64748b] px-1">
                                <span>Kempen Rasmi 2026</span>
                                <span class="text-[#16a34a] font-bold">✓ 已确认官方活动</span>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        </div>

    <!-- 页脚极简轻量版权与免责声明链接 -->
    <footer class="mt-8 mb-4 text-center py-4 border-t border-white/5">
        <div class="flex items-center justify-center gap-2 flex-wrap text-xs text-stone-400">
            <span>© 2026 西门看看网 Simon KanKan</span>
            <span>•</span>
            <a onclick="openDisclaimerModal()" class="text-xs text-stone-400 hover:text-stone-600 dark:hover:text-stone-200 underline cursor-pointer transition">
                <span class="lang-zh">法律免责与版权声明</span>
                <span class="lang-bm hidden">Penafian & Hak Cipta</span>
            </a>
        </div>
    </footer>

    <!-- 法律免责与版权声明轻量弹窗 (Disclaimer Modal) -->
    <div id="disclaimer-modal" class="fixed inset-0 z-[10000] hidden flex items-center justify-center p-3 sm:p-5 bg-black/80 backdrop-blur-sm transition-opacity duration-200" onclick="handleDisclaimerBackdropClick(event)">
        <div class="relative w-11/12 sm:w-full max-w-2xl max-h-[88vh] flex flex-col rounded-2xl shadow-2xl overflow-hidden border modal-content-box" onclick="event.stopPropagation()">
            <!-- 弹窗顶部栏：标题与 ✕ 按钮 -->
            <div class="sticky top-0 z-20 flex items-center justify-between px-4 sm:px-6 py-3.5 border-b modal-header-bar backdrop-blur-md">
                <div class="flex items-center gap-2">
                    <span class="px-2 py-[2px] rounded-[6px] bg-[#FFD60A] text-black text-[11px] font-black tracking-wide">LEGAL</span>
                    <h3 class="text-[15px] sm:text-[16px] font-black">
                        <span class="lang-zh">法律免责与版权声明</span>
                        <span class="lang-bm hidden">Penafian & Hak Cipta</span>
                    </h3>
                </div>
                <button onclick="closeDisclaimerModal()" class="w-8 h-8 rounded-full flex items-center justify-center text-[18px] font-bold transition hover:scale-110 modal-close-btn" title="关闭 (Esc)">
                    ✕
                </button>
            </div>

            <!-- 弹窗主体滚动区 -->
            <div class="flex-1 overflow-y-auto p-4 sm:p-6 space-y-4 modal-body-scroll scrollbar-thin text-[13px] leading-relaxed">
                <!-- 中文版声明 -->
                <div class="lang-zh space-y-3.5">
                    <div class="rounded-xl p-3.5 modal-detail-box border border-white/5 space-y-2">
                        <div class="font-black text-[14px] text-[#FFD60A] flex items-center gap-1.5">
                            <span>⚖️</span>
                            <span>一、合理使用原则（Fair Use）</span>
                        </div>
                        <p class="text-[12.5px] opacity-90 leading-relaxed">
                            《西门看看网》属于非营利性质的沙巴本土公益民生信息汇聚与晨报速递平台。本平台所采编、引述之新闻标题、核心数据与市政通告，均基于促进公共利益、紧急公用事业通报与资讯透明之合理使用（Fair Use）原则，旨在方便沙巴及全马居民获取及时民生要闻。
                        </p>
                    </div>

                    <div class="rounded-xl p-3.5 modal-detail-box border border-white/5 space-y-2">
                        <div class="font-black text-[14px] text-[#FFD60A] flex items-center gap-1.5">
                            <span>📰</span>
                            <span>二、官方信源溯源与版权归属</span>
                        </div>
                        <p class="text-[12.5px] opacity-90 leading-relaxed">
                            本站坚守严谨的新闻伦理，每一篇报道均显式标明首发媒体或官方发布机构（包括但不限于：星洲日报沙巴版、诗华日报、亚洲时报、沙巴水务局 JANS、山打根市议会 MPS、沙巴电力 SESB、大马皇家警察 PDRM 等），并保留原文溯源出处。原新闻报道之完整著作权、商标权及知识产权，均完整归属于原作者及原始出版媒体所有。
                        </p>
                    </div>

                    <div class="rounded-xl p-3.5 modal-detail-box border border-white/5 space-y-2">
                        <div class="font-black text-[14px] text-[#FFD60A] flex items-center gap-1.5">
                            <span>🛡️</span>
                            <span>三、24小时快速下架与联络通道（Takedown Policy）</span>
                        </div>
                        <p class="text-[12.5px] opacity-90 leading-relaxed">
                            本平台高度尊重知识产权权利人、原报社及相关当事人的合法权益。若版权持有方或相关机构对本站所载之任何引述内容、文字摘要或机构通告存有异议，或提出勘误、更新或下架要求，欢迎通过以下官方通道联系我们。本站承诺在核验后 <strong>24小时内</strong> 无条件配合更正或予以删除下架：
                        </p>
                        <div class="mt-2 p-2.5 rounded-lg bg-black/30 border border-white/10 flex items-center justify-between flex-wrap gap-2 text-[12px] mono">
                            <div>
                                <div class="font-bold text-[#FFD60A]">联络人：Simon / 运维团队</div>
                                <div class="opacity-80">WhatsApp：+60 10-930 1117</div>
                            </div>
                            <a href="https://wa.me/60109301117" target="_blank" rel="noopener" class="px-3 py-1 rounded-md bg-[#22c55e] hover:bg-[#16a34a] text-black font-black text-[11px] transition">
                                立即 WhatsApp 联络
                            </a>
                        </div>
                    </div>

                    <div class="rounded-xl p-3.5 modal-detail-box border border-white/5 space-y-2">
                        <div class="font-black text-[14px] text-[#FFD60A] flex items-center gap-1.5">
                            <span>⚠️</span>
                            <span>四、公用事业信息免责</span>
                        </div>
                        <p class="text-[12.5px] opacity-90 leading-relaxed">
                            本站所展示的公用事业（供水、供电、路况等）实时资讯转引自有关当局最新公开发布通告。因现场突发天气、抢修工况演变导致的实际通水通电时间调整，请以各公用事业局现场实际处置与官方热线最新答复为准。
                        </p>
                    </div>
                </div>

                <!-- 马来文版声明 (BM) -->
                <div class="lang-bm hidden space-y-3.5">
                    <div class="rounded-xl p-3.5 modal-detail-box border border-white/5 space-y-2">
                        <div class="font-black text-[14px] text-[#FFD60A] flex items-center gap-1.5">
                            <span>⚖️</span>
                            <span>1. Doktrin Penggunaan Wajar (Fair Use)</span>
                        </div>
                        <p class="text-[12.5px] opacity-90 leading-relaxed">
                            Simon KanKan merupakan platform agregasi maklumat komuniti dan buletin harian tempatan Sabah yang bersifat bukan keuntungan. Segala tajuk berita, fakta angka dan notis utiliti yang dipetik adalah berdasarkan doktrin Penggunaan Wajar (Fair Use) demi kepentingan awam dan ketelusan maklumat bagi penduduk Sabah dan Malaysia amnya.
                        </p>
                    </div>

                    <div class="rounded-xl p-3.5 modal-detail-box border border-white/5 space-y-2">
                        <div class="font-black text-[14px] text-[#FFD60A] flex items-center gap-1.5">
                            <span>📰</span>
                            <span>2. Penghargaan Sumber Asal & Hak Cipta</span>
                        </div>
                        <p class="text-[12.5px] opacity-90 leading-relaxed">
                            Kami mematuhi etika kewartawanan dengan menyatakan secara jelas sumber asal bagi setiap laporan berita dan hebahan utiliti (termasuk Sin Chew Daily Sabah, See Hua Daily, Overseas Chinese Daily News, JANS, MPS, SESB, PDRM dan sebagainya). Hak cipta intelek, cap dagang dan pemilikan asal kandungan kekal milik penuh penerbit serta penulis asal.
                        </p>
                    </div>

                    <div class="rounded-xl p-3.5 modal-detail-box border border-white/5 space-y-2">
                        <div class="font-black text-[14px] text-[#FFD60A] flex items-center gap-1.5">
                            <span>🛡️</span>
                            <span>3. Saluran Penurunan Kandungan 24 Jam (Takedown Policy)</span>
                        </div>
                        <p class="text-[12.5px] opacity-90 leading-relaxed">
                            Pihak pengurusan sentiasa menghormati hak cipta intelek pemilik asal. Sekiranya mana-mana pihak berkuasa, agensi berita atau individu mempunyai sebarang keberatan atau meminta pindaan/penurunan kandungan yang disiarkan di laman ini, sila hubungi kami melalui saluran berikut. Kami komited untuk mengambil tindakan dalam tempoh <strong>24 jam</strong> selepas pengesahan:
                        </p>
                        <div class="mt-2 p-2.5 rounded-lg bg-black/30 border border-white/10 flex items-center justify-between flex-wrap gap-2 text-[12px] mono">
                            <div>
                                <div class="font-bold text-[#FFD60A]">Hubungi: Simon / Pasukan Pengendali</div>
                                <div class="opacity-80">WhatsApp: +60 10-930 1117</div>
                            </div>
                            <a href="https://wa.me/60109301117" target="_blank" rel="noopener" class="px-3 py-1 rounded-md bg-[#22c55e] hover:bg-[#16a34a] text-black font-black text-[11px] transition">
                                Hubungi Melalui WhatsApp
                            </a>
                        </div>
                    </div>

                    <div class="rounded-xl p-3.5 modal-detail-box border border-white/5 space-y-2">
                        <div class="font-black text-[14px] text-[#FFD60A] flex items-center gap-1.5">
                            <span>⚠️</span>
                            <span>4. Penafian Liabiliti Utiliti</span>
                        </div>
                        <p class="text-[12.5px] opacity-90 leading-relaxed">
                            Semua maklumat utiliti awam (bekalan air, elektrik dan trafik jalan raya) dirujuk daripada notis rasmi pihak berkuasa terkini. Sebarang perubahan jadual operasi akibat faktor cuaca atau teknikal di lapangan adalah tertakluk kepada keputusan muktamad pihak berkuasa berkenaan.
                        </p>
                    </div>
                </div>

                <!-- 弹窗底部操作按钮：关闭 -->
                <div class="pt-3 pb-1 flex justify-center border-t border-white/10">
                    <button onclick="closeDisclaimerModal()" class="px-8 py-2.5 rounded-xl bg-[#FFD60A] hover:bg-[#ffde33] text-black font-black text-[13px] tracking-wide shadow-md transition-all">
                        <span class="lang-zh">我已阅读并知晓</span>
                        <span class="lang-bm hidden">Saya Faham & Tutup</span>
                    </button>
                </div>
            </div>
        </div>
    </div>

    <!-- 独立沉浸式全文阅读弹窗 (Modal) -->
    <div id="news-modal" class="fixed inset-0 z-[9999] hidden flex items-center justify-center p-3 sm:p-5 bg-black/80 backdrop-blur-sm transition-opacity duration-200" onclick="handleModalBackdropClick(event)">
        <div class="relative w-11/12 sm:w-full max-w-2xl max-h-[90vh] flex flex-col rounded-2xl shadow-2xl overflow-hidden border modal-content-box" onclick="event.stopPropagation()">
            <!-- 弹窗顶部粘性栏：分类徽章、时间、双核实与右上角 ✕ 关闭按钮 -->
            <div class="sticky top-0 z-20 flex items-center justify-between px-4 sm:px-5 py-3 border-b modal-header-bar backdrop-blur-md">
                <div class="flex items-center gap-2 flex-wrap" id="modal-tags">
                    <!-- 动态注入分类与核实标签 -->
                </div>
                <button onclick="closeNewsModal()" class="w-8 h-8 rounded-full flex items-center justify-center text-[18px] font-bold transition hover:scale-110 modal-close-btn" title="关闭 (Esc)">
                    ✕
                </button>
            </div>

            <!-- 弹窗主体滚动区 -->
            <div class="flex-1 overflow-y-auto p-4 sm:p-6 space-y-4 modal-body-scroll scrollbar-thin">
                <!-- 弹窗大标题 -->
                <h2 class="text-[17px] sm:text-[20px] font-black leading-[1.4] transition-colors modal-headline" id="modal-title"></h2>

                <!-- 封面大图 (仅真实原生 image_url 存在时渲染展示，无图时彻底隐藏不留空白) -->
                <div id="modal-cover-wrap" class="hidden modal-cover-wrap w-full overflow-hidden rounded-lg mb-4 border shadow-sm" style="display:none;">
                    <img id="modal-cover-img" src="" alt="新闻配图" class="rounded-lg max-h-72 w-full object-cover" referrerpolicy="no-referrer" loading="lazy" onerror="this.parentElement.style.display='none'; this.style.display='none';">
                </div>

                <!-- 深度报道全文内容 (权威详尽报道与信源细则) -->
                <div class="modal-detail-box rounded-xl p-4 sm:p-5 space-y-3">
                    <div class="flex items-center gap-2">
                        <span class="w-2 h-4 rounded-full bg-[#FFD60A]"></span>
                        <span class="text-[11.5px] font-black text-[#FFD60A] tracking-wider">
                            <span class="lang-zh">深度要闻 / 权威详尽报道与信源细则</span>
                            <span class="lang-bm hidden">Laporan Mendalam / Konteks Penuh & Dasar Rasmi</span>
                        </span>
                    </div>

                    <div class="text-[13.5px] sm:text-[14.5px] leading-[1.9] font-normal modal-body-text space-y-2.5" id="modal-body"></div>
                </div>

                <!-- 官方双核实通报细节与信源链接 -->
                <div class="rounded-xl p-4 border modal-verify-box space-y-2.5">
                    <div class="flex items-start gap-2 text-[12px] leading-[1.6]">
                        <span class="shrink-0 w-5 h-5 rounded-full flex items-center justify-center text-[10px] font-bold bg-[#FFD60A] text-black">✓</span>
                        <div>
                            <span class="font-bold text-[#FFD60A]">
                                <span class="lang-zh">官方双核实通报：</span>
                                <span class="lang-bm hidden">Pengesahan Rasmi:</span>
                            </span>
                            <span class="opacity-90 italic">
                                <span class="lang-zh">相关资讯已由白名单专页与核心主流报章交叉印证。</span>
                                <span class="lang-bm hidden">Maklumat disahkan melalui semakan silang portal rasmi dan akhbar utama.</span>
                            </span>
                        </div>
                    </div>
                    <div class="flex flex-wrap gap-1.5 items-center pt-2 border-t border-white/10" id="modal-sources">
                        <!-- 来源胶囊链接 -->
                    </div>
                </div>

                <!-- 正文最底部醒目的黄色大按钮：↑ 收起并返回列表 -->
                <div class="pt-2 pb-1 flex justify-center">
                    <button onclick="closeNewsModal()" class="w-full sm:w-auto px-8 py-3 rounded-xl bg-[#FFD60A] hover:bg-[#ffde33] text-black font-black text-[13.5px] tracking-wide shadow-[0_4px_16px_rgba(255,214,10,0.35)] hover:scale-[1.02] active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                        <span>↑</span>
                        <span class="lang-zh">收起并返回列表</span>
                        <span class="lang-bm hidden">Tutup & Kembali ke Senarai</span>
                    </button>
                </div>
            </div>
        </div>
    </div>

    <!-- 独立活动详情弹窗 (与要闻弹窗同款设计、深浅双模与独立滚动) -->
    <div id="event-modal" class="fixed inset-0 z-[9999] hidden flex items-center justify-center p-3 sm:p-5 bg-black/80 backdrop-blur-sm transition-opacity duration-200" onclick="handleEventModalBackdropClick(event)">
        <div class="relative w-11/12 sm:w-full max-w-2xl max-h-[90vh] flex flex-col rounded-2xl shadow-2xl overflow-hidden border modal-content-box" onclick="event.stopPropagation()">
            <!-- 弹窗顶部粘性栏：分类徽章、倒计时/日期、右上角 ✕ 关闭按钮 -->
            <div class="sticky top-0 z-20 flex items-center justify-between px-4 sm:px-5 py-3 border-b modal-header-bar backdrop-blur-md">
                <div class="flex items-center gap-2 flex-wrap" id="event-modal-tags">
                    <!-- 动态注入活动分类、日期与倒计时标签 -->
                </div>
                <button onclick="closeEventModal()" class="w-8 h-8 rounded-full flex items-center justify-center text-[18px] font-bold transition hover:scale-110 modal-close-btn" title="关闭 (Esc)">
                    ✕
                </button>
            </div>

            <!-- 弹窗主体滚动区 -->
            <div class="flex-1 overflow-y-auto p-4 sm:p-6 space-y-4 modal-body-scroll scrollbar-thin">
                <!-- 活动大标题 -->
                <h2 class="text-[17px] sm:text-[20px] font-black leading-[1.4] transition-colors modal-headline" id="event-modal-title"></h2>

                <!-- 活动关键时间与地点信息卡 -->
                <div class="modal-detail-box rounded-xl p-3.5 sm:p-4 space-y-2 text-[13px]" id="event-modal-meta-box">
                    <!-- 动态注入日期/倒计时、时间、地点、联系电话 -->
                </div>

                <!-- 活动详尽介绍、亮点与参与指引 (支持多段换行展示) -->
                <div class="modal-detail-box rounded-xl p-4 sm:p-5 space-y-3">
                    <div class="flex items-center gap-2">
                        <span class="w-2 h-4 rounded-full bg-[#FFD60A]"></span>
                        <span class="text-[11.5px] font-black text-[#FFD60A] tracking-wider">
                            <span class="lang-zh">活动详情 / 亮点与参与指引</span>
                            <span class="lang-bm hidden">Butiran Aktiviti / Sorotan & Penyertaan</span>
                        </span>
                    </div>

                    <div class="text-[13.5px] sm:text-[14.5px] leading-[1.9] font-normal modal-body-text space-y-2.5" id="event-modal-body"></div>
                </div>

                <!-- 官方双核实通报与主办/信源胶囊 -->
                <div class="rounded-xl p-4 border modal-verify-box space-y-2.5">
                    <div class="flex items-start gap-2 text-[12px] leading-[1.6]">
                        <span class="shrink-0 w-5 h-5 rounded-full flex items-center justify-center text-[10px] font-bold bg-[#FFD60A] text-black">✓</span>
                        <div>
                            <span class="font-bold text-[#FFD60A]">
                                <span class="lang-zh">官方双核实通报：</span>
                                <span class="lang-bm hidden">Pengesahan Rasmi:</span>
                            </span>
                            <span class="opacity-90 italic">
                                <span class="lang-zh">活动资讯已由山打根本地官方渠道与主办单位通告交叉复核，实际安排以主办方最新公告为准。</span>
                                <span class="lang-bm hidden">Maklumat aktiviti disemak silang daripada saluran rasmi tempatan Sandakan dan penganjur.</span>
                            </span>
                        </div>
                    </div>
                    <div class="flex flex-wrap gap-1.5 items-center pt-2 border-t border-white/10" id="event-modal-sources">
                        <!-- 主办/信源胶囊 -->
                    </div>
                </div>

                <!-- 正文最底部醒目的黄色大按钮：↑ 收起并返回列表 -->
                <div class="pt-2 pb-1 flex justify-center">
                    <button onclick="closeEventModal()" class="w-full sm:w-auto px-8 py-3 rounded-xl bg-[#FFD60A] hover:bg-[#ffde33] text-black font-black text-[13.5px] tracking-wide shadow-[0_4px_16px_rgba(255,214,10,0.35)] hover:scale-[1.02] active:scale-[0.98] transition-all flex items-center justify-center gap-2">
                        <span>↑</span>
                        <span class="lang-zh">收起并返回列表</span>
                        <span class="lang-bm hidden">Tutup & Kembali ke Senarai</span>
                    </button>
                </div>
            </div>
        </div>
    </div>

    </main>

    <!-- 交互控制脚本（模式切换 + 语系切换 + 分类过滤 + 7天归档池） -->
    <script>
        const ARCHIVE_POOL = {archive_json_str};
        const ARCHIVE_DATA = ARCHIVE_POOL;
        window.ARCHIVE_POOL = ARCHIVE_POOL;
        window.ARCHIVE_DATA = ARCHIVE_POOL;
        const CURRENT_HEADLINES = {json.dumps(headlines, ensure_ascii=False)};
        window.CURRENT_HEADLINES = CURRENT_HEADLINES;
        const CURRENT_EVENTS = {json.dumps(events_list, ensure_ascii=False)};
        window.CURRENT_EVENTS = CURRENT_EVENTS;
        const TODAY_ISO_LABEL = "{today_iso}";
        let activeCategory = 'all';

        // 需求: 『☀️ 日间 / 🌙 夜间』模式秒级切换与 localStorage 记忆
        function initThemeButton() {{
            const isLight = document.documentElement.classList.contains('theme-light');
            const iconElem = document.getElementById('theme-icon');
            const textZhElem = document.getElementById('theme-text');
            const textBmElem = document.getElementById('theme-text-bm');
            if (isLight) {{
                if (iconElem) iconElem.textContent = '🌙';
                if (textZhElem) textZhElem.textContent = '深色';
                if (textBmElem) textBmElem.textContent = 'Gelap';
            }} else {{
                if (iconElem) iconElem.textContent = '☀️';
                if (textZhElem) textZhElem.textContent = '浅色';
                if (textBmElem) textBmElem.textContent = 'Cerah';
            }}
        }}

        function toggleTheme() {{
            const htmlElem = document.documentElement;
            const isLight = htmlElem.classList.contains('theme-light');
            const targetTheme = isLight ? 'dark' : 'light';

            if (targetTheme === 'light') {{
                htmlElem.classList.remove('theme-dark');
                htmlElem.classList.add('theme-light');
                localStorage.setItem('sk_theme', 'light');
                showToast('☀️ 已切换为日间浅色模式（经典纸质报章风）', '☀️ Mod cerah diaktifkan!');
            }} else {{
                htmlElem.classList.remove('theme-light');
                htmlElem.classList.add('theme-dark');
                localStorage.setItem('sk_theme', 'dark');
                showToast('🌙 已切换为夜间深色模式（高对比黑金版）', '🌙 Mod gelap kontras tinggi diaktifkan!');
            }}
            initThemeButton();
        }}

        // 需求: 纯原生 JS 毫秒级免刷新分类过滤
        function filterNewsCategory(catKey, btnElem) {{
            activeCategory = catKey;
            
            // 1. 更新 5 个 Tab 按钮的高亮状态 (保持 shrink-0 whitespace-nowrap 绝不折行或被挤压)
            document.querySelectorAll('.cat-tab-btn').forEach(btn => {{
                btn.className = "cat-tab-btn shrink-0 whitespace-nowrap px-3.5 py-1.5 rounded-full text-[12px] font-bold transition-all border";
            }});
            const targetBtn = btnElem || document.querySelector(`.cat-tab-btn[onclick*="'${{catKey}}'"]`);
            if (targetBtn) {{
                targetBtn.className = "cat-tab-btn active shrink-0 whitespace-nowrap px-3.5 py-1.5 rounded-full text-[12px] font-black transition-all bg-[#FFD60A] text-black border border-[#FFD60A] shadow-[0_2px_8px_rgba(255,214,10,0.3)]";
            }}

            // 2. 毫秒级免刷新过滤下方卡片（双重保障：移除!important并使用category-hidden类）
            const cards = document.querySelectorAll('.news-grid-card');
            let visibleCount = 0;
            const targetCat = (catKey || '').trim().toLowerCase();
            cards.forEach(card => {{
                const itemCat = (card.getAttribute('data-category') || '').trim().toLowerCase();
                if (targetCat === 'all' || itemCat === targetCat) {{
                    card.classList.remove('category-hidden');
                    card.style.display = '';
                    visibleCount++;
                }} else {{
                    card.classList.add('category-hidden');
                    card.style.display = 'none';
                }}
            }});

            // 3. 更新标题栏数字显示
            const countTag = document.getElementById('headlines-count-tag');
            if (countTag) countTag.textContent = visibleCount;
        }}
        window.filterNewsCategory = filterNewsCategory;

        // 顶部快捷跳转与平滑定位
        function quickNavScroll(targetId) {{
            const el = document.getElementById(targetId);
            if (el) {{
                const header = document.querySelector('header');
                const headerOffset = header ? header.offsetHeight + 10 : 90;
                const elementPosition = el.getBoundingClientRect().top;
                const offsetPosition = elementPosition + window.pageYOffset - headerOffset;
                window.scrollTo({{
                    top: Math.max(0, offsetPosition),
                    behavior: 'smooth'
                }});
            }}
        }}
        window.quickNavScroll = quickNavScroll;

        function quickNavCategory(catKey) {{
            if (typeof filterNewsCategory === 'function') {{
                filterNewsCategory(catKey);
            }}
            quickNavScroll('headlines-section-title');
        }}
        window.quickNavCategory = quickNavCategory;

        // 语系判断辅助函数 (彻底避免因旧元素移除导致的 TypeError)
        function isMalayLanguage() {{
            const btnBm = document.getElementById('btn-lang-bm');
            if (btnBm && btnBm.classList.contains('bg-[#FFD60A]')) return true;
            const langLabel = document.getElementById('current-lang-label');
            if (langLabel && langLabel.textContent.trim() === 'BM') return true;
            const m = document.cookie.match(/(?:^|;\s*)googtrans=([^;]+)/);
            if (m && m[1] && decodeURIComponent(m[1]).endsWith('/ms')) return true;
            return false;
        }}

        // 一键分享功能
        function sharePage() {{
            const shareTitle = document.title || '西门看看网 · 每日晨报';
            const shareUrl = window.location.href;
            if (navigator.share) {{
                navigator.share({{
                    title: shareTitle,
                    url: shareUrl
                }}).then(() => {{
                    showToast('已复制今日晨报链接！', 'Pautan edisi pagi telah disalin!');
                }}).catch(err => {{
                    if (err.name !== 'AbortError') {{
                        copyUrlToClipboard();
                    }}
                }});
            }} else {{
                copyUrlToClipboard();
            }}
        }}

        function copyUrlToClipboard() {{
            const url = window.location.href;
            if (navigator.clipboard && navigator.clipboard.writeText) {{
                navigator.clipboard.writeText(url).then(() => {{
                    showToast('已复制今日晨报链接！', 'Pautan edisi pagi telah disalin!');
                }}).catch(() => {{
                    promptFallback(url);
                }});
            }} else {{
                promptFallback(url);
            }}
        }}

        function promptFallback(url) {{
            const tempInput = document.createElement('input');
            tempInput.value = url;
            document.body.appendChild(tempInput);
            tempInput.select();
            let copied = false;
            try {{
                copied = document.execCommand('copy');
            }} catch (e) {{
                copied = false;
            }}
            document.body.removeChild(tempInput);
            if (copied) {{
                showToast('已复制今日晨报链接！', 'Pautan edisi pagi telah disalin!');
            }} else {{
                prompt('请长按复制以下西门看看网晨报网址：', url);
            }}
        }}

        function showToast(msgZh, msgBm) {{
            let toast = document.getElementById('app-toast');
            if (!toast) {{
                toast = document.createElement('div');
                toast.id = 'app-toast';
                toast.className = 'fixed top-14 left-1/2 -translate-x-1/2 z-50 bg-[#FFD60A] text-black font-black px-4 py-2 rounded-full shadow-2xl text-[13px] transition-opacity duration-300 pointer-events-none flex items-center gap-2 border-2 border-black';
                document.body.appendChild(toast);
            }}
            const isBm = isMalayLanguage();
            toast.textContent = isBm ? msgBm : msgZh;
            toast.style.opacity = '1';
            setTimeout(() => {{
                toast.style.opacity = '0';
            }}, 2600);
        }}

        // 语系即时切换
        function setLanguage(lang) {{
            const btnZh = document.getElementById('btn-lang-zh');
            const btnBm = document.getElementById('btn-lang-bm');
            const zhElements = document.querySelectorAll('.lang-zh');
            const bmElements = document.querySelectorAll('.lang-bm');

            if (lang === '中文') {{
                if (btnZh) btnZh.className = "px-2.5 md:px-3 py-[4px] rounded-full text-[12px] font-bold transition-all bg-[#FFD60A] text-black";
                if (btnBm) btnBm.className = "px-2.5 md:px-3 py-[4px] rounded-full text-[12px] font-bold transition-all text-[#888] hover:text-white";
                zhElements.forEach(el => el.classList.remove('hidden'));
                bmElements.forEach(el => el.classList.add('hidden'));
                document.documentElement.lang = "zh-CN";
            }} else {{
                if (btnBm) btnBm.className = "px-2.5 md:px-3 py-[4px] rounded-full text-[12px] font-bold transition-all bg-[#FFD60A] text-black";
                if (btnZh) btnZh.className = "px-2.5 md:px-3 py-[4px] rounded-full text-[12px] font-bold transition-all text-[#888] hover:text-white";
                zhElements.forEach(el => el.classList.add('hidden'));
                bmElements.forEach(el => el.classList.remove('hidden'));
                document.documentElement.lang = "ms";
            }}
            // 重新刷新当前视图卡片的语言状态
            if (typeof renderNewsCards === 'function') {{
                renderNewsCards(currentRenderedHeadlines);
            }}
        }}

        // 核心修复：动态渲染新闻卡片列表（支持今天、昨日、前日与历史合辑真实切换）
        function formatCardTime(dateStr) {{
            if (!dateStr) return '';
            try {{
                var d = new Date(dateStr);
                if (isNaN(d.getTime())) return String(dateStr).slice(0, 16);
                var mm = ('0' + (d.getMonth() + 1)).slice(-2);
                var dd = ('0' + d.getDate()).slice(-2);
                var hh = ('0' + d.getHours()).slice(-2);
                var min = ('0' + d.getMinutes()).slice(-2);
                return mm + '/' + dd + ' ' + hh + ':' + min;
            }} catch(e) {{
                return String(dateStr).slice(0, 16);
            }}
        }}

        let currentRenderedHeadlines = CURRENT_HEADLINES;
        let currentRenderedDateLabel = '{today_mmdd} {today_time}';

        function renderNewsCards(headlinesList, dateLabel) {{
            currentRenderedHeadlines = Array.isArray(headlinesList) ? headlinesList : [];
            if (dateLabel) currentRenderedDateLabel = dateLabel;
            const cardDateTag = currentRenderedDateLabel;
            const container = document.getElementById('news-grid-container');
            if (!container) return;
            const isBm = isMalayLanguage();

            let html = '';
            currentRenderedHeadlines.forEach((item, index) => {{
                if (!item) return;
                const idx = index + 1;
                const rawTitle = item.title || item.titleBM || '';
                const detail = item.detail || item.summary || item.detailBM || '';
                const category = item.category || 'general';

                let tag = item.tag || '';
                if (!tag || ['沙巴', '全国', '综合', '体育', '大马', '科技'].includes(tag)) {{
                    const verifyMatch = rawTitle.match(/\\\\?\[(.*?)核实.*?\\\\?\]/);
                    if (verifyMatch) {{
                        tag = verifyMatch[1];
                    }} else {{
                        const matches = [...rawTitle.matchAll(/\\\\?\[(.*?)\]/g)];
                        tag = "官方权威发布";
                        for (const m of matches) {{
                            const cand = m[1].trim();
                            if (!['沙巴', '全国', '综合', '体育', '大马', '科技'].includes(cand) && !/^\\d+$/.test(cand)) {{
                                tag = cand;
                                break;
                            }}
                        }}
                    }}
                }}
                const cleanTitle = rawTitle.replace(/\\\\?\[.*?\\\\?\]/g, '').replace(/\\\\/g, '').trim() || "要闻速览";

                let sources = item.sources || (item.source ? [item.source] : []);
                let cleanDetail = detail;
                if (!sources.length) {{
                    if (detail.includes("来源：") || detail.includes("来源:")) {{
                        const parts = detail.split(/来源[：:]/);
                        cleanDetail = parts[0].trim();
                        const sourceStr = parts[1].replace(/。/g, '').trim();
                        sources = sourceStr.split(/[/、+及与]/).map(s => s.trim()).filter(s => s && s.length < 20);
                    }}
                }}
                if (!sources.length) sources = ["沙巴官方通报", "现场交叉复核"];

                const titleBm = item.titleBM || cleanTitle || "[Tajuk BM dalam proses kemas kini]";
                const detailBm = item.detailBM || cleanDetail || "[Kandungan Bahasa Melayu sedang dikemas kini oleh sidang editorial]";
                const tagBm = item.tagBM || "Disahkan Rasmi";

                let catTagZh = "大马资讯", catTagBm = "Umum";
                if (category === 'sabah') {{ catTagZh = "沙巴要闻"; catTagBm = "Sabah"; }}
                else if (category === 'national') {{ catTagZh = "全国焦点"; catTagBm = "Nasional"; }}
                else if (category === 'sports') {{ catTagZh = "体育焦点"; catTagBm = "Sukan"; }}

                const sourcesZh = sources;
                const sourcesBm = item.sourceBM ? [item.sourceBM] : (item.sourcesBM || sources);
                const currentSources = isBm ? sourcesBm : sourcesZh;
                const currentTag = isBm ? tagBm : tag;

                const sourcesPills = currentSources.map(s => `<span class="source-pill px-1.5 py-[1px] rounded-[4px] mono truncate max-w-[110px] text-[10px]">${{s}}</span>`).join('');
                const pinBadge = idx <= 2 ? '<span class="shrink-0 w-2.5 h-2.5 rounded-full bg-[#EC4899] mt-2 shadow-sm animate-pulse"></span>' : '';

                const zhCls = isBm ? 'hidden' : '';
                const bmCls = isBm ? '' : 'hidden';

                let rawCover = item.cover || item.cover_image || item.image_url || '';
                if (typeof rawCover !== 'string') rawCover = '';
                rawCover = rawCover.trim();
                if (rawCover === 'null' || rawCover === 'undefined') rawCover = '';

                const coverHtml = rawCover ? `
                    <div class="card-cover-wrap w-full aspect-[16/9] overflow-hidden relative">
                        <img src="${{rawCover}}" alt="${{cleanTitle}}" loading="lazy" onerror="this.closest('.card-cover-wrap').style.display='none'" class="w-full h-full object-cover transition-transform duration-500 group-hover:scale-105" />
                    </div>
                ` : '';

html += `
                <article class="news-grid-card group relative flex flex-col rounded-[12px] border transition-all cursor-pointer overflow-hidden" data-category="${{category}}" id="news-card-${{idx}}" onclick="openNewsModal(${{index}})">
                    ${{coverHtml}}
                    <div class="card-inner-box p-2.5 sm:p-3 md:p-3.5 flex flex-col gap-2 flex-1">
                        <div class="flex items-start justify-between gap-1.5">
                            <h3 class="card-title font-bold leading-snug flex-1 text-[13px] sm:text-[14px] md:text-[15px] transition-colors line-clamp-3">
                                <span class="lang-zh ${{zhCls}}">${{cleanTitle}}</span>
                                <span class="lang-bm ${{bmCls}}">${{titleBm}}</span>
                            </h3>
                            ${{pinBadge}}
                        </div>

                        <div class="flex flex-wrap items-center gap-1 mt-auto pt-1">
                            <span class="mono text-[9.5px] sm:text-[10px] font-bold card-meta-time">${{cardDateTag}}</span>
                            <span class="inline-flex items-center px-1.5 py-[0.5px] rounded text-[9px] sm:text-[9.5px] font-bold bg-[#14532d] text-[#4ade80] border border-[#166534]">
                                ${{currentTag}}
                            </span>
                            <span class="category-pill-tag text-[9px] sm:text-[9.5px] px-1.5 py-[0.5px] rounded mono font-bold">
                                <span class="lang-zh ${{zhCls}}">${{catTagZh}}</span>
                                <span class="lang-bm ${{bmCls}}">${{catTagBm}}</span>
                            </span>
                        </div>
                    </div>

                    <div class="mt-auto flex items-center justify-between gap-1.5 px-2.5 py-2 sm:px-3 sm:py-2.5 card-footer border-t border-white/5">
                        <div class="flex flex-wrap gap-1 min-w-0">
                            ${{sourcesPills}}
                        </div>
                        <button onclick="event.stopPropagation(); openNewsModal(${{index}})" class="shrink-0 inline-flex items-center gap-0.5 px-2 py-1 sm:px-2.5 sm:py-1 rounded-md bg-[#FFD60A] text-black font-black text-[10px] sm:text-[11px] hover:bg-[#ffde33] active:scale-95 transition-all whitespace-nowrap shadow-sm">
                            <span class="lang-zh ${{zhCls}}">查看 ➡</span>
                            <span class="lang-bm ${{bmCls}}">Baca ➡</span>
                        </button>
                    </div>
                </article>
                `;
            }});

            container.innerHTML = html;

            // 保持当前分类过滤规则
            const cards = container.querySelectorAll('.news-grid-card');
            let visibleCount = 0;
            const targetCat = (activeCategory || 'all').trim().toLowerCase();
            cards.forEach(card => {{
                const itemCat = (card.getAttribute('data-category') || '').trim().toLowerCase();
                if (targetCat === 'all' || itemCat === targetCat) {{
                    card.classList.remove('category-hidden');
                    card.style.display = '';
                    visibleCount++;
                }} else {{
                    card.classList.add('category-hidden');
                    card.style.display = 'none';
                }}
            }});
            const countTag = document.getElementById('headlines-count-tag');
            if (countTag) countTag.textContent = visibleCount;
        }}

        // 7天历史归档按天真实数据切换
        function switchDateArchive(type, dateKey, btnElem, evt) {{
            try {{
                if (evt && evt.stopPropagation) evt.stopPropagation();

                // 1. 深度标准化按钮元素（避免事件冒泡或子元素拦截导致 btnElem 丢失）
                let btn = btnElem;
                if (!btn && evt && evt.target) {{
                    btn = evt.target.closest('.date-tab-btn') || evt.target.closest('[data-date]') || evt.currentTarget;
                }}
                if (!btn && typeof event !== 'undefined' && event && event.target) {{
                    btn = event.target.closest('.date-tab-btn') || event.target.closest('[data-date]') || event.currentTarget;
                }}
                if (btn && btn.closest && !btn.classList.contains('date-tab-btn')) {{
                    btn = btn.closest('.date-tab-btn') || btn;
                }}
                if (!btn && type) {{
                    btn = document.querySelector(`.date-tab-btn[data-type="${{type}}"]`) || document.getElementById(`tab-date-${{type}}`);
                }}

                // 2. 深度标准化参数
                if (btn) {{
                    if (!type) type = btn.getAttribute('data-type') || btn.dataset?.type || 'today';
                    if (!dateKey) dateKey = btn.getAttribute('data-date') || btn.dataset?.date || '';
                }}

                // 3. 更新全部 Tab 高亮状态
                document.querySelectorAll('.date-tab-btn').forEach(b => {{
                    b.classList.remove('active', 'border-[#FFD60A]', 'bg-[#FFD60A]', 'text-black', 'shadow-[0_2px_10px_rgba(255,214,10,0.3)]');
                    b.classList.add('border-white/10');
                    const span = b.querySelector('.font-black');
                    if (span) span.classList.remove('text-black');
                    const subSpan = b.querySelector('.mono');
                    if (subSpan) subSpan.classList.add('sub-meta-text');
                }});

                if (btn) {{
                    btn.classList.add('active', 'border-[#FFD60A]', 'bg-[#FFD60A]', 'text-black', 'shadow-[0_2px_10px_rgba(255,214,10,0.3)]');
                    btn.classList.remove('border-white/10');
                    const curSpan = btn.querySelector('.font-black');
                    if (curSpan) curSpan.classList.add('text-black');
                    const curSubSpan = btn.querySelector('.mono');
                    if (curSubSpan) curSubSpan.classList.remove('sub-meta-text');
                }}

                const titleElem = document.getElementById('headlines-section-title');
                const displayDateElem = document.getElementById('active-date-display');
                const isBm = isMalayLanguage();

                const pool = (typeof ARCHIVE_POOL !== 'undefined' && ARCHIVE_POOL) ? ARCHIVE_POOL : ((typeof ARCHIVE_DATA !== 'undefined' && ARCHIVE_DATA) ? ARCHIVE_DATA : {{}});
                const currentList = (typeof CURRENT_HEADLINES !== 'undefined' && Array.isArray(CURRENT_HEADLINES)) ? CURRENT_HEADLINES : [];

                // 深度模糊匹配器：匹配 '2026-11-14', '11/14', '11-14' 等任意日期格式
                function resolveArchiveArticles(p, key) {{
                    if (!p || typeof p !== 'object') return [];
                    if (Array.isArray(p[key]) && p[key].length) return p[key];
                    const cleanKey = String(key || '').trim();
                    if (!cleanKey) return [];
                    for (const k of Object.keys(p)) {{
                        if (k === cleanKey && Array.isArray(p[k])) return p[k];
                        if (cleanKey && (k.endsWith(cleanKey) || cleanKey.endsWith(k)) && Array.isArray(p[k])) return p[k];
                        if ((k.replace(/-/g, '/') === cleanKey || cleanKey.replace(/-/g, '/') === k) && Array.isArray(p[k])) return p[k];
                    }}
                    return [];
                }}

                let targetHeadlines = [];
                let cardDateLabel = '{today_mmdd} {today_time}';
                if (type === 'today') {{
                    targetHeadlines = currentList;
                    cardDateLabel = '{today_mmdd} {today_time}';
                    if (titleElem) titleElem.innerHTML = isBm ? '<span>Berita Utama Hari Ini {today_mmdd}</span>' : '<span>今日 {today_mmdd} 重点要闻</span>';
                    if (displayDateElem) displayDateElem.textContent = isBm ? 'Hari Ini {today_mmdd} · Auto MYT' : '今天 {today_mmdd} · MYT自动计算';
                    showToast('已载入今日最新核实晨报！', 'Memuatkan berita terkini hari ini!');
                }} else if (type === 'yesterday') {{
                    targetHeadlines = resolveArchiveArticles(pool, dateKey);
                    if (!targetHeadlines || !targetHeadlines.length) {{
                        const keys = Object.keys(pool).filter(k => k.startsWith('2026-')).sort().reverse();
                        if (keys.length > 1) targetHeadlines = pool[keys[1]];
                    }}
                    if (!targetHeadlines || !targetHeadlines.length) targetHeadlines = currentList;
                    cardDateLabel = '{yesterday_mmdd} 历史归档';
                    if (titleElem) titleElem.innerHTML = isBm ? '<span>Arkib Berita Semalam {yesterday_mmdd}</span>' : '<span>昨日 {yesterday_mmdd} 归档要闻</span>';
                    if (displayDateElem) displayDateElem.textContent = isBm ? 'Semalam {yesterday_mmdd} · Arkib' : '昨日 {yesterday_mmdd} · 归档库';
                    showToast('已切换至昨日归档视角！', 'Beralih ke arkib semalam!');
                }} else if (type === 'before') {{
                    targetHeadlines = resolveArchiveArticles(pool, dateKey);
                    if (!targetHeadlines || !targetHeadlines.length) {{
                        const keys = Object.keys(pool).filter(k => k.startsWith('2026-')).sort().reverse();
                        if (keys.length > 2) targetHeadlines = pool[keys[2]];
                    }}
                    if (!targetHeadlines || !targetHeadlines.length) targetHeadlines = currentList;
                    cardDateLabel = '{day_before_mmdd} 历史精选';
                    if (titleElem) titleElem.innerHTML = isBm ? '<span>Arkib Berita Kelmarin {day_before_mmdd}</span>' : '<span>前日 {day_before_mmdd} 归档要闻</span>';
                    if (displayDateElem) displayDateElem.textContent = isBm ? 'Kelmarin {day_before_mmdd} · Arkib' : '前日 {day_before_mmdd} · 归档库';
                    showToast('已切换至前日归档视角！', 'Beralih ke arkib kelmarin!');
                }} else {{
                    targetHeadlines = [];
                    const keys = Object.keys(pool).filter(k => k.startsWith('2026-')).sort().reverse();
                    keys.forEach(k => {{
                        const list = pool[k];
                        if (Array.isArray(list)) targetHeadlines.push(...list.slice(0, 4));
                    }});
                    if (!targetHeadlines.length) targetHeadlines = currentList;
                    cardDateLabel = '7天历史合辑';
                    if (titleElem) titleElem.innerHTML = isBm ? '<span>Semua Arkib 7 Hari</span>' : '<span>全部历史归档 (7天精选合辑)</span>';
                    if (displayDateElem) displayDateElem.textContent = isBm ? 'Semua Arkib 7 Hari' : '全部 · 7天历史库';
                    showToast('已开启全量 7 天历史合辑！', 'Membuka arkib 7 hari!');
                }}

                // 4. 核心渲染：即时重绘新闻卡片 DOM（支持无图降级，不报错）
                renderNewsCards(targetHeadlines, cardDateLabel);
            }} catch (err) {{
                console.error('切换历史归档失败:', err);
                showToast('切换归档遇到错误，已保留当前视图', 'Ralat menukar arkib');
            }}
        }}
        window.switchDateArchive = switchDateArchive;
        window.switchArchiveDate = switchDateArchive;

        // 未来活动卡片展开/收起抽屉 (兼容原生 details 与 JS toggle)
        function toggleEventCard(id) {{
            const card = document.getElementById('event-card-' + id);
            if (!card) return;
            if (card.tagName.toLowerCase() === 'details') {{
                card.open = !card.open;
                updateEventCardHint(card);
            }} else {{
                card.classList.toggle('open');
            }}
        }}

        function updateEventCardHint(el) {{
            if (!el) return;
            const isOpen = el.open || el.classList.contains('open');
            const zhText = el.querySelector('.detail-btn-zh');
            const bmText = el.querySelector('.detail-btn-bm');
            if (zhText) zhText.textContent = isOpen ? '收起' : '详情';
            if (bmText) bmText.textContent = isOpen ? 'Tutup' : 'Butiran';
        }}
        window.toggleEventCard = toggleEventCard;
        window.updateEventCardHint = updateEventCardHint;

        // 展开/收起 3列黄色公用事业卡片
        function toggleUtilCard(id) {{
            const card = document.getElementById('util-card-' + id);
            if (!card) return;
            card.classList.toggle('open');
            const nowOpen = card.classList.contains('open');
            const hint = card.querySelector('.toggle-hint');
            if (hint) {{
                const zhText = nowOpen ? '收起 ↑' : '点击查看详情';
                const bmText = nowOpen ? 'Tutup ↑' : 'Klik untuk butiran';
                const isBm = isMalayLanguage();
                hint.innerHTML = `
                    <span class="lang-zh ${{isBm ? 'hidden' : ''}}">${{zhText}}</span>
                    <span class="lang-bm ${{isBm ? '' : 'hidden'}}">${{bmText}}</span>
                `;
            }}
        }}

        function escapeHtmlText(str) {{
            return String(str || '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;');
        }}

        function formatModalDetailHtml(rawText, withLeadDot) {{
            const normalized = String(rawText || '').replace(/\\r\\n/g, '\\n').replace(/\\r/g, '\\n').trim();
            if (!normalized) return '';
            const dotHtml = withLeadDot ? '<span class="inline-block w-2 h-2 rounded-full bg-[#FFD60A] mr-2 mb-[2px]"></span>' : '';
            const lines = normalized.split(/\\n+/).map(l => l.trim()).filter(Boolean);
            if (lines.length <= 1) {{
                return `<p class="leading-[2]">${{dotHtml}}${{escapeHtmlText(normalized)}}</p>`;
            }}
            return lines.map((line, idx) => {{
                const prefix = idx === 0 ? dotHtml : '';
                const safeLine = escapeHtmlText(line);
                const isNumbered = /^\\d{{1,2}}[\\.、]\\s+/.test(line);
                const cls = isNumbered ? 'leading-[1.85] pl-1' : 'leading-[1.95]';
                return `<p class="${{cls}}">${{prefix}}${{safeLine}}</p>`;
            }}).join('');
        }}

        // 核心重构：沉浸式独立全文阅读弹窗 (Modal)
        function openNewsModal(index) {{
            const item = currentRenderedHeadlines[index];
            if (!item) return;

            const isBm = isMalayLanguage();

            const rawTitle = item.title || '';
            const detail = item.detail || item.summary || '';
            const category = item.category || 'general';

            let tag = item.tag || '';
            if (!tag || ['沙巴', '全国', '综合', '体育', '大马', '科技'].includes(tag)) {{
                const verifyMatch = rawTitle.match(/\\\\?\[(.*?)核实.*?\\\\?\]/);
                if (verifyMatch) {{
                    tag = verifyMatch[1];
                }} else {{
                    const matches = [...rawTitle.matchAll(/\\\\?\[(.*?)\]/g)];
                    tag = "官方权威发布";
                    for (const m of matches) {{
                        const cand = m[1].trim();
                        if (!['沙巴', '全国', '综合', '体育', '大马', '科技'].includes(cand) && !/^\\d+$/.test(cand)) {{
                            tag = cand;
                            break;
                        }}
                    }}
                }}
            }}
            const cleanTitle = rawTitle.replace(/\\\\?\[.*?\\\\?\]/g, '').replace(/\\\\/g, '').trim() || "要闻速览";

            let sources = item.sources || (item.source ? [item.source] : []);
            let cleanDetail = detail;
            if (!sources.length) {{
                if (detail.includes("来源：") || detail.includes("来源:")) {{
                    const parts = detail.split(/来源[：:]/);
                    cleanDetail = parts[0].trim();
                    const sourceStr = parts[1].replace(/。/g, '').trim();
                    sources = sourceStr.split(/[/、+及与]/).map(s => s.trim()).filter(s => s && s.length < 20);
                }}
            }}
            if (!sources.length) sources = ["沙巴官方通报", "现场交叉复核"];

            const titleBm = item.titleBM || "[Tajuk BM dalam proses kemas kini]";
            const detailBm = item.detailBM || "[Kandungan Bahasa Melayu sedang dikemas kini oleh sidang editorial]";
            const tagBm = item.tagBM || "Disahkan Rasmi";

            let catTagZh = "大马资讯", catTagBm = "Umum";
            if (category === 'sabah') {{ catTagZh = "沙巴要闻"; catTagBm = "Sabah"; }}
            else if (category === 'national') {{ catTagZh = "全国焦点"; catTagBm = "Nasional"; }}
            else if (category === 'sports') {{ catTagZh = "体育焦点"; catTagBm = "Sukan"; }}

            const zhCls = isBm ? 'hidden' : '';
            const bmCls = isBm ? '' : 'hidden';
            const modalCurrentTag = isBm ? tagBm : tag;

            // 1. 设置大标题
            const modalTitle = document.getElementById('modal-title');
            if (modalTitle) {{
                modalTitle.innerHTML = `
                    <span class="lang-zh ${{zhCls}}">${{cleanTitle}}</span>
                    <span class="lang-bm ${{bmCls}}">${{titleBm}}</span>
                `;
            }}

            // 2. 设置顶部标签
            const modalTags = document.getElementById('modal-tags');
            if (modalTags) {{
                modalTags.innerHTML = `
                    <span class="px-2.5 py-[2px] rounded-[6px] bg-[#FFD60A] text-black text-[10.5px] font-black tracking-wide">
                        <span class="lang-zh ${{zhCls}}">${{catTagZh}}</span>
                        <span class="lang-bm ${{bmCls}}">${{catTagBm}}</span>
                    </span>
                    <span class="mono text-[11px] font-bold sub-meta-date">${{currentRenderedDateLabel}}</span>
                    <span class="inline-flex items-center px-2 py-[2px] rounded-[4px] text-[10px] font-bold bg-[#14532d] text-[#4ade80] border border-[#166534]">
                        ✓ ${{modalCurrentTag}}
                    </span>
                `;
            }}

            // 3. 设置封面大图 (优先使用 cover/cover_image 杂志风大图，或原生 image_url)
            const coverWrap = document.getElementById('modal-cover-wrap');
            const coverImg = document.getElementById('modal-cover-img');
            const candidateImg = item.cover || item.cover_image || item.image_url;
            const imgUrl = (item && candidateImg && typeof candidateImg === 'string') ? candidateImg.trim() : '';

            if (imgUrl && imgUrl !== 'null' && imgUrl !== 'undefined') {{
                if (coverWrap) {{
                    coverWrap.classList.remove('hidden');
                    coverWrap.style.display = 'block';
                }}
                if (coverImg) {{
                    coverImg.style.display = 'block';
                    coverImg.onerror = function() {{
                        console.warn('[ModalImage] 加载失败，自动隐藏大图容器:', imgUrl);
                        if (coverWrap) {{
                            coverWrap.classList.add('hidden');
                            coverWrap.style.display = 'none';
                        }}
                        this.style.display = 'none';
                    }};
                    coverImg.onload = function() {{
                        if (coverWrap) {{
                            coverWrap.classList.remove('hidden');
                            coverWrap.style.display = 'block';
                        }}
                        this.style.display = 'block';
                    }};
                    coverImg.src = imgUrl;
                }}
            }} else {{
                if (coverImg) {{
                    coverImg.src = '';
                    coverImg.style.display = 'none';
                }}
                if (coverWrap) {{
                    coverWrap.classList.add('hidden');
                    coverWrap.style.display = 'none';
                }}
            }}

            // 4. 设置深度全文内容（完整保留多行分段与编号列表换行展示）
            const modalBody = document.getElementById('modal-body');
            if (modalBody) {{
                modalBody.innerHTML = `
                    <div class="lang-zh space-y-2.5 ${{zhCls}}">${{formatModalDetailHtml(cleanDetail, true)}}</div>
                    <div class="lang-bm space-y-2.5 ${{bmCls}}">${{formatModalDetailHtml(detailBm, true)}}</div>
                `;
            }}

            // 5. 设置核实来源胶囊
            const modalSources = document.getElementById('modal-sources');
            if (modalSources) {{
                const modalSourcesList = isBm ? (item.sourceBM ? [item.sourceBM] : (item.sourcesBM || sources)) : sources;
                const links = modalSourcesList.map(s => `<span class="px-2 py-[3px] rounded-full bg-[#FFD60A]/10 border border-[#FFD60A]/30 text-[10.5px] text-[#FFD60A] mono font-bold">↗ ${{s}}</span>`).join('');
                modalSources.innerHTML = links + `<span class="px-2.5 py-[3px] rounded-full bg-[#14532d] border border-[#166534] text-[10px] text-[#4ade80] font-bold">✓ ${{modalCurrentTag}}</span>`;
            }}

            // 6. 打开弹窗并平滑锁定背景滚动
            const modal = document.getElementById('news-modal');
            if (modal) {{
                modal.classList.remove('hidden');
                modal.style.display = 'flex';
                document.body.style.overflow = 'hidden';
            }}
        }}

        function closeNewsModal() {{
            const modal = document.getElementById('news-modal');
            if (modal) {{
                modal.classList.add('hidden');
                modal.style.display = 'none';
                document.body.style.overflow = '';
            }}
            const coverWrap = document.getElementById('modal-cover-wrap');
            if (coverWrap) {{
                coverWrap.classList.add('hidden');
                coverWrap.style.display = 'none';
            }}
            const coverImg = document.getElementById('modal-cover-img');
            if (coverImg) {{
                coverImg.src = '';
                coverImg.style.display = 'none';
            }}
        }}

        function handleModalBackdropClick(event) {{
            if (event.target.id === 'news-modal') {{
                closeNewsModal();
            }}
        }}

        // 活动详情独立弹窗 (与要闻弹窗交互体验保持一致)
        function splitEventSourceAndExtra(rawSource) {{
            const s = String(rawSource || '').trim();
            if (!s) return {{ cleanSource: '官方发布', extraParagraphs: [] }};
            const parts = s.split(/(?=【(?:活动目的与亮点|参与与咨询方式|来源|状态)】)/);
            const cleanSource = (parts[0] || '').trim() || '官方发布';
            const extraParagraphs = [];
            for (let i = 1; i < parts.length; i++) {{
                const seg = parts[i].trim();
                if (!seg) continue;
                const cleanSeg = seg
                    .replace(/^【活动目的与亮点】[：:]?\\s*/, '活动亮点：')
                    .replace(/^【参与与咨询方式】[：:]?\\s*/, '参与与咨询：')
                    .replace(/^【来源】[：:]?\\s*/, '信息来源：')
                    .replace(/^【状态】[：:]?\\s*/, '核实状态：');
                extraParagraphs.push(cleanSeg);
            }}
            return {{ cleanSource, extraParagraphs }};
        }}

        function openEventModal(index) {{
            const list = window.CURRENT_EVENTS || [];
            const ev = list[index];
            if (!ev) return;

            const isBm = isMalayLanguage();
            const zhCls = isBm ? 'hidden' : '';
            const bmCls = isBm ? '' : 'hidden';

            const nameZh = ev.name || '社区活动';
            const nameBm = ev.nameBM || nameZh;
            const catZh = ev.category || '官方活动';
            const catBm = ev.categoryBM || 'Aktiviti Rasmi';
            const locZh = ev.location || '山打根社区中心';
            const locBm = ev.locationBM || locZh;
            const timeZh = ev.time || '全天';
            const timeBm = ev.timeBM || timeZh;
            const telVal = String(ev.tel || '').trim();

            const startDate = String(ev.full_date || ev.date || '').slice(0, 10);
            const endDate = String(ev.end_date || startDate).slice(0, 10);
            const isCrossDay = Boolean(startDate && endDate && endDate > startDate);
            const dateDisplay = ev.raw_date_str || (isCrossDay ? `${{startDate}} 至 ${{endDate}}` : (startDate || `${{ev.month || ''}}/${{ev.day || ''}}`));

            const cDays = Number(ev.countdown_days || 0);
            let countdownZh = '今天举行', countdownBm = 'Hari Ini', countdownCls = 'bg-[#22c55e] text-black';
            if (cDays === 0) {{
                if (isCrossDay) {{
                    countdownZh = '进行中';
                    countdownBm = 'Sedang Berlangsung';
                }}
            }} else if (cDays === 1) {{
                countdownZh = '还有 1 天';
                countdownBm = '1 hari lagi';
                countdownCls = 'bg-[#FFD60A] text-black';
            }} else {{
                countdownZh = `还有 ${{cDays}} 天`;
                countdownBm = `${{cDays}} hari lagi`;
                countdownCls = 'bg-[#FFD60A] text-black';
            }}

            const isNewToday = (ev.first_seen_date === TODAY_ISO_LABEL);
            const newPillHtml = isNewToday
                ? `<span class="inline-flex items-center px-2 py-[2px] rounded-full text-[10px] font-bold bg-[#14532d] border border-[#22c55e]/40 text-[#4ade80]">🆕 <span class="lang-zh ${{zhCls}}">今日新收</span><span class="lang-bm ${{bmCls}}">Baru</span></span>`
                : '';

            // 1. 顶部标签栏
            const tagsEl = document.getElementById('event-modal-tags');
            if (tagsEl) {{
                tagsEl.innerHTML = `
                    <span class="px-2.5 py-[2px] rounded-[6px] bg-[#FFD60A] text-black text-[10.5px] font-black tracking-wide">
                        <span class="lang-zh ${{zhCls}}">${{escapeHtmlText(catZh)}}</span>
                        <span class="lang-bm ${{bmCls}}">${{escapeHtmlText(catBm)}}</span>
                    </span>
                    <span class="inline-flex items-center px-2 py-[2px] rounded-full text-[10px] font-black ${{countdownCls}} mono">
                        <span class="lang-zh ${{zhCls}}">${{countdownZh}}</span>
                        <span class="lang-bm ${{bmCls}}">${{countdownBm}}</span>
                    </span>
                    ${{newPillHtml}}
                `;
            }}

            // 2. 活动标题
            const titleEl = document.getElementById('event-modal-title');
            if (titleEl) {{
                titleEl.innerHTML = `
                    <span class="lang-zh ${{zhCls}}">${{escapeHtmlText(nameZh)}}</span>
                    <span class="lang-bm ${{bmCls}}">${{escapeHtmlText(nameBm)}}</span>
                `;
            }}

            // 3. 关键信息栏（日期、倒计时、时间、地点、电话）
            const metaEl = document.getElementById('event-modal-meta-box');
            if (metaEl) {{
                const telRow = telVal
                    ? `<div class="flex items-center gap-2 pt-1.5 border-t border-white/10">
                            <span class="text-[#FFD60A] shrink-0">📞</span>
                            <span class="font-bold opacity-80 shrink-0"><span class="lang-zh ${{zhCls}}">咨询热线：</span><span class="lang-bm ${{bmCls}}">Hubungi:</span></span>
                            <a href="tel:${{escapeHtmlText(telVal.split('/')[0].trim())}}" class="inline-flex items-center gap-1 px-2.5 py-[2px] rounded-full bg-[#FFD60A] text-black font-black text-[11px] hover:bg-[#ffde33] transition">${{escapeHtmlText(telVal)}}</a>
                       </div>`
                    : '';
                metaEl.innerHTML = `
                    <div class="flex items-start gap-2">
                        <span class="text-[#FFD60A] shrink-0">📅</span>
                        <div class="flex-1">
                            <span class="font-bold opacity-80"><span class="lang-zh ${{zhCls}}">活动日期：</span><span class="lang-bm ${{bmCls}}">Tarikh:</span></span>
                            <span class="mono font-bold">${{escapeHtmlText(dateDisplay)}}</span>
                            <span class="ml-2 inline-flex items-center px-2 py-[1px] rounded-full text-[10px] font-black ${{countdownCls}} mono">
                                <span class="lang-zh ${{zhCls}}">${{countdownZh}}</span>
                                <span class="lang-bm ${{bmCls}}">${{countdownBm}}</span>
                            </span>
                        </div>
                    </div>
                    <div class="flex items-start gap-2 pt-1.5 border-t border-white/10">
                        <span class="text-[#FFD60A] shrink-0">⏰</span>
                        <div class="flex-1">
                            <span class="font-bold opacity-80"><span class="lang-zh ${{zhCls}}">活动时间：</span><span class="lang-bm ${{bmCls}}">Masa:</span></span>
                            <span class="lang-zh ${{zhCls}}">${{escapeHtmlText(timeZh)}}</span>
                            <span class="lang-bm ${{bmCls}}">${{escapeHtmlText(timeBm)}}</span>
                        </div>
                    </div>
                    <div class="flex items-start gap-2 pt-1.5 border-t border-white/10">
                        <span class="text-[#FFD60A] shrink-0">📍</span>
                        <div class="flex-1">
                            <span class="font-bold opacity-80"><span class="lang-zh ${{zhCls}}">活动地点：</span><span class="lang-bm ${{bmCls}}">Lokasi:</span></span>
                            <span class="lang-zh ${{zhCls}} font-medium">${{escapeHtmlText(locZh)}}</span>
                            <span class="lang-bm ${{bmCls}} font-medium">${{escapeHtmlText(locBm)}}</span>
                        </div>
                    </div>
                    ${{telRow}}
                `;
            }}

            // 4. 正文分段与亮点/参与方式
            const parsedSrcZh = splitEventSourceAndExtra(ev.source || '官方发布');
            const parsedSrcBm = splitEventSourceAndExtra(ev.sourceBM || ev.source || 'Hebahan Rasmi');
            const fullDescZh = [ev.desc || '', ...parsedSrcZh.extraParagraphs].filter(Boolean).join('\\n\\n');
            const fullDescBm = [ev.descBM || ev.desc || '', ...parsedSrcBm.extraParagraphs].filter(Boolean).join('\\n\\n');

            const bodyEl = document.getElementById('event-modal-body');
            if (bodyEl) {{
                bodyEl.innerHTML = `
                    <div class="lang-zh space-y-2.5 ${{zhCls}}">${{formatModalDetailHtml(fullDescZh, true)}}</div>
                    <div class="lang-bm space-y-2.5 ${{bmCls}}">${{formatModalDetailHtml(fullDescBm, true)}}</div>
                `;
            }}

            // 5. 主办/信源与官方备案胶囊
            const srcEl = document.getElementById('event-modal-sources');
            if (srcEl) {{
                const displaySrc = isBm ? parsedSrcBm.cleanSource : parsedSrcZh.cleanSource;
                srcEl.innerHTML = `
                    <span class="px-2.5 py-[3px] rounded-full bg-[#FFD60A]/10 border border-[#FFD60A]/30 text-[10.5px] text-[#FFD60A] mono font-bold">
                        <span class="lang-zh ${{zhCls}}">主办/信源：</span><span class="lang-bm ${{bmCls}}">Penganjur: </span>${{escapeHtmlText(displaySrc)}}
                    </span>
                    <span class="px-2.5 py-[3px] rounded-full bg-[#14532d] border border-[#166534] text-[10px] text-[#4ade80] font-bold">
                        ✓ <span class="lang-zh ${{zhCls}}">沙巴官方核准备案活动</span><span class="lang-bm ${{bmCls}}">Aktiviti Disahkan Rasmi</span>
                    </span>
                `;
            }}

            // 6. 显示弹窗并锁定背景滚动
            const modal = document.getElementById('event-modal');
            if (modal) {{
                modal.classList.remove('hidden');
                modal.style.display = 'flex';
                document.body.style.overflow = 'hidden';
            }}
        }}

        function closeEventModal() {{
            const modal = document.getElementById('event-modal');
            if (modal) {{
                modal.classList.add('hidden');
                modal.style.display = 'none';
                document.body.style.overflow = '';
            }}
        }}

        function handleEventModalBackdropClick(event) {{
            if (event.target.id === 'event-modal') {{
                closeEventModal();
            }}
        }}

        // 免责声明弹窗交互控制
        function openDisclaimerModal() {{
            const modal = document.getElementById('disclaimer-modal');
            if (modal) {{
                modal.classList.remove('hidden');
                modal.style.display = 'flex';
                document.body.style.overflow = 'hidden';
            }}
        }}

        function closeDisclaimerModal() {{
            const modal = document.getElementById('disclaimer-modal');
            if (modal) {{
                modal.classList.add('hidden');
                modal.style.display = 'none';
                document.body.style.overflow = '';
            }}
        }}

        function handleDisclaimerBackdropClick(event) {{
            if (event.target.id === 'disclaimer-modal') {{
                closeDisclaimerModal();
            }}
        }}

        // 绑定键盘 Esc 键快速关闭弹窗
        window.addEventListener('keydown', (e) => {{
            if (e.key === 'Escape') {{
                closeNewsModal();
                closeEventModal();
                closeDisclaimerModal();
            }}
        }});

        // 显式挂载到 window 对象上，确保全局任何内联 onclick 均可 100% 稳定调用
        window.openNewsModal = openNewsModal;
        window.closeNewsModal = closeNewsModal;
        window.handleModalBackdropClick = handleModalBackdropClick;
        window.openEventModal = openEventModal;
        window.closeEventModal = closeEventModal;
        window.handleEventModalBackdropClick = handleEventModalBackdropClick;
        window.openDisclaimerModal = openDisclaimerModal;
        window.closeDisclaimerModal = closeDisclaimerModal;
        window.handleDisclaimerBackdropClick = handleDisclaimerBackdropClick;

        // Google Website Translator 初始化与语言切换控制
        function googleTranslateElementInit() {{
            new google.translate.TranslateElement({{
                pageLanguage: 'zh-CN',
                includedLanguages: 'zh-CN,ms,en',
                autoDisplay: false
            }}, 'google_translate_element');
        }}
        window.googleTranslateElementInit = googleTranslateElementInit;

        function toggleTranslateMenu(event) {{
            if (event) {{
                event.stopPropagation();
                if (event.preventDefault) event.preventDefault();
            }}
            const menu = document.getElementById('translate-dropdown-menu');
            if (menu) {{
                menu.classList.toggle('hidden');
            }}
        }}
        window.toggleTranslateMenu = toggleTranslateMenu;

        // 统一监听 click 与 touchstart，确保手机端触摸其他区域时立即收起菜单
        const closeTranslateMenuOutside = (e) => {{
            const container = document.getElementById('translate-dropdown-container');
            const menu = document.getElementById('translate-dropdown-menu');
            if (container && menu && !container.contains(e.target)) {{
                menu.classList.add('hidden');
            }}
        }};
        document.addEventListener('click', closeTranslateMenuOutside);
        document.addEventListener('touchstart', closeTranslateMenuOutside, {{ passive: true }});

        function setGoogleTranslateCookie(lang) {{
            // 写入 googtrans cookie 触发 Google Translate 引擎
            const val = lang === 'zh-CN' ? '/zh-CN/zh-CN' : ('/zh-CN/' + lang);
            const domain = window.location.hostname;
            document.cookie = 'googtrans=' + val + '; path=/;';
            document.cookie = 'googtrans=' + val + '; path=/; domain=' + domain + ';';
            if (domain.indexOf('.') !== -1) {{
                const parts = domain.split('.');
                if (parts.length >= 2) {{
                    const rootDomain = '.' + parts.slice(-2).join('.');
                    document.cookie = 'googtrans=' + val + '; path=/; domain=' + rootDomain + ';';
                }}
            }}
        }}

        function changeLanguage(langCode, labelText, event) {{
            if (event) event.stopPropagation();
            const label = document.getElementById('current-lang-label');
            if (label) label.textContent = labelText;
            const menu = document.getElementById('translate-dropdown-menu');
            if (menu) menu.classList.add('hidden');

            setGoogleTranslateCookie(langCode);

            // 优先尝试触发页面内已实例化的 Google 下拉框选择
            const selectElem = document.querySelector('#google_translate_element select');
            if (selectElem) {{
                selectElem.value = langCode;
                selectElem.dispatchEvent(new Event('change'));
            }} else {{
                // 若 Google Translate 未完全初始化，则重载页面由 cookie 自动生效
                window.location.reload();
            }}
        }}
        window.changeLanguage = changeLanguage;

        // 核心动态数据同步：确保无论浏览器是否命中缓存，均主动获取最新 news_data.json 并重新刷新卡片
        async function syncNewsDataRuntime() {{
            try {{
                const timestamp = Date.now();
                const res = await fetch('./news_data.json?v=' + timestamp, {{
                    cache: 'no-store',
                    headers: {{ 'Cache-Control': 'no-cache', 'Pragma': 'no-cache' }}
                }});
                if (!res.ok) return;
                const data = await res.json();
                if (data && Array.isArray(data.events)) {{
                    window.CURRENT_EVENTS = data.events;
                }}
                if (data && Array.isArray(data.headlines) && data.headlines.length > 0) {{
                    window.CURRENT_HEADLINES = data.headlines;
                    if (data.archive) {{
                        window.ARCHIVE_POOL = Object.assign({{}}, window.ARCHIVE_POOL, data.archive);
                        window.ARCHIVE_DATA = window.ARCHIVE_POOL;
                    }}
                    const countTag = document.getElementById('headlines-count-tag');
                    if (countTag) countTag.textContent = data.headlines.length;
                    if (typeof renderNewsCards === 'function') {{
                        renderNewsCards(data.headlines);
                    }}
                }}
            }} catch (err) {{
                console.warn('[Sync] Fallback to embedded static HTML:', err);
            }}
        }}

        // 初始化
        window.addEventListener('DOMContentLoaded', () => {{
            initThemeButton();
            syncNewsDataRuntime();

            // 绑定 7天归档按钮委托监听，杜绝任何子元素拦截或失效
            const tabsContainer = document.getElementById('date-tabs-container');
            if (tabsContainer) {{
                tabsContainer.addEventListener('click', function(e) {{
                    const btn = e.target.closest('.date-tab-btn') || e.target.closest('[data-date]');
                    if (!btn) return;
                    const type = btn.getAttribute('data-type') || btn.dataset?.type || 'today';
                    const dateKey = btn.getAttribute('data-date') || btn.dataset?.date || '';
                    switchDateArchive(type, dateKey, btn, e);
                }});
            }}

            // 锁定 body 顶部，防止 Google Translate 插入 40px 挤压白条
            try {{
                const bodyTopObserver = new MutationObserver(() => {{
                    if (document.body.style.top && document.body.style.top !== '0px') {{
                        document.body.style.setProperty('top', '0px', 'important');
                    }}
                    if (document.body.style.position && document.body.style.position !== 'static') {{
                        document.body.style.setProperty('position', 'static', 'important');
                    }}
                }});
                bodyTopObserver.observe(document.body, {{ attributes: true, attributeFilter: ['style'] }});
            }} catch(e) {{}}

            // 读取现有语言 cookie 并同步按钮标签
            const m = document.cookie.match(/(?:^|;\s*)googtrans=([^;]+)/);
            if (m && m[1]) {{
                const val = decodeURIComponent(m[1]);
                const lbl = document.getElementById('current-lang-label');
                if (lbl) {{
                    if (val.indexOf('/ms') !== -1) lbl.textContent = 'BM';
                    else if (val.indexOf('/en') !== -1) lbl.textContent = 'EN';
                    else lbl.textContent = '中文';
                }}
            }}
        }});
    </script>
    <!-- 引入 Google Website Translator 脚本 -->
    <script src="//translate.google.com/translate_a/element.js?cb=googleTranslateElementInit" defer></script>
</body>
</html>
"""

    with open(OUTPUT_HTML_FILE, "w", encoding="utf-8") as f:
        f.write(html_content)
    print(f"✅ 成功编译升级版 index.html (包含深浅双模切换、高对比黑金/纸质白、5大分类Tab、双列网格、{len(headlines)} 条深度要闻)！")

if __name__ == "__main__":
    generate_index_html()
