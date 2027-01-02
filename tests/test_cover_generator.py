#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
单元测试：杂志风封面动态合成引擎与本地底图库校验 (tests/test_cover_generator.py)
"""

import os
import sys
import unittest
from pathlib import Path
from PIL import Image

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from pipeline.cover_generator import (
    CoverGenerator,
    generate_covers_for_headlines,
    get_best_font_path,
    load_font,
    clean_old_covers,
    create_bottom_gradient_mask,
    BG_POOL_DIR,
    COVERS_DIR
)

class TestCoverGenerator(unittest.TestCase):
    def setUp(self):
        self.generator = CoverGenerator()

    def test_01_bg_pool_categories_and_dimensions(self):
        """测试 4 个分类底图库完备性与 1200x675 统一分辨率"""
        self.assertTrue(BG_POOL_DIR.exists(), "assets/bg_pool 目录不存在")
        categories = ["sabah", "national", "sports", "general"]
        total_images = 0

        for cat in categories:
            cat_dir = BG_POOL_DIR / cat
            self.assertTrue(cat_dir.exists(), f"分类目录 assets/bg_pool/{cat} 不存在")
            images = list(cat_dir.glob("*.jpg"))
            self.assertGreater(len(images), 0, f"分类 {cat} 底图库为空")
            total_images += len(images)

            # 抽样检查首张图片尺寸
            sample = images[0]
            with Image.open(sample) as img:
                self.assertEqual(img.size, (1200, 675), f"{sample.name} 尺寸不为 1200x675")
                self.assertEqual(img.mode, "RGB", f"{sample.name} 色彩模式不为 RGB")

        self.assertEqual(total_images, 75, f"底图库总数应为 75: {total_images}")

    def test_02_font_loading_and_chinese_support(self):
        """测试中文字体成功加载且能正确测量中文字符"""
        font_path = get_best_font_path()
        print(f"\n[*] 当前测试环境加载的中文字体: {font_path}")
        font = load_font(32)
        self.assertIsNotNone(font)
        # 测试中文字符绘制尺寸不为 0
        bbox = font.getbbox("西门看看网 · 每日晨报")
        width = bbox[2] - bbox[0]
        height = bbox[3] - bbox[1]
        self.assertGreater(width, 100, "中文字符测量宽度异常")
        self.assertGreater(height, 10, "中文字符测量高度异常")

    def test_03_smart_category_matching(self):
        """测试全局高优先级语义关键词优先匹配（跨全部 4 个子文件夹检索）"""
        gen = CoverGenerator()

        # 1. 暴雨/季候风：即便被归类为 national，仍跨文件夹精准命中 general/ 的 rainstorm 底图
        bg_storm = gen.select_background("national", "东海岸与沙巴东部季候风潮影响减弱，气象局提醒仍需警惕暴雨")
        self.assertTrue(
            "rainstorm" in bg_storm.name.lower() or "rescue_boat" in bg_storm.name.lower(),
            f"季候风/暴雨新闻未跨文件夹匹配到暴雨底图: {bg_storm.name}"
        )

        # 2. 雨林/观鸟/犀鸟：即便被归类为 general，仍跨文件夹精准命中 sabah/ 的犀鸟或雨林底图
        bg_forest = gen.select_background("general", "热带雨林生态保育论坛闭幕，野生犀鸟与鸟类保护成热点")
        self.assertTrue(
            "hornbill" in bg_forest.name.lower() or "rainforest" in bg_forest.name.lower(),
            f"雨林/观鸟新闻未跨文件夹匹配到雨林/犀鸟底图: {bg_forest.name}"
        )

        # 3. 泛婆大道/修路工程：跨文件夹匹配到 engineers_overlooking_highway
        bg_highway = gen.select_background("national", "泛婆大道第三期修路工程如期推进，大桥建设顺利")
        self.assertTrue(
            "highway" in bg_highway.name.lower(),
            f"泛婆大道修路新闻未跨文件夹匹配到公路工程底图: {bg_highway.name}"
        )

        # 4. 法庭/上诉案：即便被归类为 sabah，仍跨文件夹匹配到 national/ 的天秤/法槌底图
        bg_court = gen.select_background("sabah", "联邦法院审理沙巴40%净税收权益上诉案定判决日")
        self.assertTrue(
            "scales" in bg_court.name.lower() or "gavel" in bg_court.name.lower(),
            f"法庭新闻未跨文件夹匹配到司法天秤底图: {bg_court.name}"
        )

        # 5. 羽球运动匹配
        bg_badminton = gen.select_background("sports", "李梓嘉出战熊本羽球公开赛跳杀得分")
        self.assertTrue(
            "badminton" in bg_badminton.name.lower() or "athlete" in bg_badminton.name.lower(),
            f"羽球新闻未匹配到羽球/运动员底图: {bg_badminton.name}"
        )

        # 6. 足球运动匹配
        bg_soccer = gen.select_background("sports", "Sabah FC 备战主场赛事足球门票热销")
        self.assertTrue(
            "soccer" in bg_soccer.name.lower(),
            f"足球新闻未匹配到足球底图: {bg_soccer.name}"
        )

        # 7. 新增高优先级语义规则测试：治安与刑事警务
        bg_police = gen.select_background("national", "警方跨州追捕刺伤案嫌犯，取缔非法窝点并依法扣查")
        self.assertTrue(
            "investigators" in bg_police.name.lower(),
            f"治安警务新闻未匹配到刑侦调查底图: {bg_police.name}"
        )

        # 8. 新增高优先级语义规则测试：陆路交通与事故
        bg_traffic = gen.select_background("sabah", "陆路交通局JPJ突击长巴车祸隐患与路障联合排查")
        self.assertTrue(
            any(pat in bg_traffic.name.lower() for pat in ["officers_inspecting_bus", "taxis", "image_20261109_205524", "image_20261109_205602", "image_20261109_205757"]),
            f"交通事故新闻未匹配到陆路交通底图: {bg_traffic.name}"
        )

        # 9. 新增高优先级语义规则测试：水电公用设施
        bg_utility = gen.select_background("national", "沙巴水务局JANS与SESB调度水压通报断水制水停电抢修")
        self.assertTrue(
            any(pat in bg_utility.name.lower() for pat in ["utility_workers", "power_towers", "power_transmission", "image_20261109_210654", "image_20261109_210740"]),
            f"水电公用设施新闻未匹配到电力水务底图: {bg_utility.name}"
        )

        # 10. 8组全新高优先级语义规则测试：
        # 10.1 经贸签约与商业合作 -> Handshake_in_corporate_boardroom
        bg_biz = gen.select_background("national", "马中商会举办商业合作论坛并签署投资备忘录MOU协议")
        self.assertTrue(
            "handshake_in_corporate_boardroom" in bg_biz.name.lower(),
            f"经贸签约合作新闻未匹配到商业握手底图: {bg_biz.name}"
        )

        # 10.2 选举投票与选情 -> Ballots_cast_in_ballot_box / Casting_ballot_in_civic_hall
        bg_vote = gen.select_background("sabah", "马六甲州选投票开票，选委会公布最终胜选席位")
        self.assertTrue(
            "ballots_cast" in bg_vote.name.lower() or "casting_ballot" in bg_vote.name.lower(),
            f"选举投票选情新闻未匹配到投票底图: {bg_vote.name}"
        )

        # 10.3 海上搜救与海事执法 -> Maritime_patrol_boat / Patrol_boat_scanning
        bg_sea = gen.select_background("general", "沙巴海警与海事局在有关海域展开渔船失踪搜救行动")
        self.assertTrue(
            "maritime_patrol_boat" in bg_sea.name.lower() or "patrol_boat_scanning" in bg_sea.name.lower(),
            f"海上搜救执法新闻未匹配到海事巡逻艇底图: {bg_sea.name}"
        )

        # 10.4 民生福利与社区家庭 -> Family_in_community_park
        bg_family = gen.select_background("national", "政府发放家庭主妇民生津贴与社区弱势群体援助金")
        self.assertTrue(
            "family_in_community_park" in bg_family.name.lower(),
            f"民生福利社区家庭新闻未匹配到公园家庭底图: {bg_family.name}"
        )

        # 10.5 医疗卫生与医院 -> Medical_staff_reviewing_digital
        bg_medical = gen.select_background("sabah", "卫生部调派专科医生支援公立医院，提升骨痛热症病患诊治")
        self.assertTrue(
            "medical_staff_reviewing_digital" in bg_medical.name.lower(),
            f"医疗卫生医院新闻未匹配到医护数字巡诊底图: {bg_medical.name}"
        )

        # 10.6 学校教育与校园 -> Students_raising_hands_in_classroom
        bg_edu = gen.select_background("national", "教育部拨发华校与独中校舍修缮专款，教师与学生迎来新学期")
        self.assertTrue(
            "students_raising_hands_in_classroom" in bg_edu.name.lower(),
            f"学校教育校园新闻未匹配到课堂举手学生底图: {bg_edu.name}"
        )

        # 10.7 油棕种植与农业 -> Oil_palm_plantation / Sabah_oil_palm_plantation
        bg_palm = gen.select_background("national", "原产业部拓展棕油出口市场，沙巴油棕种植农业迎来利好")
        self.assertTrue(
            "oil_palm_plantation" in bg_palm.name.lower(),
            f"油棕种植农业新闻未匹配到油棕园底图: {bg_palm.name}"
        )

        # 10.8 机场航空与旅游 -> Airplane_taxiing
        bg_air = gen.select_background("sabah", "亚庇国际机场开通全新直飞航班航线，搭客大厦客机起降频繁")
        self.assertTrue(
            "airplane_taxiing" in bg_air.name.lower(),
            f"机场航空旅游新闻未匹配到机场飞机滑行底图: {bg_air.name}"
        )

        # 10.9 足球运动细分隔离测试 (U16/关岛/亚少杯大胜 -> 必须匹配足球绿茵场底图，绝非羽球)
        bg_u16 = gen.select_background("sports", "大马U16队10比0大胜关岛，保留晋级亚少杯决赛圈希望")
        self.assertTrue(
            "soccer" in bg_u16.name.lower() or "football" in bg_u16.name.lower(),
            f"足球U16大胜新闻未匹配到足球底图: {bg_u16.name}"
        )

        # 10.10 歌唱比赛与文化舞台测试 (歌唱赛/比赛/选拔/评审 -> 必须匹配舞台文化底图，绝非机场跑道)
        bg_stage = gen.select_background("sabah", "沙巴客家青年会歌唱赛山打根选拔，公布评审阵容")
        self.assertTrue(
            any(pat in bg_stage.name.lower() for pat in ["singing", "stage", "musical", "concert"]),
            f"歌唱比赛新闻未匹配到舞台演出底图: {bg_stage.name}"
        )

        # 10.11 政务会议与官方商讨测试 (开会/商讨/州议员 -> 必须匹配政务会议圆桌底图，绝非路边查大巴)
        bg_meeting = gen.select_background("sabah", "山打根陆路交通局与伊罗普拉州议员开会，商讨地方交通事务")
        self.assertTrue(
            any(pat in bg_meeting.name.lower() for pat in ["meeting", "assembly", "roundtable", "council"]),
            f"政务开会新闻未匹配到官方会议底图: {bg_meeting.name}"
        )

        # 10.12 巴刹集市与民生小贩测试 (金凤市场提升工程/小贩 -> 必须匹配巴刹集市底图，绝非泛婆公路工程)
        bg_market = gen.select_background("sabah", "金凤市场提升工程引关注，小贩盼工程安排更透明")
        self.assertTrue(
            any(pat in bg_market.name.lower() for pat in ["market", "pasar"]),
            f"巴刹小贩市场新闻未匹配到巴刹集市底图: {bg_market.name}"
        )

        # 10.13 金融股市大盘测试 (马股收低/投资者 -> 必须匹配金融图表或经济行政中心，绝非菜市场巴刹)
        bg_stock = gen.select_background("general", "马股收低，市场情绪谨慎，投资者观望外围走势")
        self.assertTrue(
            any(pat in bg_stock.name.lower() for pat in ["stock", "financial", "administrative_center", "golden_scales", "handshake"]),
            f"股市新闻未匹配到金融经济底图: {bg_stock.name}"
        )
        self.assertFalse(
            "pasar" in bg_stock.name.lower() or "lanterns" in bg_stock.name.lower(),
            f"股市新闻绝不能误匹配为巴刹市集底图: {bg_stock.name}"
        )

        # 11. 回退测试：未命中全局关键词时，回退至板块对应目录抽取
        gen_fallback = CoverGenerator()
        bg_fallback_sports = gen_fallback.select_background("sports", "某项没有任何预设关键词的普通活动通报")
        self.assertEqual(bg_fallback_sports.parent.name, "sports", f"回退抽取板块错误: {bg_fallback_sports}")

    def test_04_same_day_collision_prevention(self):
        """测试同日 14 条新闻绝不重复使用相同底图（零撞图）"""
        mock_headlines = [
            {"category": "sabah", "title": "山打根扫荡行动扣留71人"},
            {"category": "sabah", "title": "金凤市集周末关闭消毒"},
            {"category": "sabah", "title": "沙巴水警海上巡逻拦截走私船"},
            {"category": "sabah", "title": "神山雨林步道发现珍稀野生动物"},
            {"category": "sabah", "title": "州政府行政中心召开防灾会议"},
            {"category": "national", "title": "国会辩论财政预算案"},
            {"category": "national", "title": "反贪会提控涉嫌贪腐高官上诉案"},
            {"category": "national", "title": "东海岸季候风潮影响减弱"},
            {"category": "national", "title": "新机场航线扩建推动区域经济"},
            {"category": "sports", "title": "李梓嘉熊本大师赛止步入选赛"},
            {"category": "sports", "title": "Sabah FC 迎战吉打主场球迷呐喊"},
            {"category": "sports", "title": "大马百米飞人短跑健儿夺冠"},
            {"category": "general", "title": "警方发布电信网络诈骗防范预警"},
            {"category": "general", "title": "暴雨导致多地电力变电站抢修"},
        ]

        gen = CoverGenerator()
        matched_files = []
        for h in mock_headlines:
            bg = gen.select_background(h["category"], h["title"])
            matched_files.append(bg.name)

        unique_count = len(set(matched_files))
        self.assertEqual(unique_count, len(mock_headlines), f"存在重复底图！总数 {len(mock_headlines)}，唯一数 {unique_count}")

    def test_05_cover_generation_layout_and_gradient(self):
        """测试杂志风封面实际生成：尺寸、渐变分布与文件完整性"""
        gen = CoverGenerator()
        test_title = "山打根与兰瑙同步扫荡行动，71名涉案人员被依法扣留调查"
        cover_rel = gen.generate_cover(
            category="sabah",
            title=test_title,
            detail="警方依法突击检查",
            date_str="2026.11.12 · MYT",
            article_id="unit_test_01"
        )

        cover_path = BASE_DIR / cover_rel.lstrip("./")
        try:
            self.assertTrue(cover_path.exists(), f"生成的封面文件不存在: {cover_path}")

            with Image.open(cover_path) as img:
                self.assertEqual(img.size, (1200, 675))
                self.assertEqual(img.mode, "RGB")
        finally:
            if cover_path.exists():
                cover_path.unlink()

        # 检查渐变遮罩矩阵：上半部分透明（0），下半部分渐增至 225
        gradient = create_bottom_gradient_mask(1200, 675, (10, 25, 47))
        # 50% 处 y = 337 应为完全透明 (alpha == 0)
        p_top = gradient.getpixel((600, 330))
        self.assertEqual(p_top[3], 0, "画面上半部分渐变层未保持 100% 透明")
        # 底部 y = 674 应达到深海蓝且 alpha == 225
        p_bottom = gradient.getpixel((600, 674))
        self.assertEqual(p_bottom[3], 225, "画面底部渐变层透明度未达到 225")

    def test_06_clean_old_covers(self):
        """测试 7 天旧封面自动清理逻辑"""
        COVERS_DIR.mkdir(parents=True, exist_ok=True)
        dummy_old = COVERS_DIR / "cover_dummy_old_test.jpg"
        dummy_old.write_bytes(b"dummy")
        # 修改文件时间为 10 天前
        past_ts = (Path(__file__).stat().st_mtime) - (10 * 86400)
        os.utime(dummy_old, (past_ts, past_ts))

        cleaned = clean_old_covers(days=7)
        self.assertGreaterEqual(cleaned, 1)
        self.assertFalse(dummy_old.exists(), "超过 7 天的旧封面未被清理")

    def test_07_elephant_wildlife_matching(self):
        """测试野象新闻正确匹配婆罗洲雨林/生态底图且徽章正确"""
        from pipeline.cover_generator import determine_cover_badge
        bg = self.generator.select_background("sabah", "大象的存在引发沙巴特鲁皮德区的安全担忧")
        self.assertTrue(any(k in bg.name.lower() for k in ["rainforest", "hornbill", "borneo"]), f"野象新闻未匹配生态底图: {bg.name}")
        badge = determine_cover_badge("sabah", "大象的存在引发沙巴特鲁皮德区的安全担忧")
        self.assertEqual(badge, "沙巴 · 特鲁必")

    def test_08_strict_topic_guardrails_and_20270102_regression(self):
        """回归验证 2027-01-02 错配痛点：讣告禁舞台、涨潮桥面禁会议室、快铁禁盾牌、电费禁野餐、政策禁医护与投票箱"""
        from pipeline.cover_generator import determine_cover_badge

        gen = CoverGenerator()

        # 1. 讣告正文含“国际舞台”：绝不能配舞台演唱会，应配雨林/庄重自然意象
        bg_obit = gen.select_background(
            "sabah",
            "沙巴林业先驱 Sam Mannan 逝世，享年 69 岁",
            "赞扬他推动沙巴可持续森林管理和保育，把沙巴推向国际舞台。"
        )
        self.assertNotIn("stage", bg_obit.name.lower())
        self.assertNotIn("singing", bg_obit.name.lower())
        self.assertTrue(
            any(k in bg_obit.name.lower() for k in ["rainforest", "borneo", "governmental", "administrative"]),
            f"讣告底图不够庄重: {bg_obit.name}"
        )

        # 2. 甘榜 Sim-Sim 桥面涨潮（标题含“议员促”）：绝不能配政务会议室，应配水上屋/涨潮/洪水
        bg_tide = gen.select_background(
            "sabah",
            "甘榜 Sim-Sim 桥面受高潮威胁，议员促尽快检查",
            "甘榜 Sim-Sim 多座桥桥面出现下沉，涨潮时被海水淹没。"
        )
        self.assertNotIn("meeting", bg_tide.name.lower())
        self.assertNotIn("roundtable", bg_tide.name.lower())
        self.assertTrue(
            any(k in bg_tide.name.lower() for k in ["image_20261109_210226", "image_20261109_210247", "rainstorm"]),
            f"涨潮桥面未匹配水村/涨潮/洪水底图: {bg_tide.name}"
        )

        # 3. KLIA Ekspres 票价调高：绝不能配金色数字盾牌，应配列车/机场快铁
        bg_rail = gen.select_background(
            "general",
            "KLIA Ekspres 票价调高，1 月 1 日起单程 RM55 涨至 RM65",
            "KLIA Ekspres 从 KL Sentral 至 KLIA 的单程票价调高。"
        )
        self.assertNotIn("digital_shield", bg_rail.name.lower())
        self.assertIn("train_and_airplane", bg_rail.name.lower(), f"快铁新闻未匹配列车底图: {bg_rail.name}")

        # 4. 电费燃料调整（标题含“家庭用户”）：绝不能配家庭野餐，应配电网电塔
        bg_elec = gen.select_background(
            "general",
            "电费燃料调整机制分四档，1 月家庭用户每度 3.24 仙",
            "半岛从 2027 年 1 月 1 日起改用四档电费燃料调整率，沙巴居民以 SESB 公布为准。"
        )
        self.assertNotIn("family", bg_elec.name.lower())
        self.assertTrue(
            any(k in bg_elec.name.lower() for k in ["power_transmission", "power_towers", "utility_workers"]),
            f"电费新闻未匹配电力电网底图: {bg_elec.name}"
        )

        # 5. 全国 10 项新措施长报道（正文提及雪兰莪与卫生部）：绝不能配医院医生或投票箱，徽章应为“全国要闻”
        long_policy_detail = (
            "以下 10 项已逐项核实。\n"
            "3. MyNIISe QR 通关扩大至雪兰莪 Port Klang。\n"
            "4. 卫生部禁售瓶装电子烟补充液。\n"
            "8. MediAsas 基本医疗保险计划。"
        )
        bg_policy = gen.select_background(
            "national",
            "特别报道：2027 年大马 10 项新措施上线，逐项核实",
            long_policy_detail
        )
        self.assertNotIn("medical_staff", bg_policy.name.lower())
        self.assertNotIn("ballot", bg_policy.name.lower())
        self.assertTrue(
            any(k in bg_policy.name.lower() for k in ["governmental_pillars", "administrative_center", "stock_market", "handshake"]),
            f"国家新措施未匹配政务/政策建筑底图: {bg_policy.name}"
        )
        self.assertEqual(
            determine_cover_badge("national", "特别报道：2027 年大马 10 项新措施上线，逐项核实", long_policy_detail),
            "全国要闻"
        )

        # 6. 开学援助金：应优先匹配校园教室学生
        bg_school = gen.select_background(
            "general",
            "2027 年开学援助金增至 RM200，1 月 10 日起发放",
            "家长可留意学校和教育部后续公布的领取安排。"
        )
        self.assertIn("students_raising_hands", bg_school.name.lower())

        # 7. 未命中任何主题规则时的兜底：绝不能按字母序落入投票箱、数字盾牌或演唱会舞台
        gen_fb = CoverGenerator()
        bg_generic_nat = gen_fb.select_background("national", "某项尚未分类的全国常规通告", "")
        self.assertFalse(
            any(bad in bg_generic_nat.name.lower() for bad in ["ballot", "stage_singing", "digital_shield", "medical_staff"]),
            f"全国中性兜底误落入强特征图: {bg_generic_nat.name}"
        )
        bg_generic_gen = gen_fb.select_background("general", "某项尚未分类的综合常规简讯", "")
        self.assertFalse(
            any(bad in bg_generic_gen.name.lower() for bad in ["ballot", "stage_singing", "digital_shield", "medical_staff"]),
            f"综合中性兜底误落入强特征图: {bg_generic_gen.name}"
        )

if __name__ == "__main__":
    unittest.main()
