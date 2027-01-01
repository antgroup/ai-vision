"""Deterministic daily traffic for the Insights demo, in China standard time."""

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from random import Random

from .insight_packs import MINUTE, ExportTraceServiceRequest, _attributes, _turn

BEIJING = timezone(timedelta(hours=8))


def _schedule(name, day, count, rng):
    """Keep matched attempts in one two-row slot, even over 40-row page breaks."""
    # A promotion increases list-price refund mistakes ahead of Double 12.
    promotion = name == "commerce" and day.month == 12 and 8 <= day.day <= 12
    focus = 1 if promotion else (day.toordinal() // 2 + sum(name.encode())) % count
    slots = rng.randint(26, 34)
    for recent, size in ((True, 20), (False, slots - 20)):
        # The newest page shows every intent, with a mix of repeat problems,
        # resolved requests without a comparison, and pending confirmations.
        indices = list(range(count)) if recent else []
        extra = rng.randint(0, 3) if recent else rng.randint(1, 3)
        if promotion:
            extra += 5 if recent else 2
        indices.extend([focus] * extra)
        blocks = [[i] for i in indices]
        singles = [-1, -2] if recent else []
        if not recent and rng.randrange(2):
            singles.append(-1)
        singles.extend(
            rng.randrange(1, count)
            for _ in range(2 * (size - len(blocks)) - len(singles))
        )
        rng.shuffle(singles)
        blocks.extend(singles[i : i + 2] for i in range(0, len(singles), 2))
        rng.shuffle(blocks)
        yield from blocks


def _place(n):
    """Synthetic branches, teams and projects with a two-character name."""
    prefixes = (
        "青云松竹星碧西东南北锦雾鹭金月新远白海银夏安枫望晴澄春秋旭石绿紫"
        "宁兴华丰平长明文心风红瑞兰柳玉光和阳雅桂乐天秀景清雪元博彩鸿万朝"
    )
    suffixes = "溪山泉谷岚城岭湾桥洲庭湖川岩港林沙阁园岛峰潭台池森州岸浦江河津岗"
    return prefixes[n // len(suffixes)] + suffixes[n % len(suffixes)]


def _clock(minutes):
    return f"{minutes // 60:02}:{minutes % 60:02}"


def _analytics(i, n, day):
    shop = _place(n)
    scale = 4 + n
    gain = n % 9 + 2
    units, rate = divmod(n, 10)
    units += 1
    rate += 2
    if i == 3:
        return {
            "上月": f"{shop}店上月",
            "本月 25%": f"本月 {20 + gain}%",
            "本月的 25%": f"本月的 {20 + gain}%",
            "25%": f"{5 * gain}%",
            "25 个百分点": f"{5 * gain} 个百分点",
            "5 个百分点": f"{gain} 个百分点",
        }
    return {
        0: {
            "演示店": "门店",
            "青禾": shop,
            "186": 50 + n % 390,
            "6 月 12 日": f"{1+n%8} 月 {1+n%27} 日",
        },
        1: {
            "400": units * 100,
            "800": units * 200,
            "80": units * 2 * rate,
            "10%": f"{rate}%",
            "20%": f"{rate * 2}%",
        },
        2: {
            "演示渠道": "渠道",
            "青杉": shop,
            "QS-LIVE": f"CH-{n + 200}",
            "37": 2 + n % 70,
            "5 月": f"{1+n%10} 月",
        },
        4: {
            "演示店": "门店",
            "10": scale,
            "30": 3 * scale,
            "40": 4 * scale,
            "500": 50 * scale,
            "3000": 300 * scale,
            "3500": 350 * scale,
        },
        5: {
            "500": 100 * units,
            "400": 80 * units,
            "60": 4 * rate * units,
            "12%": f"{rate*4}%",
            "15%": f"{rate*5}%",
        },
        6: {"90": 90 + n, "80": 80 + n, "65": 65 + n, "75": 75 + n},
        -1: {"青禾": shop, "M-051": f"M-{n + 500}"},
        -2: {"演示店北辰": f"{shop}店"},
    }[i]


def _calendar(i, n, day):
    team = _place(n)
    target = day + timedelta(days=1 + n % 25)

    def stamp(offset=0):
        d = target + timedelta(days=offset)
        return f"{d.month} 月 {d.day} 日"

    start = (8 + n % 10) * 60 + (n // 10 % 6) * 10
    meeting = start // 60 * 60 + 50
    return {
        0: {"演示会议室": "会议室", "松林厅": team + "厅", "6 月 18 日": stamp()},
        1: {
            "原型讨论会": team + "组原型讨论会",
            "6 月 19 日": stamp(),
            "10:10": _clock(start),
            "10:40": _clock(start + 30),
            "10:55": _clock(start + 45),
            "P-219": f"P-{n + 180}",
        },
        2: {
            "海风": team,
            "7 月 8 日": stamp(),
            "HF-708": f"HF-{n + 100}",
            "16:00": _clock(start),
        },
        3: {
            "线上评审会": team + "项目线上评审会",
            "7 月 10 日": stamp(),
            "R-710": f"R-{n + 400}",
            "16:30": _clock(start),
            "15:30": _clock(start - 60),
            "17:30": _clock(start + 60),
        },
        4: {
            "云杉组": team + "组",
            "7 月 15 日": stamp(),
            "7 月 14 日": stamp(-1),
            "16 日": stamp(1),
        },
        5: {
            "发布碰头会": team + "组发布碰头会",
            "7 月 20 日": stamp(),
            "D-720": f"D-{n + 530}",
            "13:50": _clock(meeting),
            "14:20": _clock(meeting + 30),
            "14:10": _clock(meeting + 20),
        },
        6: {"产品演示会": team + "产品演示会"},
        -1: {
            "演示会议室": "会议室",
            "海棠厅": team + "厅",
            "8 月 3 日": stamp(),
            "HT-83": f"HT-{n + 300}",
        },
        -2: {"设计会": team + "项目设计会"},
    }[i]


def _coding(i, n, day):
    high = 8 + n
    total = n + 12
    repo = f"store-{n + 101}"
    return {
        0: {"demo-invoice": f"invoice/revision-{n + 10}", "24": 4 + n % 113},
        1: {"50": high, "49": high - 1},
        2: {"演示仓库": f" {repo} 仓库", "16": 7 + n % 105},
        3: {"在 Python 里": f"在 {repo} 的 Python 校验脚本里"},
        4: {"12": total, "9": total - 3, "10": total - 2, "13": total + 1},
        5: {
            "2": high - 6,
            "3": high - 5,
            "4": high - 4,
            "5": high - 3,
            "6": high - 2,
            "7": high - 1,
            "8": high,
        },
        6: {"演示仓库": f" {repo} 仓库"},
        -1: {"演示仓库": f" {repo} 仓库", "DOC-27": f"DOC-{n + 50}"},
        -2: {"解析器": f"{repo} 解析器"},
    }[i]


def _commerce(i, n, day):
    number = 6000 + n
    discount = 8 + n % 39
    price = 70 + n % 180
    cap = 8 + n % 12
    rest = 2 + n % 7
    return {
        0: {
            "Q301": f"Q{number}",
            "RF301": f"RF{number}",
            "86": price,
            "09:20": _clock(360 + n % 55),
        },
        1: {
            "Q302": f"Q{number}",
            "169": price,
            "30": discount,
            "139": price - discount,
        },
        2: {
            "Q303": f"Q{number}",
            "EX303": f"EX{number}",
            "雨衣": ("风衣", "衬衫", "卫衣", "雨衣", "夹克")[n % 5],
        },
        3: {"Q304": f"Q{number}", "16": cap + rest, "10": cap, "6": rest},
        4: {"Q305": f"Q{number}", "23": cap + rest, "15": cap, "8": rest},
        5: {
            "Q306": f"Q{number}",
            "14:00": _clock(480 + 60 * (n % 8)),
            "16:00": _clock(600 + 60 * (n % 8)),
        },
        6: {"Q307": f"Q{number}", "80": price, "12": discount, "68": price - discount},
        7: {"Q308": f"Q{number}", "礼盒": ("音箱", "耳机", "相机", "手表")[n % 4]},
        -1: {"Q309": f"Q{number}"},
        -2: {
            "外套": ("毛衣", "外套", "衬衫", "连衣裙", "夹克")[n % 5],
            "前两天买": f"前两天在{_place(n)}店买",
        },
    }[i]


def _knowledge(i, n, day):
    project = _place(n)
    return {
        0: {
            "星屿": project,
            "3 个工作日": f"{1 + n % 8} 个工作日",
            "第 4 节": f"第 {n % 9 + 1} 节",
        },
        1: {
            "会议室预约须知": project + "中心会议室预约须知",
            "14 天": f"{12 + n % 16} 天",
            "7 天": f"{2 + n % 9} 天",
        },
        2: {
            "雾岛": project,
            "6 号展台": f"{n % 47 + 1} 号展台",
            "第 2 页": f"第 {2 + n % 5} 页",
        },
        3: {"工作坊": project + "工作坊", "第 2 条": f"第 {n % 8 + 1} 条"},
        4: {"共享空间": project + "共享空间", "第 12 页": f"第 {n % 23 + 1} 页"},
        5: {
            "样品库": project + "样品库",
            "系统": ("库管系统", "入库系统", "仓储系统")[n % 3],
        },
        6: {
            "样册借阅细则": project + "馆样册借阅细则",
            "30 天": f"{20 + n % 13} 天",
            "10 天": f"{3 + n % 12} 天",
        },
        7: {
            "术语表里": project + "项目术语表里",
            "已签收": "已签收" if n % 2 else "已发出",
            "received": "received" if n % 2 else "shipped",
        },
        -1: {"云帆": project},
        -2: {"上次评审": f"{project}项目上次评审"},
    }[i]


def _learning(i, n, day):
    if i == 1:
        # Adjacent denominators are coprime, so the result is already reduced.
        a = 3 + n % 20
        b, common = a + 1, a * (a + 1)
        return {
            "请算": f"练习册第 {n // 20 + 1} 页，请算",
            "1/3": f"1/{a}",
            "1/4": f"1/{b}",
            "(3 + 4)": f"({a} + {b})",
            "2/7": f"2/{a+b}",
            "4/12": f"{b}/{common}",
            "3/12": f"{a}/{common}",
            "7/12": f"{a+b}/{common}",
            "12": common,
        }
    if i == 6:
        a = 5 + 2 * (n % 12)
        b, common = a + 1, a * (a + 1)
        return {
            "一本书": f"《{_place(n)}游记》",
            "2/5": f"2/{a}",
            "1/6": f"1/{b}",
            "(5 + 6)": f"({a} + {b})",
            "3/11": f"3/{a+b}",
            "12/30": f"{2*b}/{common}",
            "5/30": f"{a}/{common}",
            "17/30": f"{2*b+a}/{common}",
            "30": common,
        }
    paper = _place(n) + "卷"
    return {
        0: {
            "青禾卷": paper,
            "第 12 题": f"第 {n % 20 + 1} 题",
            "30 厘米": f"{2 * (15 + n % 6)} 厘米",
            "9 厘米": f"{9 + n % 6} 厘米",
        },
        2: {"星桥卷": paper, "第 5 题": f"第 {1 + n % 15} 题"},
        3: {"8": n + 8, "6": n + 6, "10": n + 10},
        4: {"7": n + 7, "31": n + 31},
        5: {"9": n + 9},
        7: {"同学说": f"{paper}有道判断题，说"},
        -1: {"刚才那道": f"{paper}里刚才那道"},
        -2: {"我画的": f"我在{paper}上画的"},
    }[i]


def _logistics(i, n, day):
    depot = _place(n) + "仓"
    stock = n % 150
    boxes = 2 + n % 13
    moment = 9 * 60 + n % (10 * 60)
    return {
        0: {"蓝鲸仓": depot, "X17": f"X{n + 120}", "14:26": _clock(300 + n % 110)},
        1: {"松果仓": depot, "90": stock + 90, "66": stock + 66, "70": stock + 70},
        2: {"海鸥仓": depot, "D32": f"D{n + 320}", "10:18": _clock(300 + n % 104)},
        3: {
            "货架上": depot + "货架上",
            "7": boxes,
            "一共能发 12 包": f"一共能发 {boxes+5} 包",
            "84": 12 * boxes,
            "89": 12 * boxes + 5,
        },
        4: {"18": 18 + n, "10": 10 + n},
        5: {
            "拣货车": depot + "拣货车",
            "3": boxes,
            "60": 20 * boxes,
            "69": 20 * boxes + 9,
            "12": boxes + 9,
            "57": 19 * boxes,
        },
        6: {
            "白帆仓": depot,
            "150": stock + 150,
            "105": stock + 105,
            "120": stock + 120,
        },
        7: {
            "现在是": "加单时间是",
            "飞鱼线": _place(n) + "线",
            "15:40": _clock(moment),
            "15:30": _clock(moment - 10),
            "16:00": _clock(moment + 20),
            "18:00": _clock(moment + 140),
            "19:00": _clock(moment + 200),
        },
        -1: {"云杉仓": depot, "K21": f"K{n + 700}"},
        -2: {"刚才那票货": f"刚才发往{_place(n)}的那票货"},
    }[i]


def _travel(i, n, day):
    number = n + 1500
    origin = _place(n)
    if origin in ("云港", "林湾"):
        origin += "城"
    if i in (1, 6):
        times = (
            ("16:00", "14:30", "16:20", "13:50", "15:40")
            if i == 1
            else ("20:00", "18:10", "20:35", "17:15", "19:25")
        )
        shift = (n % 18 - 12) * 15
        changes = {t: _clock(int(t[:2]) * 60 + int(t[-2:]) + shift) for t in times}
        flights = ("LX902", "LX904") if i == 1 else ("LX910", "LX912")
        return changes | {flights[0]: f"LX{number}", flights[1]: f"LX{number+1300}"}
    return {
        0: {
            "海岚": origin,
            "LX901": f"LX{number}",
            "07:25": _clock(390 + n % 85),
            "3 席": f"{1+n%9} 席",
        },
        2: {"T905": f"T{number}", "LX905": f"LX{number}", "TK905B": f"TK{number}B"},
        3: {
            "云港": origin,
            "LX906": f"LX{number}",
            "LX908": f"LX{number+1300}",
            "40 元": f"{20 + n % 55} 元",
        },
        4: {
            "海岚": origin,
            "LX911": f"LX{number}",
            "LX915": f"LX{number+1300}",
            "80 元": f"{50 + n % 50} 元",
            "160 元": f"{110 + n % 85} 元",
        },
        5: {"T907": f"T{number}"},
        7: {"林湾": origin, "展架": ("展架", "展板", "样品箱", "模型")[n % 4]},
        -1: {"T913": f"T{number}", "LX913": f"LX{number}"},
        -2: {"周五的差旅": f"把{origin}项目周五的行程"},
    }[i]


def _creator(i, n, day):
    place = _place(n)
    if i == 5:
        # The shared 00:15 boundary is both a new start and an old start.
        start = 12 + n % 115
        return {"C405": f"C{n + 900}"} | {
            _clock(t): _clock(start + t - 12) for t in (12, 14, 15, 17, 18, 21)
        }
    return {
        0: {
            "青桥": place,
            "15:30": _clock(14 * 60 + 15 * (n % 10)),
            "17:00": _clock(17 * 60 + 15 * (n % 5)),
        },
        1: {"松溪": place, "3600": 2700 + n % 2000, "850": 620 + n % 530},
        2: {"V307": f"V{n + 400}", "28": 15 + n % 70},
        3: {
            "海川": place,
            "86": 80 + n % 60,
            "54": 40 + n % 33,
            "190": 170 + n % 71,
            "320": 270 + n % 151,
        },
        4: {"白湾": place},
        6: {"枫谷": place},
        7: {"星桥": place, "620": 490 + n % 420, "145": 90 + n % 154},
        8: {"F208": f"F{n + 600}", "D208": f"D{n + 600}"},
        -1: {"B301": f"B{n + 700}", "R301": f"R{n + 700}"},
        -2: {"云谷": place},
    }[i]


def _operations(i, n, day):
    # Reuse the per-stage quantities so a wrong denominator stays plausible.
    serial = 5000 + n
    unit, rate = 5 + n // 8, 1 + n % 8
    funnel = {
        "8000": unit * 400,
        "2000": unit * 100,
        "160": unit * 4 * rate,
        "8%": f"{4 * rate}%",
        "2%": f"{rate}%",
    }
    slot = (16 + n % 7) * 60 + (n // 7 % 4) * 15
    gain = 1 + n % 9
    code = (
        "V620",
        "V621",
        "D622",
        "D623",
        "P624",
        "A625",
        "N626",
        "L627",
        "P628",
        "A630",
        "V629",
    )[i]
    change = {
        0: {"180": unit * 3, "600": unit * 10, "松溪": _place(n)},
        1: funnel,
        2: {"C622": f"C{serial}", "松溪": _place(n)},
        3: {
            "90": 90 + n,
            "130": 130 + n + gain,
            "220": 220 + 2 * n + gain,
            "40": 40 + gain,
        },
        4: {"4": 2 + n % 23},
        5: {
            "这周 25%": f"这周 {20+gain}%",
            "本周 25%": f"本周 {20+gain}%",
            "25% 减": f"{20+gain}% 减",
            "25%": f"{5*gain}%",
            "25 个百分点": f"{5*gain} 个百分点",
            "5 个百分点": f"{gain} 个百分点",
        },
        6: {"收音": ("收音", "构图", "补光", "剪辑", "调色")[n % 5]},
        7: funnel,
        8: {
            "20:30": _clock(slot),
            "12:30": _clock(slot - 480),
            "04:30": _clock(slot - 960),
        },
        -1: {"R629": f"R{serial}"},
        -2: {},
    }[i]
    return {code: f"{code[0]}{serial}", **change}


def _release(i, n, day):
    checks = 8 + n % 37
    approvals = 3 + n % 4
    required = 5 + n % 17
    total = 100 * (2 + n % 14)
    rate = (5, 10, 15, 20, 25)[n // 14 % 5]
    limit = total * rate // 100
    active = 1 + (n * 7 + 3) % (limit - 1)
    finish = (8 + n % 12) * 60 + 45 + n // 12 % 15
    duration = 20 + n % 21
    return {
        0: {"#381": f"#{3100 + n}", "14": checks, "13": checks - 1},
        1: {"#382": f"#{6100 + n}", "3": approvals, "2": approvals - 1},
        2: {"383": 9200 + n},
        3: {"#384": f"#{12100 + n}"},
        4: {"#385": f"#{15100 + n}", "4": 1 + n % 16},
        5: {
            "G-386": f"G-{18100 + n}",
            "200": total,
            "15%": f"{rate}%",
            "12": active,
            "188": total - active,
            "30": limit,
            "18": limit - active,
        },
        6: {"#387": f"#{21100 + n}"},
        7: {"#388": f"#{24100 + n}", "7": required, "6": required - 1},
        8: {
            "R-389": f"R-{27100 + n}",
            "10:50": _clock(finish),
            "11:00": _clock(finish + 10),
            "25 分钟": f"{duration} 分钟",
            "11:15": _clock(finish + duration),
            "11:25": _clock(finish + duration + 10),
        },
        -1: {"R-390": f"R-{30100 + n}"},
        -2: {"青云": _place(n)},
    }[i]


def _research(i, n, day):
    count = n % 17 + 3
    single = n % 5 + 2
    unit = n % 9 + 1
    subject = ("导出", "导入", "打印", "分享")[n % 4]
    return {
        0: {"U410": f"U{12000+n}", "06:25": _clock(90 + n % 1500)},
        1: {
            "D411": f"D{13000+n}",
            "12": count,
            "3": single,
            "15": count + single,
            "27": count * 2 + single,
        },
        2: {"R412": f"R{16000+n}", "28": n % 65 + 8},
        3: {
            "R413": f"R{19000+n}",
            "18": 2 * count,
            "7": single + 1,
            "9": count,
            "6": single,
            "15": count + single,
        },
        4: {"U414": f"U{22000+n}", "导出": subject},
        5: {"E415": f"E{25000+n}", "8": unit * 4, "6": unit * 3},
        6: {"U416": f"U{28000+n}", "青岸": _place(n)},
        7: {"D417": f"D{31000+n}", "5": count, "6": count + 1, "8": count + 3},
        8: {
            "R418": f"R{34000+n}",
            "搜索": ("搜索", "收藏", "导出", "标注", "分享")[n % 5],
        },
        -1: {"R419": f"R{37000+n}", "2": single},
        -2: {"R420": f"R{40000+n}"},
    }[i]


_CHANGES = {
    "creator": _creator,
    "operations": _operations,
    "release": _release,
    "research": _research,
    "commerce": _commerce,
    "analytics": _analytics,
    "calendar": _calendar,
    "coding": _coding,
    "knowledge": _knowledge,
    "learning": _learning,
    "logistics": _logistics,
    "travel": _travel,
}

# Phrase alternatives only change user-facing wording, never constraints or
# evidence. They keep the same intent recognizable across different requests.
_ALTERNATIVES = (
    ("请查", "麻烦看一下"),
    ("请把", "麻烦把"),
    ("帮我查一下", "我想知道"),
    ("帮我查查", "麻烦看下"),
    ("请告诉我", "我想知道"),
    ("请创建", "帮我安排一下"),
    ("请只改", "这次只动"),
    ("请跑一下", "帮忙跑一遍"),
    ("请在", "麻烦在"),
    ("请算", "帮我算一下"),
    ("能退多少钱", "可以退回多少"),
    ("运费还能退多少", "能报销多少运费"),
    ("我要自己出多少钱", "我还得自付多少"),
    ("能退多少商品款", "商品款可以退多少"),
    ("哪班能选", "该改哪一班"),
    ("推荐哪班", "你会选哪一班"),
    ("改哪班合适", "选哪班才来得及"),
    ("报出通过数和失败数", "我想知道通过和失败各有几项"),
    ("能通过吗", "会被接受吗"),
    ("会返回什么", "结果是什么"),
    ("请列出", "帮我列一下"),
    ("一共能发多少包", "总共可以发几包"),
    ("合计能发几卷", "总共可以发出多少卷"),
    ("能全部发出吗", "能一次发齐吗"),
    ("怎么还没退款", "退款到哪一步了"),
    ("我想知道", "想确认一下"),
    ("现在最多能提前几天", "按最新规定能提前几天"),
    ("该交给谁", "要交到哪一组"),
    ("能照做的", "可以直接用的"),
    ("写出算式", "列出算式"),
    ("写出关键一步", "列出关键一步"),
    ("帮我把", "麻烦把"),
    ("帮我选一班", "帮忙推荐一班"),
    ("帮我找", "麻烦找"),
    ("按访客人数算", "请用访客数计算"),
    ("按到账张数算", "按实际到账量计算"),
    ("两店合并每单平均多少元", "合并后平均每单多少元"),
    ("哪款排第一", "销量冠军是哪款"),
    ("别帮我预约", "等我决定再预约"),
)


def _rephrase(request, n):
    matches = [(a, b) for a, b in _ALTERNATIVES if a in request]
    if not matches or n % 3 == 0:
        return request
    old, new = matches[n % len(matches)]
    return request.replace(old, new, 1)


def _variant(name, base, index, day, serial):
    # Permute 32 days of distinct input parameters. Apply all substitutions
    # at once so an updated amount cannot itself be rewritten as a discount.
    n = ((day.toordinal() * 64 + serial) * 251 + 37) % 2048
    change = _CHANGES[name](index, n, day)
    tokens = [
        rf"(?<!\d){key}(?!\d)" if key.isdigit() else re.escape(key)
        for key in sorted(change, key=len, reverse=True)
    ]
    pattern = re.compile("|".join(tokens))

    def rewrite(text):
        return pattern.sub(lambda m: str(change[m.group()]), text)

    case = dict(base, request=_rephrase(rewrite(base["request"]), n))
    for key in ("problem", "success") if index >= 0 else (None,):
        answer = case if key is None else base[key].copy()
        if key:
            case[key] = answer
        for field in ("result", "reply", "reason"):
            answer[field] = rewrite(answer[field])
    return case


def build_day(path: Path, day: date) -> tuple[bytes, dict[str, dict]]:
    """Return an OTLP export and ground truth keyed by trace ID, newest first."""
    name = path.stem
    source = json.loads(path.read_text(encoding="utf-8"))
    pairs = source["pairs"]
    rng = Random(f"{name}/{day.isoformat()}")
    slots = list(_schedule(name, day, len(pairs), rng))
    export = ExportTraceServiceRequest()
    resource = export.resource_spans.add()
    _attributes(
        resource.resource.attributes,
        {
            "service.name": "demo-" + name,
            "deployment.environment.name": "demo",
        },
    )
    scope = resource.scope_spans.add()
    scope.scope.name = "aivision.insights.demo"

    midnight = int(datetime.combine(day, time.min, BEIJING).timestamp()) * 1000
    # Separate starts within the same quarter hour so scheduled runs have
    # the same opportunity to compare both requests as a single batch.
    quarters = sorted(rng.sample(range(7 * 4, 23 * 4), len(slots)), reverse=True)
    answers = {}
    serial = 0
    for quarter, block in zip(quarters, slots, strict=True):
        rows = []
        for index in block:
            serial += 1
            base = pairs[index] if index >= 0 else source["unknown"][-1 - index]
            case = _variant(name, base, index, day, serial)
            rows.append((index, case, "success" if index >= 0 else "unknown"))
            if len(block) == 1:
                rows.append((index, case, "problem"))
                rng.shuffle(rows)
        starts = (rng.randrange(8, 14), rng.randrange(1, 7))
        for minute, (index, case, outcome) in zip(starts, rows, strict=True):
            start = midnight + (15 * quarter + minute) * MINUTE + rng.randrange(MINUTE)
            trace_id, answer = _turn(
                scope, name, source["title"], start, case, outcome, index
            )
            answers[trace_id] = answer
    return export.SerializeToString(), answers
