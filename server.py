#!/usr/bin/env python3
"""金博士工地 Dr. Jin's Construction Site.

A gloriously tacky construction-site agent for Fly.io Hack-mas:
力工 (build) / 拆除 (demolish) / 钻眼 (drill) zones full of real tools.
Zero dependencies: Python 3 standard library only.
Runs anywhere, including a Fly.io Sprite:  python3 server.py
Env: PORT (default 8080), GITHUB_TOKEN (optional, for private repos / rate limits)
"""
import datetime
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import time
from functools import lru_cache
from collections import Counter
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DATA_FILE = ROOT / "messages.json"
PORT = int(os.environ.get("PORT", "8080"))

# 金博士工地三大工种：力工盖楼 / 拆除清理 / 钻眼定位
SKILLS = {
    "ligong": {"name": "力工", "desc": "写新代码，搬砖盖楼", "emoji": "🧱"},
    "chaichu": {"name": "拆除", "desc": "删代码/重构，拆旧墙", "emoji": "🔨"},
    "zuanyan": {"name": "钻眼", "desc": "查 bug/定位问题，钻墙打眼", "emoji": "🕳️"},
}

CLASSIFY_RULES = [
    ("zuanyan", ["bug", "fix", "error", "crash", "broken", "fail", "regression",
                 "报错", "崩溃", "坏了", "异常", "修复", "定位", "闪退"]),
    ("chaichu", ["refactor", "remove", "delete", "cleanup", "clean up", "deprecat",
                 "重构", "删除", "删掉", "清理", "拆", "瘦身", "废弃", "去掉"]),
    ("ligong", ["feature", "add", "implement", "new", "support", "enhancement",
                "新增", "添加", "实现", "做一个", "开发", "功能", "支持", "加个"]),
]


def classify(text, labels=None):
    hay = (text or "").lower()
    label_names = " ".join(labels or []).lower()
    for skill, words in CLASSIFY_RULES:
        if any(w in label_names for w in words):
            return skill
    for skill, words in CLASSIFY_RULES:
        if any(w in hay for w in words):
            return skill
    return "ligong"


def load_messages():
    try:
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_messages(messages):
    try:
        DATA_FILE.write_text(json.dumps(messages, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    except Exception:
        pass  # read-only fs: keep serving from memory


MESSAGES = load_messages()

# 每日安全生产语录：按日期轮换
DAILY_QUOTES = [
    "安全第一，质量为本；代码可以土，态度不能土。",
    "进入施工现场，必须佩戴安全帽；进入生产环境，必须先看日志。",
    "墙再厚，也怕钻眼的人有耐心。",
    "删代码之前，先想想这面墙承不承重。",
    "力工的砖，一块一块垒；程序的楼，一行一行盖。",
    "bug 藏得再深，也躲不过钻眼的光。",
    "拆除不是破坏，是给新楼腾地方。",
    "高空作业系安全带，线上发布留回滚路。",
    "今天的土，是明天的地基。",
    "重构如拆墙，先支好承重，再下锤子。",
    "写代码和盖房一样，地基歪了全楼晃。",
    "工地留言墙，是金博士的荣誉墙。",
    "三兄弟一条心，黄土变成金。",
    "部署一次过，是工地上的最高荣誉。",
]


def daily_quote(day=None):
    day = day or datetime.date.today()
    return DAILY_QUOTES[day.toordinal() % len(DAILY_QUOTES)]


def add_message(name, text):
    msg = {
        "id": "MSG-" + str(int(time.time() * 1000) % 1000000),
        "name": (name or "热心群众").strip()[:30] or "热心群众",
        "text": text.strip()[:500],
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    MESSAGES.append(msg)
    save_messages(MESSAGES)
    return msg


# Sprites connector 网关：首次调用时发现并缓存（connection_id 会变，不硬编码）
_GATEWAY_CACHE = {"url": None, "checked": False}


def _find_gateway_url():
    """Ask sprite-env for the connected GitHub connector's gateway base URL.

    Returns None outside a Sprite / when no connector is connected, so local
    development falls back to api.github.com. The gateway attaches the
    credential itself; we must NOT send an Authorization header to it."""
    if _GATEWAY_CACHE["checked"]:
        return _GATEWAY_CACHE["url"]
    _GATEWAY_CACHE["checked"] = True
    exe = shutil.which("sprite-env")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "connectors", "find", "github"],
                             capture_output=True, text=True, timeout=10)
        data = json.loads(out.stdout or "{}")
    except Exception:
        return None
    # Tolerate nesting: top-level or under a "connector"/"match" object.
    candidates = [data]
    for key in ("connector", "result", "data"):
        if isinstance(data.get(key), dict):
            candidates.append(data[key])
    for cand in candidates:
        url = cand.get("gateway_base_url") or cand.get("gateway_url")
        if url and cand.get("match", "connected") == "connected":
            _GATEWAY_CACHE["url"] = url.rstrip("/")
            return _GATEWAY_CACHE["url"]
    return None


def github_issues(repo):
    """Fetch open issues for the 金博士的 GitHub 工地 section.

    Auth priority: GITHUB_TOKEN env > Sprites GitHub connector gateway
    (key stays off the Sprite, gateway attaches it) > anonymous direct."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
        raise ValueError("仓库格式不对，要 owner/repo 这种，比如 octocat/Hello-World")
    token = os.environ.get("GITHUB_TOKEN")
    gateway = None if token else _find_gateway_url()
    base = gateway or "https://api.github.com"
    url = f"{base}/repos/{repo}/issues?state=open&per_page=30"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "jinboshi-homepage",
    })
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=15) as resp:
        items = json.loads(resp.read().decode("utf-8"))
    issues = []
    for it in items:
        if "pull_request" in it:
            continue
        labels = [l.get("name", "") for l in it.get("labels", [])]
        text = it.get("title", "") + " " + (it.get("body") or "")[:500]
        skill = SKILLS[classify(text, labels)]
        issues.append({
            "number": it["number"],
            "title": it.get("title", ""),
            "author": (it.get("user") or {}).get("login", ""),
            "url": it.get("html_url"),
            "labels": labels,
            "skill": skill["name"],
            "emoji": skill["emoji"],
        })
    return issues


def chat_reply(text, name=""):
    """金博士工地广播员 agent：规则回复，但真干活——查仓库真调 GitHub，留言真上墙。"""
    t = (text or "").strip()
    low = t.lower()
    if not t:
        return {"reply": "📢 工地广播：老板您倒是说话呀，牌子举半天了。试试「你好」「查仓库 octocat/Hello-World」「留言 金博士真土」「抽奖」。"}

    # 1) 留言指令：真写入留言板
    m = re.match(r"(?:帮我)?留言[:：\s]*(.+)", t, re.S)
    if m:
        msg = add_message(name, m.group(1))
        return {"reply": f"📢 工地广播：贴上了！📌 「{msg['text']}」已经上墙，编号 {msg['id']}，风吹不掉。往下翻留言板就能看见。",
                "action": "message", "message": msg}

    # 2) 查仓库指令：真调用 GitHub 接口并统计技能标签
    m = re.search(r"(?:查仓库|查一下|看看仓库|github|仓库)[:：\s]*([\w.-]+/[\w.-]+)", t, re.I) \
        or re.fullmatch(r"([\w.-]+/[\w.-]+)", t)
    if m:
        repo = m.group(1)
        try:
            issues = github_issues(repo)
        except urllib.error.HTTPError as e:
            hint = ("没带 token 被限流了，配上 GitHub connector 就通" if e.code == 403
                    else "仓库不存在或是私有的")
            return {"reply": f"📢 工地广播：钻眼钻到铁板了：GitHub 说 HTTP {e.code}（{hint}）。换个仓库试试？", "action": "github_error"}
        except Exception as e:
            return {"reply": f"没看成：{e}", "action": "github_error"}
        stats = Counter(i["skill"] for i in issues)
        stat_text = "、".join(f"{SKILLS[k]['emoji']}{s} {stats.get(s, 0)} 个"
                              for k, s in (("ligong", "力工"), ("chaichu", "拆除"), ("zuanyan", "钻眼")))
        top = "；".join(f"#{i['number']} {i['title']}" for i in issues[:3]) or "工地清净，一个 issue 都没有"
        return {"reply": f"🏗️ {repo} 工地巡查完毕：共 {len(issues)} 个 open issue（{stat_text}）。"
                         f"头几个是：{top}。细节去钻眼区「工地巡查」看，标签都给您贴好了。",
                "action": "github", "repo": repo, "count": len(issues),
                "stats": dict(stats), "issues": issues[:5]}

    # 3) 抽奖：让前端转大转盘
    if any(w in t for w in ("抽奖", "转盘", "抽签", "大转盘")):
        return {"reply": "📢 工地广播：🎡 好嘞！工地大转盘给您转起来了——奖品全是金博士亲手准备的，童叟无欺（就是有点土）。",
                "action": "spin"}

    # 4) 关键词土味回复
    rules = [
        (("你好", "您好", "hello", "hi", "在吗"), "📢 工地广播：哎！老板好！金博士在岗，安全帽戴着呢。工地三大区：🧱力工盖楼、🔨拆除清理、🕳️钻眼定位，工具都真能用。也能让我「查仓库 owner/repo」、替您「留言 xxx」，或者来把「抽奖」。"),
        (("力工",), "🧱 力工区在工地东边：代码模板生成、字数统计、UUID/密码生成、大小写转换，全是盖楼的活儿。想看哪个仓库需要力工？说「查仓库 owner/repo」。"),
        (("拆除", "重构", "删代码"), "🔨 拆除区在工地西边：文本去重去空行、JSON 格式化/压缩、URL 编解码，拆墙不塌房，清运包干净。删之前先想想这面墙承不承重，这是金博士的规矩。"),
        (("钻眼", "bug", "报错", "崩溃"), "🕳️ 钻眼区在工地北边：正则测试、时间戳转换、IP/UA 查看，还有工地巡查查 GitHub issue。把仓库名给我（「查仓库 owner/repo」），我一个个钻出来。"),
        (("github", "仓库", "issue"), "🐙 查仓库这么说：「查仓库 octocat/Hello-World」，我真去 GitHub 工地巡查，还给每个 issue 贴力工/拆除/钻眼标签。"),
        (("留言",), "🧾 留言这么说：「留言 金博士主页真土」，我当场给您贴到留言板墙上，带编号。"),
        (("语录", "名言", "金句"), f"📢 今日安全生产语录：「{daily_quote()}」明天换一句，天天不重样。"),
        (("闫老三",), "🧢 闫老三是我大哥，迷彩服，沉稳可靠。点一点他的照片，他有话说。"),
        (("小眼镜",), "🕶️ 小眼镜银发墨镜，笑容灿烂，气氛组组长。点他照片试试，他话多。"),
        (("金博士", "你是谁", "介绍"), "🪧 本人金博士，博士自封，住在 Fly.io Sprite 工地里，是个土得掉渣的工地 agent。三大工种：力工盖楼、拆除清理、钻眼定位。"),
        (("秘密", "彩蛋", "隐藏"), "🤫 嘘……主页里藏着彩蛋。键盘敲 jinboshi，或者连点我的大标题五下。别告诉别人。"),
        (("奖", "比赛", "hack", "土"), "🏆 咱冲的是 Fly.io Hack-mas 最土毛衣奖，评最土 agent：界面、设计、概念。土是咱的招牌，但活儿得真干——三大工种区全是真工具，查仓库、贴留言、转转盘，样样落实。"),
        (("谢谢", "感谢"), "🙏 不客气！群众的肯定就是金博士的锦旗。留个言再走呗：「留言 ……」"),
        (("再见", "拜拜", "走了"), "👋 慢走！牌子我还举着，随时回来。祝您代码无 bug，部署一次过！"),
        (("帮助", "功能", "能干", "help", "干啥", "做什么"), "📋 工地广播：本工地能干的活——🧱力工区生成模板/UUID/密码，🔨拆除区清理文本/JSON，🕳️钻眼区测正则/转时间戳/巡查 GitHub。喊我「查仓库 owner/repo」「留言 xxx」「抽奖」也行。工地里还藏着彩蛋，嘿嘿。"),
    ]
    for words, reply in rules:
        if any(w in low for w in words):
            return {"reply": reply}

    fallbacks = [
        "这话金博士得琢磨琢磨……要不先来把抽奖？说「抽奖」就行。",
        "听懂了一半。我的本事写在牌子上：力工、拆除、钻眼。试试「查仓库 octocat/Hello-World」。",
        "嗯，有道理。要不给留言板留一句？「留言 」后面跟上您的话，我给您贴墙上。",
        f"先送您一句今日语录：「{daily_quote()}」想查仓库、留言、抽奖，尽管吩咐。",
    ]
    idx = int(hashlib.md5(t.encode("utf-8")).hexdigest(), 16) % len(fallbacks)
    return {"reply": fallbacks[idx]}


# ================= 工地算命摊：规则引擎，确定性生成 =================
STEMS = "甲乙丙丁戊己庚辛壬癸"
BRANCHES = "子丑寅卯辰巳午未申酉戌亥"
ZODIAC = ["鼠", "牛", "虎", "兔", "龙", "蛇", "马", "羊", "猴", "鸡", "狗", "猪"]
STEM_ELEMENT = ["木", "木", "火", "火", "土", "土", "金", "金", "水", "水"]
BRANCH_ELEMENT = ["水", "土", "木", "木", "土", "火", "火", "土", "金", "金", "土", "水"]
ELEMENTS = ["金", "木", "水", "火", "土"]
ELEMENT_ADVICE = {
    "金": "缺金：多戴金属工具，扳手不离手，财运靠手艺硬碰硬。",
    "木": "缺木：多亲近脚手架与绿植，事业要像爬架一样节节高。",
    "水": "缺水：多喝水少熬夜，遇事绕一绕，财如活水自然来。",
    "火": "缺火：穿件红工装提提气，贵人多在热闹处，忌冷场。",
    "土": "缺土：脚踏实地多搬砖，置业安家最旺你，忌漂泊投机。",
}

SIGNS = [
    ("塔吊高悬", "上上签", ["塔吊高悬照四方", "钢索稳吊万斤梁", "贵人站在塔顶上", "一吊千金入仓房"], "事业如塔吊起重，稳中有升，有贵人提携。", "宜：接大活、签合同", "忌：贪快赶工"),
    ("地基深厚", "上签", ["地基深厚土层实", "三尺夯土一尺金", "莫嫌起楼速度慢", "楼高全靠根基深"], "根基扎实，慢工出细活，后福绵长。", "宜：打基础、学手艺", "忌：拔苗助长"),
    ("砖码成墙", "上签", ["青砖一块垒成墙", "水泥砂浆配得当", "日积月累成大厦", "小钱攒出大仓房"], "积少成多，财运靠攒不靠赌。", "宜：储蓄、定投", "忌：冲动消费"),
    ("脚手架稳", "中签", ["脚手架上风正紧", "安全带要系得勤", "一步一稳莫探身", "平安下架是福分"], "行事谨慎，步步为营，平安即福。", "宜：检查、复盘", "忌：冒险冒进"),
    ("钻眼见光", "上上签", ["钻头下去火花溅", "厚墙之中见洞天", "难题钻透心自亮", "bug 藏处现真颜"], "难题迎刃而解，钻研有成。", "宜：查 bug、攻坚", "忌：半途而废"),
    ("拆除旧墙", "中签", ["旧墙拆除尘土扬", "拆出空地好盖房", "旧的不去新不来", "断舍离处见阳光"], "适合清理旧账旧物，腾出新空间。", "宜：断舍离、重构", "忌：恋旧拖延"),
    ("水泥未干", "下签", ["水泥未干莫踩踏", "脚印留在新墙下", "心急吃不了热豆腐", "等它凝固再出发"], "时机未到，耐心等待，急则生乱。", "宜：等待、准备", "忌：仓促决定"),
    ("安全帽亮", "上签", ["安全帽上太阳光", "工地行走心不慌", "防护做足福自至", "平安二字值千金"], "有惊无险，防护到位则万事顺。", "宜：备份、保险", "忌：心存侥幸"),
    ("混凝土车", "中签", ["搅拌车来轰隆响", "一车混凝土到场", "浇筑之前查模板", "查漏补缺防跑浆"], "资源到位，但需查漏补缺防纰漏。", "宜：核对清单", "忌：粗心大意"),
    ("钢筋如林", "上签", ["钢筋密布如森林", "绑扎牢固力千钧", "团队同心其利断金", "一人难成大工程"], "团队运势旺，合作共赢。", "宜：组队、合作", "忌：单打独斗"),
    ("夜班灯火", "中签", ["夜班工地灯火明", "加班赶工到三更", "辛苦换来进度快", "莫忘休息保眼睛"], "勤能补拙，但注意身体。", "宜：赶进度", "忌：熬夜透支"),
    ("竣工验收", "上上签", ["竣工验收红横幅", "甲方点头笑呵呵", "尾款到账心欢喜", "庆功宴上举金杯"], "功成名就，收获在即。", "宜：交付、收款", "忌：得意忘形"),
    ("雨天停工", "下签", ["乌云压顶雨将至", "工地停工盖篷布", "天公不作美时节", "养精蓄锐待晴空"], "外部环境不利，宜守不宜攻。", "宜：休整、学习", "忌：强行推进"),
    ("测量放线", "上签", ["经纬仪下定乾坤", "放线精准楼不偏", "方向对了路自顺", "规划先行事半功"], "规划清晰，方向正确。", "宜：做计划、定目标", "忌：盲目开工"),
    ("电焊火花", "中签", ["电焊火花亮如星", "焊缝牢固连人心", "感情之事要火候", "太急烫手太慢凉"], "感情/合作需掌握火候。", "宜：沟通、表白", "忌：冷战"),
    ("挖机轰鸣", "上签", ["挖机轰鸣土翻飞", "一铲下去见宝贝", "深挖之处有财源", "坚持挖掘莫停歇"], "深耕有回报，财源在坚持处。", "宜：深耕主业", "忌：频繁跳槽"),
    ("模板支设", "中签", ["模板支设方方正", "浇筑成型不走样", "规矩立好事好办", "先定标准再施工"], "立规矩、定标准则事顺。", "宜：定流程", "忌：随心所欲"),
    ("高空作业", "下签", ["高空作业风声紧", "脚下悬空心发沉", "安全绳要检查好", "量力而行莫逞能"], "风险偏高，量力而行。", "宜：降风险", "忌：逞能冒险"),
    ("开工大吉", "上上签", ["鞭炮齐鸣开工日", "红绸剪断好兆头", "新项目来新气象", "开门红里财运来"], "新开始大吉，宜启动新项目。", "宜：开工、创业", "忌：犹豫不决"),
    ("工棚夜话", "中签", ["工棚夜话茶正香", "兄弟闲聊解愁肠", "心事说出来就轻", "贵人就在身边藏"], "倾诉解忧，贵人在身边。", "宜：聚会、倾诉", "忌：独自闷着"),
    ("水平尺平", "上签", ["水平尺上气泡平", "做人做事要公正", "不偏不倚福自来", "口碑就是金招牌"], "公正处事，口碑生财。", "宜：公平交易", "忌：占小便宜"),
    ("沙子水泥", "中签", ["沙子水泥水来拌", "配比对了强度高", "生活也要讲配比", "工作休息两不误"], "平衡生活与工作。", "宜：劳逸结合", "忌：极端偏科"),
    ("封顶大吉", "上上签", ["最后一层混凝土", "封顶大吉鞭炮响", "多年辛苦终有报", "登高望远心舒畅"], "阶段性大成，登高望远。", "宜：庆祝、规划下一步", "忌：停滞不前"),
    ("临水临电", "下签", ["临水临电要小心", "绝缘手套戴手上", "小事不慎酿大祸", "检查一遍再开工"], "细节风险，务必检查。", "宜：排查隐患", "忌：麻痹大意"),
    # —— 新增 12 签（25-36）：工地风续签 ——
    ("塔吊司机", "上签", ["高高在上眼界宽", "一吊一放有分寸", "大事小事拿得起", "放得下时福自来"], "拿得起放得下，眼界开阔，宜做决策。", "宜：拍板、调度", "忌：优柔寡断"),
    ("食堂开饭", "上上签", ["食堂大姐勺子抖", "今日肉多饭管够", "吃饱喝足有力气", "好运跟着饭香走"], "衣食无忧，贵人管饭，福气在日常。", "宜：请客、聚餐", "忌：空腹决策"),
    ("工棚漏雨", "下签", ["半夜工棚滴答响", "脸盆接水排成行", "小漏不补成大患", "趁早修补莫商量"], "小问题别拖，拖久成大患，宜早修。", "宜：修补、止损", "忌：拖延"),
    ("钢筋工绑扎", "中签", ["扎丝一绕一圈圈", "钢筋骨架渐成型", "看不见的功夫处", "决定大楼站得稳"], "幕后功夫决定成败，默默积累终被看见。", "宜：练内功", "忌：只重表面"),
    ("监理点头", "上签", ["监理拿着图纸看", "眉头舒展点点头", "验收一关顺利过", "尾款路上不发愁"], "审核顺利，贵人点头，宜提交申请。", "宜：申报、验收", "忌：材料造假"),
    ("挖到古墓", "中签", ["一铲下去碰硬物", "挖出前朝旧砖瓦", "停工上报是正道", "意外之财莫乱拿"], "有意外发现，但来路要正，忌贪横财。", "宜：上报、核实", "忌：贪小便宜"),
    ("混凝土养护", "中签", ["浇完混凝土盖草帘", "洒水养护七七天", "强度慢慢涨上来", "急不得来慢工甜"], "事情需要养护期，耐心等待强度上来。", "宜：等待、复盘", "忌：提前拆模"),
    ("电工接线", "上签", ["红线蓝线分得清", "零线火线不打架", "接通一刻灯全亮", "思路通了事好办"], "思路理顺，关键连接一通全通。", "宜：沟通、联调", "忌：带电作业"),
    ("材料进场", "上上签", ["钢筋水泥排队进", "材料堆场堆成山", "弹药充足好打仗", "大干一场在眼前"], "资源充足，宜大干一场，抓住窗口期。", "宜：启动、扩产", "忌：囤积浪费"),
    ("安全检查", "下签", ["检查组来突击查", "灭火器过期啦", "平时不烧香拜佛", "临时抱脚要挨罚"], "平时疏于防范，宜自查自纠。", "宜：自查、整改", "忌：应付检查"),
    ("封顶宴席", "上签", ["封顶鞭炮震天响", "工友围坐吃大席", "一年辛苦有回报", "明年再盖更高楼"], "收获与庆祝之时，宜犒赏团队。", "宜：庆功、发奖", "忌：独吞功劳"),
    ("农民工讨薪", "中签", ["工钱拖欠心发慌", "合同条文要记清", "证据留好理直气壮", "该是你的跑不掉"], "该争取的要争取，留好证据，理直气壮。", "宜：维权、留证", "忌：忍气吞声"),
]


def _seed(*parts):
    return int(hashlib.md5("|".join(str(p) for p in parts).encode("utf-8")).hexdigest(), 16)


def _pick(seq, seed, salt=0):
    return seq[(seed + salt * 7919) % len(seq)]


# ---- 八字排盘（算准版）----
# 节气近似日期（"节"定月柱）：(月,日,节名,该节起的月支序号)
JIEQI = [(1, 6, "小寒", 1), (2, 4, "立春", 2), (3, 6, "惊蛰", 3), (4, 5, "清明", 4),
         (5, 6, "立夏", 5), (6, 6, "芒种", 6), (7, 7, "小暑", 7), (8, 8, "立秋", 8),
         (9, 8, "白露", 9), (10, 8, "寒露", 10), (11, 7, "立冬", 11), (12, 7, "大雪", 0)]
# 地支藏干：本气/中气/余气，权重 1.0/0.5/0.3
HIDDEN_STEMS = {
    "子": ["癸"], "丑": ["己", "癸", "辛"], "寅": ["甲", "丙", "戊"], "卯": ["乙"],
    "辰": ["戊", "乙", "癸"], "巳": ["丙", "戊", "庚"], "午": ["丁", "己"],
    "未": ["己", "丁", "乙"], "申": ["庚", "壬", "戊"], "酉": ["辛"],
    "戌": ["戊", "辛", "丁"], "亥": ["壬", "甲"],
}
HIDDEN_WEIGHTS = [1.0, 0.5, 0.3]
GEN_ORDER = ["木", "火", "土", "金", "水"]  # 相生顺序
TEN_GOD_COMMENT = {
    "比肩": "比肩坐镇：自立自强，工友同心，忌单打独斗分利不均。",
    "劫财": "劫财临门：敢拼敢抢，合伙要立字据，钱财进出留痕。",
    "食神": "食神生财：手艺变现，口福不错，食堂大姐都偏爱你。",
    "伤官": "伤官泄秀：聪明外露，适合钻眼攻坚，忌顶撞监理。",
    "偏财": "偏财透出：活钱路子多，适合接私活，忌投机梭哈。",
    "正财": "正财稳坐：工资细水长流，攒钱盖房最踏实。",
    "七杀": "七杀攻身：压力大责任重，扛过去就是塔吊司机。",
    "正官": "正官临命：守规矩得贵人，适合走正规晋升路。",
    "偏印": "偏印护身：偏门学问有缘，夜班读书偷偷变强。",
    "正印": "正印相生：长辈贵人扶持，证书文凭是你的安全帽。",
    "日主": "日主本尊：这就是你本人，整座楼的承重墙。",
}


def _jieqi_dates(year):
    """某年全部 12 个"节"的近似日期：[(date, 节名, 月支序号)]"""
    return [(datetime.date(year, m, d), name, br) for m, d, name, br in JIEQI]


def _month_branch(d):
    """按节气定月支；返回 (月支序号, 当前节名, 当前节日期, 下一节日期)"""
    cands = _jieqi_dates(d.year - 1) + _jieqi_dates(d.year) + _jieqi_dates(d.year + 1)
    cur = max((c for c in cands if c[0] <= d), key=lambda c: c[0])
    nxt = min((c for c in cands if c[0] > d), key=lambda c: c[0])
    return cur[2], cur[1], cur[0], nxt[0]


def _day_ganzhi_idx(d):
    """干支纪日：锚点 1949-10-01 = 甲子日（核对：2000-01-01 戊午、1900-01-01 甲戌、2024-01-01 甲子）"""
    return (d - datetime.date(1949, 10, 1)).days % 60


def _ten_god(day_stem_idx, other_stem_idx):
    """以日干为我，算他干十神。"""
    me, other = STEM_ELEMENT[day_stem_idx], STEM_ELEMENT[other_stem_idx]
    same_yy = (day_stem_idx % 2) == (other_stem_idx % 2)
    diff = (GEN_ORDER.index(other) - GEN_ORDER.index(me)) % 5
    # diff: 0同我 1我生 2我克 3克我 4生我
    table = [("比肩", "劫财"), ("食神", "伤官"), ("偏财", "正财"),
             ("七杀", "正官"), ("偏印", "正印")]
    return table[diff][0 if same_yy else 1]


def fortune_birth(year, month, day, hour=12, name="", gender="male"):
    try:
        d = datetime.date(int(year), int(month), int(day))
    except Exception:
        return {"error": "生辰不对，检查一下年月日，工地算命也讲科学。"}
    try:
        hour = max(0, min(23, int(hour)))
    except Exception:
        hour = 12
    gender = "female" if str(gender).lower() in ("female", "f", "女") else "male"

    # 年柱：以立春（约 2/4）为界；生肖同此界
    gz_year = d.year - 1 if d < datetime.date(d.year, 2, 4) else d.year
    y_stem, y_branch = (gz_year - 4) % 10, (gz_year - 4) % 12

    # 月柱：节气定月支 + 五虎遁（甲己丙作首，乙庚戊为头，丙辛庚寅起，丁壬壬寅流，戊癸甲寅求）
    m_branch, jie_name, jie_date, next_jie = _month_branch(d)
    yin_stem = ((y_stem % 5) * 2 + 2) % 10           # 寅月天干
    m_stem = (yin_stem + (m_branch - 2) % 12) % 10

    # 日柱：干支纪日公式（锚点 1949-10-01 甲子）
    day_idx = _day_ganzhi_idx(d)
    d_stem, d_branch = day_idx % 10, day_idx % 12

    # 时柱：五鼠遁（甲己还加甲，乙庚丙作初，丙辛戊起头，丁壬庚子居，戊癸壬子起）
    # 23:00-23:59 为晚子时：时支取子、日柱不换（不按次日），按当日日干遁时干。
    h_branch = ((hour + 1) // 2) % 12
    h_stem = ((d_stem % 5) * 2 + h_branch) % 10

    raw = [("年柱", y_stem, y_branch), ("月柱", m_stem, m_branch),
           ("日柱", d_stem, d_branch), ("时柱", h_stem, h_branch)]
    pillars, ten_gods = [], []
    counts = {e: 0.0 for e in ELEMENTS}
    for label, s, b in raw:
        stem, branch = STEMS[s], BRANCHES[b]
        hidden = [{"stem": hs, "element": STEM_ELEMENT[STEMS.index(hs)],
                   "weight": HIDDEN_WEIGHTS[i]}
                  for i, hs in enumerate(HIDDEN_STEMS[branch])]
        counts[STEM_ELEMENT[s]] += 1.0
        for h in hidden:
            counts[h["element"]] += h["weight"]
        god = "日主" if label == "日柱" else _ten_god(d_stem, s)
        pillars.append({
            "label": label, "value": stem + branch,
            "stem": stem, "branch": branch,
            "stem_element": STEM_ELEMENT[s], "branch_element": BRANCH_ELEMENT[b],
            "hidden": hidden, "ten_god": god,
        })
        ten_gods.append({"pillar": label, "stem": stem, "ten_god": god,
                         "comment": TEN_GOD_COMMENT[god]})
    elements = {e: round(counts[e], 1) for e in ELEMENTS}
    missing = [e for e in ELEMENTS if elements[e] == 0]
    weakest = min(ELEMENTS, key=lambda e: elements[e])

    # 大运：阳年男/阴年女顺排，反之逆排；起运岁数≈到相邻节气天数/3
    yang_year = (y_stem % 2 == 0)
    forward = yang_year == (gender == "male")
    if forward:
        gap_days = (next_jie - d).days
    else:
        gap_days = (d - jie_date).days
    start_age = round(gap_days / 3, 1)
    month_idx60 = next(i for i in range(60) if i % 10 == m_stem and i % 12 == m_branch)
    steps = []
    for i in range(8):
        idx = (month_idx60 + (i + 1) * (1 if forward else -1)) % 60
        age_from = start_age + i * 10
        steps.append({
            "age": f"{age_from:g}-{age_from + 10:g}岁",
            "ganzhi": STEMS[idx % 10] + BRANCHES[idx % 12],
            "stem": STEMS[idx % 10], "branch": BRANCHES[idx % 12],
            "element": STEM_ELEMENT[idx % 10],
        })
    dayun = {"gender": gender, "direction": "顺排" if forward else "逆排",
             "start_age": start_age, "steps": steps}

    seed = _seed(d.isoformat(), hour, name)
    patterns = ["塔吊命格：天生带起重机，适合扛大梁，贵人多在高处。",
                "地基命格：根基深厚，大器晚成，越老越值钱。",
                "钻眼命格：专钻难题，别人绕墙你打洞，技术吃饭。",
                "拆除命格：破旧立新，适合重构人生，越拆越旺。",
                "力工命格：实干兴邦，一砖一瓦垒出自己的楼。",
                "脚手架命格：善于借力登高，团队里不可或缺。"]
    careers = ["适合力工线：事业财运靠实干，搬砖也能搬出金砖。",
               "适合拆除线：先拆旧局再立新局，断舍离是你的财运开关。",
               "适合钻眼线：看透人心与 bug，靠洞察力吃饭。"]
    day_master = {"stem": STEMS[d_stem], "element": STEM_ELEMENT[d_stem],
                  "yin_yang": "阳" if d_stem % 2 == 0 else "阴"}
    return {
        "name": name or "有缘人", "birth": d.isoformat(), "hour": hour,
        "gender": gender,
        "zodiac": ZODIAC[y_branch], "ganzhi_year": pillars[0]["value"] + "年",
        "pillars": pillars,
        "elements": elements,
        "missing": missing or ["五行俱全"],
        "advice": ELEMENT_ADVICE[weakest] if missing else
                  f"五行俱全，最弱是{weakest}（{elements[weakest]}），工地全能工种，啥活都能接，{weakest}再补一补更稳。",
        "pattern": _pick(patterns, seed), "career": _pick(careers, seed, 1),
        "lucky": {"color": _pick(["安全帽黄", "工装蓝", "砖红", "荧光绿", "水泥灰"], seed, 2),
                  "number": seed % 9 + 1,
                  "direction": _pick(["正东（塔吊方向）", "正南（大门方向）", "正西（材料堆场）", "正北（工棚方向）"], seed, 3)},
        "brothers": [
            {"who": "🧢 闫老三", "say": _pick(["这命稳，我看行。", "根基不错，别飘。", "大哥把话放这：踏实干，错不了。"], seed, 4)},
            {"who": "🪧 金博士", "say": _pick(["牌子我都举好了，你这命适合跟我干。", "力工拆除钻眼，你占一样就发。", "命是地基，楼还得自己盖。"], seed, 5)},
            {"who": "🕶️ 小眼镜", "say": _pick(["哈哈这命格有意思，请我喝汽水我细说。", "墨镜一戴，谁都不爱，你这运气挡不住。", "笑一个，好运自然来！"], seed, 6)},
        ],
        "ten_gods": ten_gods,
        "dayun": dayun,
        "day_master": day_master,
        "note": "排盘按立春分年、节气分月（节气用近似日期，临界日可能差一天）、"
                "干支纪日公式（锚点 1949-10-01 甲子）、五虎遁/五鼠遁；"
                "23 点后为晚子时，时支取子、日柱不换。五行含地支藏干加权（本气1.0/中气0.5/余气0.3）。"
                "图一乐，真决策还得靠自己搬砖。",
    }


def draw_sign(seed_text=""):
    seed = _seed(seed_text, datetime.date.today().isoformat(), time.time() // 1) if not seed_text else _seed(seed_text)
    idx = seed % len(SIGNS)
    title, level, poem, explain, yi, ji = SIGNS[idx]
    return {"number": idx + 1, "title": title, "level": level, "poem": poem,
            "explain": explain, "yi": yi, "ji": ji}


def daily_fortune(name=""):
    today = datetime.date.today()
    seed = _seed(name or "有缘人", today.isoformat())
    yi_pool = ["搬砖", "签合同", "查 bug", "表白", "储蓄", "组队", "学习", "交付", "清理旧物", "请客"]
    ji_pool = ["熬夜", "冲动消费", "逞能", "借钱", "赶工", "吵架", "跳槽", "投机"]
    yi = [yi_pool[(seed + i * 3) % len(yi_pool)] for i in range(3)]
    ji = [ji_pool[(seed // 7 + i * 5) % len(ji_pool)] for i in range(2)]
    return {"name": name or "有缘人", "date": today.isoformat(),
            "score": 60 + seed % 41, "yi": list(dict.fromkeys(yi)), "ji": list(dict.fromkeys(ji)),
            "lucky_color": _pick(["安全帽黄", "工装蓝", "砖红", "荧光绿", "品红"], seed, 1),
            "lucky_number": seed % 9 + 1,
            "lucky_job": _pick(["🧱 力工", "🔨 拆除", "🕳️ 钻眼"], seed, 2),
            "quote": daily_quote(today)}


ASK_RULES = [
    (("钱", "财", "赚", "工资", "生意"), "财运线（力工看财）：财在实干处，今年宜攒不宜赌，大单在后头。"),
    (("工作", "事业", "跳槽", "升职", "项目"), "事业线（力工看事业）：地基已稳，适合接大活；跳槽看准塔吊再跳。"),
    (("感情", "恋爱", "结婚", "对象", "喜欢"), "感情线（钻眼看人心）：对方心思钻得透，主动一点，电焊火花正旺。"),
    (("bug", "代码", "报错", "程序"), "钻眼线：bug 藏在你最自信的那面墙里，先看日志再下钻。"),
    (("考试", "学习", "考研", "成绩"), "学业线：地基命，刷题如搬砖，量变到质变就在最近。"),
    (("健康", "身体", "生病"), "健康线（拆除犯冲）：拆掉熬夜这个旧墙，安全帽戴好，平安是福。"),
    (("房子", "买房", "装修"), "置业线：土命旺宅，看房看地基与采光，合同逐字钻眼。"),
]


def ask_fortune(question, name=""):
    q = (question or "").strip()
    if not q:
        return {"error": "先把问题说出来，签筒才知道往哪摇。"}
    seed = _seed(q, name, datetime.date.today().isoformat())
    answer = "综合线：此事如工地施工，先放线规划，再稳步推进，忌心急。"
    for words, text in ASK_RULES:
        if any(w in q for w in words):
            answer = text
            break
    sign = draw_sign(q + (name or "") + datetime.date.today().isoformat())
    return {"question": q, "answer": answer, "sign": sign,
            "brothers": [
                {"who": "🧢 闫老三", "say": _pick(["稳住，能赢。", "别慌，先把地基看清。"], seed)},
                {"who": "🪧 金博士", "say": _pick(["牌子举好了，这事我看行。", "力工拆除钻眼，总有一招治它。"], seed, 1)},
                {"who": "🕶️ 小眼镜", "say": _pick(["哈哈，笑一个，运气就来了。", "墨镜后面，我看得明明白白。"], seed, 2)},
            ]}


# ================= 农历（天文近似：朔 + 冬至定月） =================
# 朔：Meeus《天文算法》第49章低精度公式；太阳黄经：第25章低精度。
# 定月规则：冬至所在月为十一月；两冬至间13个月时，第一个无中气的月为闰月。
# 已验证春节：2000-02-05、2024-02-10、2025-01-29、2026-02-17 均为正月初一。

def _jd_to_cst_date(jd):
    """儒略日(TT≈UTC) -> 北京时间日期"""
    unix_days = jd - 2440587.5 + 8 / 24
    return datetime.date.fromordinal(math.floor(unix_days) + 719163)


def _new_moon_jd(k):
    """第 k 个朔（k=0 对应 2000-01-06 朔）的儒略日"""
    T = k / 1236.85
    jde = (2451550.09766 + 29.530588861 * k + 0.00015437 * T * T
           - 0.000000150 * T ** 3 + 0.00000000073 * T ** 4)
    E = 1 - 0.002516 * T - 0.0000074 * T * T
    M = math.radians((2.5534 + 29.10535670 * k - 0.0000014 * T * T
                      - 0.00000011 * T ** 3) % 360)
    Mp = math.radians((201.5643 + 385.81693528 * k + 0.0107582 * T * T
                       + 0.00001238 * T ** 3 - 0.000000058 * T ** 4) % 360)
    F = math.radians((160.7108 + 390.67050284 * k - 0.0016118 * T * T
                      - 0.00000227 * T ** 3 + 0.000000011 * T ** 4) % 360)
    Om = math.radians((124.7746 - 1.56375588 * k + 0.0020672 * T * T
                       + 0.00000215 * T ** 3) % 360)
    s, c = math.sin, math.cos
    corr = (-0.40720 * s(Mp) + 0.17241 * E * s(M) + 0.01608 * s(2 * Mp)
            + 0.01039 * s(2 * F) + 0.00739 * E * s(Mp - M)
            - 0.00514 * E * s(Mp + M) + 0.00208 * E * E * s(2 * M)
            - 0.00111 * s(Mp - 2 * F) - 0.00057 * s(Mp + 2 * F)
            + 0.00056 * E * s(2 * Mp + M) - 0.00042 * s(3 * Mp)
            + 0.00042 * E * s(M + 2 * F) + 0.00038 * E * s(M - 2 * F)
            - 0.00024 * E * s(2 * Mp - M) - 0.00017 * s(Om)
            - 0.00007 * s(Mp + 2 * M) + 0.00004 * s(2 * Mp - 2 * F)
            + 0.00004 * s(3 * M) + 0.00003 * s(Mp + M - 2 * F)
            + 0.00003 * s(2 * Mp + 2 * F) - 0.00003 * s(Mp + M + 2 * F)
            + 0.00003 * s(Mp - M + 2 * F) - 0.00002 * s(Mp - M - 2 * F)
            - 0.00002 * s(3 * Mp + M) + 0.00002 * s(4 * Mp))
    return jde + corr


def _sun_longitude(jd):
    """太阳视黄经（度，0-360）"""
    T = (jd - 2451545.0) / 36525
    L0 = (280.46646 + T * (36000.76983 + 0.0003032 * T)) % 360
    M = math.radians((357.52911 + T * (35999.05029 - 0.0001537 * T)) % 360)
    C = ((1.914602 - T * (0.004817 + 0.000014 * T)) * math.sin(M)
         + (0.019993 - 0.000101 * T) * math.sin(2 * M)
         + 0.000289 * math.sin(3 * M))
    omega = math.radians(125.04 - 1934.136 * T)
    return (L0 + C - 0.00569 - 0.00478 * math.sin(omega)) % 360


def _zhongqi_dates(start, end):
    """[start,end) 日期区间内的中气（黄经为30°倍数）的北京时间日期列表"""
    jd0 = start.toordinal() + 1721424.5 - 8 / 24   # start 日 00:00 CST
    jd1 = end.toordinal() + 1721424.5 - 8 / 24
    out, jd = [], jd0
    prev = _sun_longitude(jd)
    while jd < jd1:
        nxt = min(jd + 1.0, jd1)
        cur = _sun_longitude(nxt)
        # 跨过的 30° 倍数（黄经单调递增，处理 360 回绕）
        span = (cur - prev) % 360
        base = prev
        m = math.floor(base / 30) * 30 + 30
        while m <= base + span:
            target = m % 360
            lo, hi = jd, nxt
            for _ in range(40):
                mid = (lo + hi) / 2
                if ((_sun_longitude(mid) - target + 180) % 360) - 180 < 0:
                    lo = mid
                else:
                    hi = mid
            out.append(_jd_to_cst_date((lo + hi) / 2))
            m += 30
        jd, prev = nxt, cur
    return out


@lru_cache(maxsize=64)
def _lunar_cycle(solstice_year):
    """以 solstice_year 年冬至月（十一月）为起点的农历月表：
    [(初一日期, 月份1-12, 是否闰月, 农历年份)]，含下一年十一月作终点哨兵。"""
    def month11_start(y):
        # y 年冬至（12月，黄经270°）所在朔望月的初一
        ws = [d for d in _zhongqi_dates(datetime.date(y, 12, 1),
                                        datetime.date(y + 1, 1, 15))
              if d.month == 12]
        ws = ws[-1]  # 12月内最后一个中气即冬至
        k = round(((ws.toordinal() + 1721425.0) - 2451550.09766) / 29.530588861)
        starts = [_jd_to_cst_date(_new_moon_jd(k + i)) for i in range(-2, 3)]
        return max(s for s in starts if s <= ws)
    start, end = month11_start(solstice_year), month11_start(solstice_year + 1)
    k0 = round(((start.toordinal() + 1721425.0) - 2451550.09766) / 29.530588861)
    starts = []
    k = k0 - 1
    while True:
        s = _jd_to_cst_date(_new_moon_jd(k))
        if s >= start:
            starts.append(s)
        if s >= end:
            break
        k += 1
    starts = sorted(set(starts))
    n_months = len(starts) - 1  # 最后一个是下一年十一月初一（哨兵）
    leap_idx = None
    if n_months == 13:
        zq = _zhongqi_dates(starts[0], starts[-1])
        for i in range(n_months):
            if not any(starts[i] <= z < starts[i + 1] for z in zq):
                leap_idx = i
                break
    months, num = [], 11
    for i in range(n_months):
        is_leap = (i == leap_idx)
        if is_leap:
            m_num = months[-1][1]
        else:
            m_num = num
            num = num % 12 + 1
        lunar_year = solstice_year if m_num >= 11 else solstice_year + 1
        months.append((starts[i], m_num, is_leap, lunar_year))
    months.append((starts[-1], 11, False, solstice_year + 1))  # 哨兵
    return months


def lunar_date(d):
    """公历 date -> dict(农历年/月/日/闰/字符串)"""
    for y in (d.year, d.year - 1, d.year - 2):
        months = _lunar_cycle(y)
        if months[0][0] <= d < months[-1][0]:
            for i in range(len(months) - 1):
                if months[i][0] <= d < months[i + 1][0]:
                    start, m_num, is_leap, lunar_year = months[i]
                    day = (d - start).days + 1
                    gz = STEMS[(lunar_year - 4) % 10] + BRANCHES[(lunar_year - 4) % 12]
                    m_names = ["正", "二", "三", "四", "五", "六",
                               "七", "八", "九", "十", "冬", "腊"]
                    d_names = (["初" + c for c in "一二三四五六七八九十"]
                               + ["十" + c for c in "一二三四五六七八九"]
                               + ["二十", "廿一", "廿二", "廿三", "廿四", "廿五",
                                  "廿六", "廿七", "廿八", "廿九", "三十"])
                    text = (f"农历{gz}年{'闰' if is_leap else ''}"
                            f"{m_names[m_num - 1]}月{d_names[day - 1]}")
                    return {"lunar_year": lunar_year, "lunar_month": m_num,
                            "lunar_day": day, "is_leap_month": is_leap,
                            "ganzhi_year": gz + "年", "text": text}
    return {"lunar_year": d.year, "lunar_month": 1, "lunar_day": 1,
            "is_leap_month": False, "ganzhi_year": "", "text": "农历（推算失败）"}


# ================= 今日黄历 =================
ALMANAC_YI = ["开工动土", "签合同", "搬砖上梁", "查 bug", "交付验收", "请客吃饭",
              "储蓄攒钱", "组队合作", "学习考证", "清理旧物", "表白示好", "进货备料",
              "修补漏雨", "拜访贵人", "开张营业", "理发剪头"]
ALMANAC_JI = ["熬夜赶工", "冲动消费", "高空逞能", "借钱担保", "吵架斗嘴", "盲目跳槽",
              "投机梭哈", "带电作业", "酒后上架", "拖延验收", "占小便宜", "空腹决策"]
SHA_DIR = {0: "南", 4: "南", 8: "南",      # 申子辰煞南
           2: "北", 6: "北", 10: "北",     # 寅午戌煞北
           5: "东", 9: "东", 1: "东",      # 巳酉丑煞东
           11: "西", 3: "西", 7: "西"}     # 亥卯未煞西
HOUR_NAMES = ["子时(23-1)", "丑时(1-3)", "寅时(3-5)", "卯时(5-7)", "辰时(7-9)",
              "巳时(9-11)", "午时(11-13)", "未时(13-15)", "申时(15-17)",
              "酉时(17-19)", "戌时(19-21)", "亥时(21-23)"]


def almanac(d=None):
    d = d or datetime.date.today()
    idx = _day_ganzhi_idx(d)
    stem, branch = idx % 10, idx % 12
    seed = _seed("almanac", idx)  # 同干支日同宜忌（老黄历规矩）
    yi = [ALMANAC_YI[(seed + i * 5) % len(ALMANAC_YI)] for i in range(4)]
    ji = [ALMANAC_JI[(seed // 11 + i * 5) % len(ALMANAC_JI)] for i in range(3)]
    lucky = [HOUR_NAMES[(seed // 13 + i * 4) % 12] for i in range(3)]
    lunar = lunar_date(d)
    return {
        "date": d.isoformat(),
        "lunar": lunar["text"],
        "lunar_year": lunar["lunar_year"], "lunar_month": lunar["lunar_month"],
        "lunar_day": lunar["lunar_day"], "is_leap_month": lunar["is_leap_month"],
        "ganzhi_day": STEMS[stem] + BRANCHES[branch] + "日",
        "zodiac_day": ZODIAC[branch],
        "yi": list(dict.fromkeys(yi)), "ji": list(dict.fromkeys(ji)),
        "chong": ZODIAC[(branch + 6) % 12],
        "sha": SHA_DIR[branch],
        "lucky_hours": list(dict.fromkeys(lucky)),
        "quote": daily_quote(d),
        "note": "黄历摊位版：农历天文近似推算，宜忌按干支日定，图一乐。",
    }


# ================= 星座 / 生肖年运 =================
CONSTELLATIONS = [
    ("白羊", "火", "3.21-4.19"), ("金牛", "土", "4.20-5.20"),
    ("双子", "风", "5.21-6.21"), ("巨蟹", "水", "6.22-7.22"),
    ("狮子", "火", "7.23-8.22"), ("处女", "土", "8.23-9.22"),
    ("天秤", "风", "9.23-10.23"), ("天蝎", "水", "10.24-11.22"),
    ("射手", "火", "11.23-12.21"), ("摩羯", "土", "12.22-1.19"),
    ("水瓶", "风", "1.20-2.18"), ("双鱼", "水", "2.19-3.20"),
]
SIGN_COMMENTS = [
    "塔吊升到最高点，适合接大活，贵人就在塔顶。",
    "地基稳固的一天，慢工出细活，财运靠攒。",
    "脚手架上风有点紧，系好安全带再探身。",
    "钻眼见光，难题今天能钻透，别半途而废。",
    "食堂大姐多给一勺肉，口福和人缘都旺。",
    "水泥未干，重要决定等一等，急则留脚印。",
    "钢筋绑扎日，团队合作比单打独斗强十倍。",
    "监理点头日，提交申请、签合同都顺。",
    "夜班灯火亮，赶进度可以，别熬太狠。",
    "材料进场，资源到位，大干一场正当时。",
]


def constellation_fortune(sign=""):
    today = datetime.date.today()
    wanted = (sign or "").strip().rstrip("座")
    out = []
    for name, element, dates in CONSTELLATIONS:
        if wanted and name != wanted:
            continue
        seed = _seed("sign", name, today.isoformat())
        out.append({
            "sign": name + "座", "element": element, "dates": dates,
            "score": 55 + seed % 46,
            "love": 1 + (seed // 3) % 5, "career": 1 + (seed // 7) % 5,
            "wealth": 1 + (seed // 13) % 5,
            "lucky_color": _pick(["安全帽黄", "工装蓝", "砖红", "荧光绿",
                                  "水泥灰", "品红", "塔吊橙"], seed, 1),
            "lucky_number": seed % 9 + 1,
            "comment": _pick(SIGN_COMMENTS, seed, 2),
        })
    if wanted and not out:
        return {"error": f"没这个星座：{sign}，白羊到双鱼里挑一个。"}
    return {"date": today.isoformat(), "list": out}


def zodiac_year_fortune(year=None):
    today = datetime.date.today()
    gz_year = year or (today.year - 1 if today < datetime.date(today.year, 2, 4)
                       else today.year)
    y_branch = (gz_year - 4) % 12
    out = []
    for i, z in enumerate(ZODIAC):
        seed = _seed("zodiac_year", gz_year, z)
        if i == y_branch:
            rel, base, comment = "本命年", 58, "本命年值太岁，穿条红裤衩，稳字当头，忌大动干戈。"
        elif i == (y_branch + 6) % 12:
            rel, base, comment = "冲太岁", 52, "冲太岁如墙对墙，凡事留余地，合同逐字钻眼。"
        elif (i - y_branch) % 4 == 0:
            rel, base, comment = "三合", 82, "三合贵人年，钢筋成林，组队盖楼事半功倍。"
        elif (i + y_branch) in (1, 13):  # 六合：子丑寅亥卯戌辰酉巳申午未
            rel, base, comment = "六合", 85, "六合好运年，监理点头、尾款到账，宜签大单。"
        else:
            rel, base, comment = "平稳", 68, "平稳搬砖年，地基打牢，明年楼更高。"
        out.append({
            "zodiac": z, "relation": rel,
            "score": max(40, min(98, base + seed % 13 - 6)),
            "comment": comment,
            "lucky": _pick(["安全帽黄", "砖红", "工装蓝", "荧光绿", "水泥灰"], seed, 1)
                     + f"，幸运数{seed % 9 + 1}",
        })
    return {"year": gz_year,
            "ganzhi_year": STEMS[(gz_year - 4) % 10] + BRANCHES[y_branch] + "年",
            "list": out}


# ================= 周公解梦（工地化解版） =================
DREAMS = {
    "塔吊": ("塔吊高悬，主事业登高、贵人提携。", "化解：系好安全带，大胆接大活。"),
    "安全帽": ("梦见安全帽，主平安无险、防护到位。", "化解：出门带伞，文件备份。"),
    "脚手架": ("脚手架上行走，主步步高升但根基要稳。", "化解：一步一稳，忌探身冒险。"),
    "搬砖": ("梦见搬砖，主财运靠实干，一砖一瓦垒家业。", "化解：攒钱定投，忌投机。"),
    "拆墙": ("拆除旧墙，主破旧立新、断舍离之兆。", "化解：清理旧物旧账，腾地方迎新。"),
    "钻眼": ("钻墙打眼见光，主难题钻透、真相大白。", "化解：查 bug 先看日志。"),
    "电梯": ("电梯升降，主运势起伏，升则进、降则守。", "化解：升时别飘，降时别慌。"),
    "楼梯": ("爬楼梯，主节节高升，累但值得。", "化解：一次一级，别想一步登顶。"),
    "坠落": ("高空坠落，主心有不安、压力过大。", "化解：检查安全绳——给自己放个假。"),
    "飞": ("梦见飞翔，主志向高远、束缚将解。", "化解：把想做的事写进计划表。"),
    "蛇": ("蛇主小人亦主财，青蛇主贵人，黑蛇主口舌。", "化解：说话留三分，合同留字据。"),
    "龙": ("龙腾工地，主大贵之兆，项目要起飞。", "化解：抓住窗口期，材料备足。"),
    "虎": ("虎主威势与竞争，骑虎则掌权，遇虎则遇强敌。", "化解：正面刚不如绕墙走。"),
    "鱼": ("鱼主年年有余，活鱼主财运，死鱼主破财。", "化解：活鱼入账，死鱼止损。"),
    "猫": ("猫主柔中带爪，身边有暧昧或小算计。", "化解：撸猫可以，借钱免谈。"),
    "狗": ("狗主忠诚朋友，吠叫主提醒有人惦记你。", "化解：请老朋友吃顿食堂。"),
    "鸟": ("鸟鸣主好消息将至，笼中鸟主受困。", "化解：开窗透气，消息在路上。"),
    "牙": ("掉牙主口舌与长辈健康，宜关心家人。", "化解：给爸妈打个电话，少顶嘴。"),
    "头发": ("头发主烦恼丝，剪发主斩断旧愁。", "化解：理个发，换个心情开工。"),
    "血": ("见血主破财消灾，亦主精力透支。", "化解：小破财挡大灾，注意休息。"),
    "考试": ("考试主压力与检验，交白卷主心虚。", "化解：刷题如搬砖，量变到质变。"),
    "迟到": ("迟到主怕错过机会，焦虑之梦。", "化解：提前出门，闹钟设两个。"),
    "迷路": ("迷路主方向未明，人生放线没放准。", "化解：先定目标再施工。"),
    "钱": ("捡钱主小财，丢钱主破财，数钱主操心。", "化解：捡到请客，丢了止损。"),
    "钱包": ("钱包丢失主安全感不足，找回主失而复得。", "化解：重要文件云备份。"),
    "手机": ("手机碎屏主沟通出岔，丢手机主联系人断线。", "化解：重要号码记在本子上。"),
    "电脑": ("电脑蓝屏主工作卡壳，重启主柳暗花明。", "化解：先保存，再重启人生。"),
    "bug": ("梦见 bug 主钻眼未透，问题在最自信处。", "化解：回头看你最放心的那面墙。"),
    "升职": ("升职主野心与认可将至。", "化解：把活干漂亮，监理看得见。"),
    "辞职": ("辞职主想拆旧墙、换个工地。", "化解：先找好下家再拆墙。"),
    "婚礼": ("婚礼主喜事与结合，单身主桃花。", "化解：红包备好，好事在路上。"),
    "孩子": ("孩子主新项目、新希望萌芽。", "化解：像养护混凝土一样耐心。"),
    "老人": ("老人主长辈贵人、经验之谈。", "化解：听闫老三一句劝。"),
    "鬼": ("鬼主心中有愧或未了之事。", "化解：把拖着的事办了，鬼自散。"),
    "死": ("梦见死亡多主重生，旧局拆除新楼起。", "化解：不是凶兆，是封顶前的拆除。"),
    "哭": ("哭主情绪泄洪，哭完主雨过天晴。", "化解：哭完洗把脸，继续搬砖。"),
    "笑": ("笑主好运临门，人缘旺。", "化解：保持笑容，食堂大姐多给肉。"),
    "吵架": ("吵架主口舌是非，忍一时风平浪静。", "化解：话到嘴边留三分。"),
    "吃饭": ("吃饭主衣食无忧，吃大席主喜事。", "化解：请客吃饭，好运翻倍。"),
    "喝酒": ("喝酒主应酬与失言风险。", "化解：酒桌话别当合同签。"),
    "厕所": ("找厕所主内急与压力，掉坑主小人。", "化解：该释放的释放，别憋着。"),
    "水": ("清水主财运活水，浑水主是非。", "化解：多喝水，少蹚浑水。"),
    "洪水": ("洪水主情绪与财运大潮，登高则避。", "化解：站在高处看局势，别下水捞。"),
    "火": ("火主旺运亦主急躁，灭火主化险。", "化解：火气大时先喝口水。"),
    "地震": ("地震主根基动摇、局势变化。", "化解：检查地基——现金流和健康。"),
    "下雨": ("下雨主停工休整，亦主财运如雨。", "化解：盖好篷布，养精蓄锐。"),
    "雪": ("雪主纯净与迟滞，雪停主柳暗花明。", "化解：慢一点，路滑别赶工。"),
    "太阳": ("太阳主贵人与光明，事业如日中天。", "化解：晒晒被子，晒晒心情。"),
    "月亮": ("月亮主思念与夜班心事。", "化解：给想念的人发条消息。"),
    "星星": ("星星主小希望汇聚，夜班灯火。", "化解：小目标一个个点亮。"),
    "山": ("登山主攻坚克难，山顶主大成。", "化解：一步一级，山顶见。"),
    "海": ("大海主胸怀与大财，风浪主变数。", "化解：心放大，船稳住。"),
    "河": ("过河主跨越难关，桥断主需改道。", "化解：此路不通，绕墙走。"),
    "桥": ("桥主连接贵人，修桥主积德。", "化解：帮人搭桥，自己过河。"),
    "车": ("开车主掌控人生，刹车失灵主失控感。", "化解：慢踩油门，先查刹车。"),
    "飞机": ("飞机主远行与升迁，误机主怕错过。", "化解：提前到机场，提前做准备。"),
    "房子": ("房子主安家置业，新房主新阶段。", "化解：看房看地基与采光。"),
    "门": ("开门主机会，关门主拒绝，门锁主心结。", "化解：机会敲门时别装睡。"),
    "窗": ("窗主眼界与消息，破窗主口舌。", "化解：开窗通风，听听外面的风。"),
    "镜子": ("镜子主自省，镜碎主关系裂痕。", "化解：先照自己，再说别人。"),
    "跑": ("奔跑主追赶目标，被追主压力。", "化解：跑累了就走，方向对就行。"),
    "蜘蛛": ("蜘蛛结网主耐心布局，亦主小人织网。", "化解：自己的网自己织。"),
    "蚂蚁": ("蚂蚁主团队与积少成多。", "化解：一砖一瓦，蚁群成山。"),
    "猪": ("猪主福气与口福，肥猪主财运。", "化解：吃好睡好，福气自来。"),
    "牛": ("牛主踏实勤恳，牛脾气主固执。", "化解：力工本色，偶尔也要转弯。"),
    "马": ("马主奔腾事业，白马主贵人。", "化解：缰绳握稳，别跑偏。"),
    "羊": ("羊主温顺与三阳开泰。", "化解：柔能克刚，笑脸迎人。"),
    "猴": ("猴主机灵与跳槽心。", "化解：机灵用在正道，别上蹿下跳。"),
    "鸡": ("鸡鸣主报晓好消息，斗鸡主争执。", "化解：早起的鸟有虫吃。"),
    "兔": ("兔主敏捷与桃花，玉兔主好运。", "化解：跑得快也要看路。"),
    "鼠": ("鼠主小财与小算计，数钱鼠主攒钱。", "化解：小钱攒出大仓房。"),
}


def dream_fortune(text):
    t = (text or "").strip()
    if not t:
        return {"error": "先说说梦见了啥，周公在工棚等你。"}
    hits = [k for k in DREAMS if k in t]
    # 长词优先，去掉被长词包含的短词（如"下雨"含"雨"类重复）
    hits = [k for k in hits
            if not any(k != o and k in o for o in hits)]
    hits.sort(key=lambda k: t.index(k))
    matches = [{"keyword": k, "meaning": DREAMS[k][0], "advice": DREAMS[k][1]}
               for k in hits[:8]]
    fallback = ("周公翻了翻工地版梦书：此梦无大凶，多是白天搬砖太累，"
                "大脑夜里加班。睡前少刷手机，安全帽放床头，平安是福。"
                if not matches else
                "以上梦象工地化解完毕：梦是夜班的广播，听听就行，"
                "白天该搬砖搬砖，该系安全带系安全带。")
    return {"text": t[:200], "matches": matches, "fallback": fallback}


# ================= 姓名五格 =================
# 常用字笔画（简化字常用笔画数，姓名常用字尽量覆盖；查不到用码点近似并注明）
STROKES = {}
for _chars, _n in [
    ("一乙", 1),
    ("二丁七人入八九十力乃又了刀", 2),
    ("三千大上下小山川工干于万义之也女马飞习乡", 3),
    ("王天中五六文方日月木水火心手牛毛片牙父今介元云井内冈凤丹为书长专", 4),
    ("玉石田白电生用主立永平正世东乐民可史央本未末术龙平占卡卢叶号叹只召台右左布平幼", 5),
    ("刘关张李杨吴陈周郑孙朱胡郭何罗梁宋谢唐韩冯邓曹彭曾肖田董潘袁蔡蒋余杜叶苏程吕魏丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武莫孔向汤", 0),  # 占位，下方逐字覆盖
]:
    if _n:
        for _c in _chars:
            STROKES[_c] = _n
STROKES.update({
    # 姓氏（百家姓常用）
    "赵": 9, "钱": 10, "孙": 6, "李": 7, "周": 8, "吴": 7, "郑": 8, "王": 4,
    "冯": 5, "陈": 7, "褚": 13, "卫": 3, "蒋": 12, "沈": 7, "韩": 12, "杨": 7,
    "朱": 6, "秦": 10, "尤": 4, "许": 6, "何": 7, "吕": 6, "施": 9, "张": 7,
    "孔": 4, "曹": 11, "严": 7, "华": 6, "金": 8, "魏": 17, "陶": 10, "姜": 9,
    "戚": 11, "谢": 12, "邹": 7, "喻": 12, "柏": 9, "水": 4, "窦": 13, "章": 11,
    "云": 4, "苏": 7, "潘": 15, "葛": 12, "奚": 10, "范": 8, "彭": 12, "郎": 8,
    "鲁": 12, "韦": 4, "昌": 8, "马": 3, "苗": 8, "凤": 4, "花": 7, "方": 4,
    "俞": 9, "任": 6, "袁": 10, "柳": 9, "酆": 15, "鲍": 13, "史": 5, "唐": 10,
    "费": 9, "廉": 13, "岑": 7, "薛": 16, "雷": 13, "贺": 9, "倪": 10, "汤": 6,
    "滕": 15, "殷": 10, "罗": 8, "毕": 6, "郝": 9, "邬": 7, "安": 6, "常": 11,
    "乐": 5, "于": 3, "时": 7, "傅": 12, "皮": 5, "卞": 4, "齐": 6, "康": 11,
    "伍": 6, "余": 7, "元": 4, "卜": 2, "顾": 10, "孟": 8, "平": 5, "黄": 11,
    "和": 8, "穆": 16, "萧": 11, "尹": 4, "姚": 9, "邵": 7, "湛": 12, "汪": 7,
    "祁": 6, "毛": 4, "禹": 9, "狄": 7, "米": 6, "贝": 4, "明": 8, "臧": 14,
    "计": 4, "伏": 6, "成": 6, "戴": 17, "谈": 10, "宋": 7, "茅": 8, "庞": 8,
    "熊": 14, "纪": 6, "舒": 12, "屈": 8, "项": 9, "祝": 9, "董": 12, "梁": 11,
    "杜": 7, "阮": 6, "蓝": 13, "闵": 7, "席": 10, "季": 8, "麻": 11, "强": 12,
    "贾": 10, "路": 13, "娄": 9, "危": 6, "江": 6, "童": 12, "颜": 15, "郭": 10,
    "梅": 11, "盛": 11, "林": 8, "刁": 2, "钟": 9, "徐": 10, "邱": 7, "骆": 9,
    "高": 10, "夏": 10, "蔡": 14, "田": 5, "樊": 15, "胡": 9, "凌": 10, "霍": 16,
    "虞": 13, "万": 3, "支": 4, "柯": 9, "昝": 9, "管": 14, "卢": 5, "莫": 10,
    "经": 8, "房": 8, "裘": 12, "缪": 14, "干": 3, "解": 13, "应": 7, "宗": 8,
    "丁": 2, "宣": 9, "贲": 9, "邓": 4, "郁": 8, "单": 8, "杭": 8, "洪": 9,
    "包": 5, "诸": 10, "左": 5, "石": 5, "崔": 11, "吉": 6, "钮": 9, "龚": 11,
    "程": 12, "嵇": 12, "邢": 6, "滑": 12, "裴": 14, "陆": 7, "荣": 9, "翁": 10,
    "荀": 9, "羊": 6, "於": 8, "惠": 12, "甄": 13, "曲": 6, "家": 10, "封": 9,
    "芮": 7, "羿": 9, "储": 12, "靳": 13, "汲": 6, "邴": 7, "糜": 17, "松": 8,
    "井": 4, "段": 9, "富": 12, "巫": 7, "乌": 4, "焦": 12, "巴": 4, "弓": 3,
    "牧": 8, "隗": 11, "山": 3, "谷": 7, "车": 4, "侯": 9, "宓": 8, "蓬": 13,
    "全": 6, "郗": 9, "班": 10, "仰": 6, "秋": 9, "仲": 6, "伊": 6, "宫": 9,
    "宁": 5, "仇": 4, "栾": 10, "暴": 15, "甘": 5, "钭": 9, "厉": 5, "戎": 6,
    "祖": 9, "武": 8, "符": 11, "刘": 6, "景": 12, "詹": 13, "束": 7, "龙": 5,
    "叶": 5, "幸": 8, "司": 5, "韶": 14, "郜": 9, "黎": 15, "蓟": 13, "薄": 16,
    "印": 5, "宿": 11, "白": 5, "怀": 7, "蒲": 13, "邰": 7, "从": 4, "鄂": 11,
    "索": 10, "咸": 9, "籍": 20, "赖": 13, "卓": 8, "蔺": 13, "屠": 12, "蒙": 13,
    "池": 6, "乔": 6, "阴": 6, "郁": 8, "胥": 9, "能": 10, "苍": 7, "双": 4,
    "闻": 9, "莘": 10, "党": 10, "翟": 14, "谭": 14, "贡": 7, "劳": 7, "逄": 10,
    "姬": 10, "申": 5, "扶": 7, "堵": 11, "冉": 5, "宰": 10, "郦": 12, "雍": 13,
    "却": 7, "璩": 17, "桑": 10, "桂": 10, "濮": 16, "牛": 4, "寿": 7, "通": 10,
    "边": 5, "扈": 11, "燕": 16, "冀": 16, "郏": 8, "浦": 10, "尚": 8, "农": 6,
    "温": 12, "别": 7, "庄": 6, "晏": 10, "柴": 10, "瞿": 18, "阎": 11, "充": 6,
    "慕": 14, "连": 7, "茹": 9, "习": 3, "宦": 9, "艾": 5, "鱼": 8, "容": 10,
    "向": 6, "古": 5, "易": 8, "慎": 13, "戈": 4, "廖": 14, "庾": 11, "终": 8,
    "暨": 14, "居": 8, "衡": 16, "步": 7, "都": 10, "耿": 10, "满": 13, "弘": 5,
    "匡": 6, "国": 8, "文": 4, "寇": 11, "广": 3, "禄": 12, "阙": 13, "东": 5,
    "欧": 8, "殳": 4, "沃": 7, "利": 7, "蔚": 14, "越": 12, "夔": 18, "隆": 11,
    "师": 6, "巩": 6, "厍": 7, "聂": 10, "晁": 10, "勾": 4, "敖": 10, "融": 16,
    "冷": 7, "訾": 14, "辛": 7, "阚": 12, "那": 6, "简": 13, "饶": 9, "空": 8,
    "曾": 12, "毋": 4, "沙": 7, "乜": 3, "养": 9, "鞠": 17, "须": 9, "丰": 4,
    "巢": 11, "关": 6, "蒯": 13, "相": 9, "查": 9, "后": 6, "荆": 9, "红": 6,
    "游": 12, "竺": 8, "权": 6, "逯": 11, "盖": 11, "益": 10, "桓": 10, "公": 4,
    # 名字常用字
    "伟": 6, "芳": 7, "娜": 9, "敏": 11, "静": 14, "磊": 15, "军": 6, "洋": 9,
    "艳": 10, "勇": 9, "杰": 8, "涛": 10, "明": 8, "超": 12, "雪": 11, "霞": 17,
    "平": 5, "刚": 6, "桂": 10, "英": 8, "华": 6, "玉": 5, "萍": 11, "红": 6,
    "娥": 10, "玲": 9, "芬": 7, "燕": 16, "彬": 11, "梅": 11, "鑫": 24, "波": 8,
    "宇": 6, "浩": 10, "凯": 8, "健": 10, "俊": 9, "峰": 10, "强": 12, "鹏": 13,
    "辉": 12, "晨": 11, "子": 3, "涵": 11, "雨": 8, "桐": 10, "欣": 8, "怡": 8,
    "悦": 10, "思": 9, "远": 7, "哲": 10, "睿": 14, "博": 12, "文": 4, "武": 8,
    "斌": 12, "翔": 12, "飞": 3, "龙": 5, "虎": 8, "豹": 10, "麟": 23, "麒": 19,
    "轩": 7, "睿": 14, "昊": 8, "天": 4, "一": 1, "诺": 10, "依": 8, "可": 5,
    "馨": 20, "怡": 8, "彤": 7, "妍": 7, "琪": 12, "瑶": 14, "璇": 15, "璐": 17,
    "婷": 12, "媛": 12, "婉": 11, "婧": 11, "姝": 9, "娴": 10, "娟": 10, "秀": 7,
    "丽": 7, "美": 9, "珍": 9, "珠": 10, "琳": 12, "珊": 9, "瑾": 15, "瑜": 13,
    "瑞": 13, "祥": 10, "福": 13, "禄": 12, "寿": 7, "喜": 12, "财": 7, "贵": 9,
    "富": 12, "荣": 9, "昌": 8, "盛": 11, "兴": 6, "旺": 8, "发": 5, "达": 6,
    "通": 10, "顺": 9, "利": 7, "和": 8, "平": 5, "安": 6, "康": 11, "宁": 5,
    "健": 10, "壮": 6, "强": 12, "毅": 15, "勇": 9, "猛": 11, "威": 9, "武": 8,
    "忠": 8, "孝": 7, "仁": 4, "义": 3, "礼": 5, "智": 12, "信": 9, "诚": 8,
    "谦": 12, "逊": 9, "恭": 10, "敬": 12, "爱": 10, "心": 4, "志": 7, "远": 7,
    "高": 10, "尚": 8, "清": 11, "洁": 9, "雅": 12, "静": 14, "宁": 5, "远": 7,
    "山": 3, "川": 3, "河": 8, "海": 10, "江": 6, "湖": 12, "洋": 9, "涛": 10,
    "波": 8, "浪": 10, "泉": 9, "源": 13, "溪": 13, "瀚": 19, "淼": 12, "森": 12,
    "林": 8, "木": 4, "松": 8, "柏": 9, "梅": 11, "兰": 5, "竹": 6, "菊": 11,
    "荷": 10, "莲": 10, "蓉": 13, "薇": 16, "蕊": 15, "蕾": 16, "萱": 12, "萍": 11,
    "春": 9, "夏": 10, "秋": 9, "冬": 5, "晨": 11, "曦": 20, "旭": 6, "阳": 6,
    "光": 6, "明": 8, "亮": 9, "辉": 12, "耀": 20, "星": 9, "月": 4, "云": 4,
    "风": 4, "雨": 8, "雪": 11, "霜": 17, "露": 21, "霞": 17, "虹": 9, "霖": 16,
    "磊": 15, "石": 5, "岩": 8, "峰": 10, "岳": 8, "岭": 8, "岗": 7, "坤": 8,
    "乾": 11, "天": 4, "地": 6, "玄": 5, "黄": 11, "宇": 6, "宙": 8, "洪": 9,
    "荒": 9, "日": 4, "月": 4, "盈": 9, "昃": 8, "辰": 7, "宿": 11, "列": 6,
    "张": 7, "寒": 12, "来": 7, "暑": 12, "往": 8, "秋": 9, "收": 6, "冬": 5,
    "藏": 17, "闰": 7, "余": 7, "成": 6, "岁": 6, "律": 9, "吕": 6, "调": 10,
    "阳": 6, "云": 4, "腾": 13, "致": 10, "雨": 8, "露": 21, "结": 9, "为": 4,
    "霜": 17, "金": 8, "生": 5, "丽": 7, "水": 4, "玉": 5, "出": 5, "昆": 8,
    "冈": 4, "剑": 9, "号": 5, "巨": 4, "阙": 13, "珠": 10, "称": 10, "夜": 8,
    "光": 6, "果": 8, "珍": 9, "李": 7, "柰": 9, "菜": 11, "重": 9, "芥": 7,
    "姜": 9, "海": 10, "咸": 9, "河": 8, "淡": 11, "鳞": 20, "潜": 15, "羽": 6,
    "翔": 12, "龙": 5, "师": 6, "火": 4, "帝": 9, "鸟": 5, "官": 8, "人": 2,
    "皇": 9, "始": 8, "制": 8, "文": 4, "字": 6, "乃": 2, "服": 8, "衣": 6,
    "裳": 14, "推": 11, "位": 7, "让": 5, "国": 8, "有": 6, "虞": 13, "陶": 10,
    "唐": 10, "吊": 6, "民": 5, "伐": 6, "罪": 13, "周": 8, "发": 5, "殷": 10,
    "汤": 6, "坐": 7, "朝": 12, "问": 6, "道": 12, "垂": 8, "拱": 9, "平": 5,
    "章": 11, "爱": 10, "育": 8, "黎": 15, "首": 9, "臣": 6, "伏": 6, "戎": 6,
    "羌": 8, "遐": 12, "迩": 8, "壹": 12, "体": 7, "率": 11, "宾": 10, "归": 5,
    "王": 4, "鸣": 8, "凤": 4, "在": 6, "竹": 6, "白": 5, "驹": 8, "食": 9,
    "场": 6, "化": 4, "被": 10, "草": 9, "木": 4, "赖": 13, "及": 3, "万": 3,
    "方": 4, "盖": 11, "此": 6, "身": 6, "发": 5, "四": 5, "大": 3, "五": 4,
    "常": 11, "恭": 10, "惟": 11, "鞠": 17, "养": 9, "岂": 6, "敢": 11, "毁": 13,
    "伤": 6, "女": 3, "慕": 14, "贞": 6, "洁": 9, "男": 7, "效": 10, "才": 3,
    "良": 7, "知": 8, "过": 6, "必": 5, "改": 7, "得": 11, "能": 10, "莫": 10,
    "忘": 7, "罔": 8, "谈": 10, "彼": 8, "短": 12, "靡": 19, "恃": 9, "己": 3,
    "长": 4, "信": 9, "使": 8, "可": 5, "覆": 18, "器": 16, "欲": 11, "难": 10,
    "量": 12, "墨": 15, "悲": 12, "丝": 5, "染": 9, "诗": 8, "赞": 16, "羔": 10,
    "羊": 6, "景": 12, "行": 6, "维": 11, "贤": 8, "克": 7, "念": 8, "作": 7,
    "圣": 5, "德": 15, "建": 8, "名": 6, "立": 5, "形": 7, "端": 14, "表": 8,
    "正": 5, "空": 8, "谷": 7, "传": 6, "声": 7, "虚": 11, "堂": 11, "习": 3,
    "听": 7, "祸": 11, "因": 6, "恶": 10, "积": 10, "福": 13, "缘": 12, "善": 12,
    "庆": 6, "尺": 4, "璧": 18, "非": 8, "宝": 8, "寸": 3, "阴": 6, "是": 9,
    "竞": 10, "资": 10, "父": 4, "事": 8, "君": 7, "曰": 4, "严": 7, "与": 3,
    "敬": 12, "孝": 7, "当": 6, "竭": 14, "力": 2, "忠": 8, "则": 6, "尽": 6,
    "命": 8, "临": 9, "深": 11, "履": 15, "薄": 16, "夙": 6, "兴": 6, "温": 12,
    "凊": 12, "似": 6, "兰": 5, "斯": 12, "馨": 20, "如": 6, "松": 8, "之": 3,
    "盛": 11, "川": 3, "流": 10, "不": 4, "息": 10, "渊": 11, "澄": 15, "取": 8,
    "映": 9, "容": 10, "止": 4, "若": 8, "思": 9, "言": 7, "辞": 13, "安": 6,
    "定": 8, "笃": 9, "初": 7, "诚": 8, "美": 9, "慎": 13, "终": 8, "宜": 8,
    "令": 5, "荣": 9, "业": 5, "所": 8, "基": 11, "籍": 20, "甚": 9, "无": 4,
    "竞": 10, "学": 8, "优": 6, "登": 12, "仕": 5, "摄": 13, "职": 11, "从": 4,
    "政": 9, "存": 6, "以": 4, "甘": 5, "棠": 12, "去": 5, "而": 6, "益": 10,
    "咏": 8, "乐": 5, "殊": 10, "贵": 9, "贱": 9, "礼": 5, "别": 7, "尊": 12,
    "卑": 8, "上": 3, "和": 8, "下": 3, "睦": 13, "夫": 4, "唱": 11, "妇": 6,
    "随": 11, "外": 5, "受": 8, "傅": 12, "训": 5, "入": 2, "奉": 8, "母": 5,
    "仪": 5, "诸": 10, "姑": 8, "伯": 7, "叔": 8, "犹": 7, "子": 3, "比": 4,
    "儿": 2, "孔": 4, "怀": 7, "兄": 5, "弟": 7, "同": 6, "气": 4, "连": 7,
    "枝": 8, "交": 6, "友": 4, "投": 7, "分": 4, "切": 4, "磨": 15, "箴": 14,
    "规": 8, "仁": 4, "慈": 13, "隐": 11, "恻": 9, "造": 10, "次": 6, "弗": 5,
    "离": 10, "节": 5, "义": 3, "廉": 13, "退": 9, "颠": 16, "沛": 7, "匪": 10,
    "亏": 3, "性": 8, "静": 14, "情": 11, "逸": 11, "心": 4, "动": 6, "神": 9,
    "疲": 10, "守": 6, "真": 10, "志": 7, "满": 13, "逐": 10, "物": 8, "意": 13,
    "移": 11, "坚": 7, "持": 9, "雅": 12, "操": 16, "好": 6, "爵": 17, "自": 6,
    "縻": 17, "都": 10, "邑": 7, "华": 6, "夏": 10, "东": 5, "西": 6, "二": 2,
    "京": 8, "背": 9, "邙": 7, "面": 9, "洛": 9, "浮": 10, "渭": 12, "据": 11,
    "泾": 8, "宫": 9, "殿": 13, "盘": 11, "郁": 8, "楼": 13, "观": 6, "飞": 3,
    "惊": 11, "图": 7, "写": 5, "禽": 12, "兽": 11, "画": 8, "彩": 11, "仙": 5,
    "灵": 7, "丙": 5, "舍": 8, "傍": 12, "启": 7, "甲": 5, "帐": 7, "对": 5,
    "楹": 13, "肆": 13, "筵": 12, "设": 6, "席": 10, "鼓": 13, "瑟": 13, "吹": 7,
    "笙": 11, "升": 4, "阶": 6, "纳": 7, "陛": 9, "弁": 5, "转": 8, "疑": 14,
    "星": 9, "右": 5, "通": 10, "广": 3, "内": 4, "左": 5, "达": 6, "承": 8,
    "明": 8, "既": 9, "集": 12, "坟": 7, "典": 8, "亦": 6, "聚": 14, "群": 13,
    "英": 8, "杜": 7, "稿": 15, "钟": 9, "隶": 8, "漆": 14, "书": 4, "壁": 16,
    "经": 8, "府": 8, "罗": 8, "将": 9, "相": 9, "路": 13, "侠": 8, "槐": 13,
    "卿": 10, "户": 4, "封": 9, "八": 2, "县": 7, "家": 10, "给": 9, "千": 3,
    "兵": 7, "高": 10, "冠": 10, "陪": 10, "辇": 12, "驱": 7, "毂": 14, "振": 10,
    "缨": 14, "世": 5, "禄": 12, "侈": 8, "富": 12, "车": 4, "驾": 8, "肥": 8,
    "轻": 9, "策": 12, "功": 5, "茂": 8, "实": 8, "勒": 11, "碑": 13, "刻": 8,
    "铭": 11, "磻": 17, "溪": 13, "伊": 6, "尹": 4, "佐": 7, "时": 7, "阿": 7,
    "衡": 16, "奄": 8, "宅": 6, "曲": 6, "阜": 8, "微": 13, "旦": 5, "孰": 11,
    "营": 11, "桓": 10, "公": 4, "匡": 6, "合": 6, "济": 9, "弱": 10, "扶": 7,
    "倾": 10, "绮": 11, "回": 6, "汉": 5, "惠": 12, "说": 9, "感": 13, "武": 8,
    "丁": 2, "俊": 9, "乂": 2, "密": 11, "勿": 4, "多": 6, "士": 3, "寔": 14,
    "宁": 5, "晋": 10, "楚": 13, "更": 7, "霸": 21, "赵": 9, "魏": 17, "困": 7,
    "横": 15, "假": 11, "途": 10, "灭": 5, "虢": 13, "践": 15, "土": 3, "会": 6,
    "盟": 13, "何": 7, "遵": 15, "约": 6, "法": 8, "韩": 12, "弊": 14, "烦": 10,
    "刑": 6, "起": 10, "翦": 15, "颇": 11, "牧": 8, "用": 5, "军": 6, "最": 12,
    "精": 14, "宣": 9, "威": 9, "沙": 7, "漠": 14, "驰": 6, "誉": 13, "丹": 4,
    "青": 8, "九州": 0, "禹": 9, "迹": 9, "百": 6, "郡": 9, "秦": 10, "并": 6,
    "岳": 8, "宗": 8, "泰": 10, "岱": 8, "禅": 12, "主": 5, "云": 4, "亭": 9,
    "雁": 12, "门": 3, "紫": 12, "塞": 13, "鸡": 7, "田": 5, "赤": 7, "城": 9,
    "昆": 8, "池": 6, "碣": 14, "石": 5, "钜": 9, "野": 11, "洞": 9, "庭": 9,
    "旷": 7, "远": 7, "绵": 11, "邈": 13, "岩": 8, "岫": 8, "杳": 8, "冥": 10,
    "治": 8, "本": 5, "于": 3, "农": 6, "务": 5, "兹": 9, "稼": 15, "穑": 18,
    "俶": 10, "载": 10, "南": 9, "亩": 7, "我": 7, "艺": 4, "黍": 12, "稷": 15,
    "税": 12, "熟": 15, "贡": 7, "新": 13, "劝": 4, "赏": 12, "黜": 17, "陟": 9,
    "孟": 8, "轲": 8, "敦": 12, "素": 10, "史": 5, "鱼": 8, "秉": 8, "直": 8,
    "庶": 11, "几": 2, "中": 4, "庸": 11, "劳": 7, "谦": 12, "谨": 13, "敕": 9,
    "聆": 11, "音": 9, "察": 14, "理": 11, "鉴": 13, "貌": 14, "辨": 16, "色": 6,
    "贻": 9, "厥": 12, "嘉": 14, "猷": 13, "勉": 9, "其": 8, "祗": 9, "植": 12,
    "省": 9, "躬": 10, "讥": 4, "诫": 9, "宠": 8, "增": 15, "抗": 7, "极": 7,
    "殆": 9, "辱": 10, "近": 7, "耻": 10, "林": 8, "皋": 10, "幸": 8, "即": 7,
    "两": 7, "疏": 12, "见": 4, "机": 6, "解": 13, "组": 8, "谁": 10, "逼": 12,
    "索": 10, "居": 8, "闲": 7, "处": 5, "沉": 7, "默": 16, "寂": 11, "寥": 14,
    "求": 7, "古": 5, "寻": 6, "论": 6, "散": 12, "虑": 10, "逍": 10, "遥": 13,
    "欣": 8, "奏": 9, "累": 11, "遣": 13, "戚": 11, "谢": 12, "欢": 6, "招": 8,
    "渠": 11, "荷": 10, "的": 8, "历": 4, "园": 7, "莽": 10, "抽": 8, "条": 7,
    "枇": 9, "杷": 8, "晚": 11, "翠": 14, "梧": 11, "桐": 10, "早": 6, "凋": 10,
    "陈": 7, "根": 10, "委": 8, "翳": 17, "落": 12, "叶": 5, "飘": 15, "摇": 13,
    "游": 12, "鹍": 12, "独": 9, "运": 7, "凌": 10, "摩": 15, "绛": 9, "霄": 15,
    "耽": 10, "读": 10, "玩": 8, "市": 5, "寓": 12, "目": 5, "囊": 22, "箱": 15,
    "易": 8, "輶": 15, "攸": 7, "畏": 9, "属": 12, "垣": 9, "墙": 14, "见": 4,
    "餐": 16, "饭": 7, "适": 9, "口": 3, "充": 6, "肠": 7, "饱": 8, "饫": 8,
    "烹": 11, "宰": 10, "饥": 5, "厌": 6, "糟": 17, "糠": 17, "亲": 9, "戚": 11,
    "故": 9, "旧": 5, "老": 6, "少": 4, "异": 6, "粮": 13, "妾": 8, "御": 12,
    "绩": 11, "纺": 7, "侍": 8, "巾": 3, "帷": 11, "房": 8, "纨": 6, "扇": 10,
    "圆": 10, "洁": 9, "银": 11, "烛": 10, "炜": 8, "煌": 13, "昼": 9, "眠": 10,
    "夕": 3, "寐": 12, "蓝": 13, "笋": 10, "象": 11, "床": 7, "弦": 8, "歌": 14,
    "酒": 10, "宴": 10, "接": 11, "杯": 8, "举": 9, "觞": 12, "矫": 11, "手": 4,
    "顿": 10, "足": 7, "悦": 10, "豫": 15, "且": 5, "康": 11, "嫡": 14, "后": 6,
    "嗣": 13, "续": 11, "祭": 11, "祀": 7, "烝": 10, "尝": 9, "稽": 15, "颡": 17,
    "再": 6, "拜": 9, "悚": 10, "惧": 11, "恐": 10, "惶": 12, "笺": 11, "牒": 13,
    "简": 13, "要": 9, "顾": 10, "答": 12, "审": 8, "详": 8, "骸": 13, "垢": 9,
    "想": 13, "浴": 10, "执": 6, "热": 10, "愿": 14, "凉": 10, "驴": 7, "骡": 14,
    "犊": 9, "特": 10, "骇": 9, "跃": 11, "超": 12, "骧": 19, "诛": 8, "斩": 8,
    "贼": 10, "盗": 11, "捕": 10, "获": 10, "叛": 9, "亡": 3, "布": 5, "射": 10,
    "辽": 5, "丸": 3, "嵇": 12, "琴": 12, "阮": 6, "啸": 11, "恬": 9, "笔": 10,
    "伦": 6, "纸": 7, "钧": 9, "巧": 5, "任": 6, "钓": 8, "释": 12, "纷": 7,
    "利": 7, "俗": 9, "并": 6, "皆": 9, "佳": 8, "妙": 7, "毛": 4, "施": 9,
    "淑": 11, "姿": 9, "工": 3, "颦": 18, "妍": 7, "笑": 10, "年": 6, "矢": 5,
    "每": 7, "催": 13, "曦": 20, "晖": 10, "曜": 18, "魄": 14, "环": 8, "照": 13,
    "指": 9, "薪": 16, "修": 9, "祜": 9, "永": 5, "绥": 10, "吉": 6, "劭": 7,
    "矩": 9, "步": 7, "引": 4, "领": 11, "俯": 10, "仰": 6, "廊": 11, "庙": 8,
    "束": 7, "带": 9, "矜": 9, "庄": 6, "徘": 11, "徊": 9, "瞻": 18, "眺": 11,
    "孤": 8, "陋": 8, "寡": 14, "闻": 9, "愚": 13, "蒙": 13, "等": 12, "诮": 8,
    "谓": 11, "语": 9, "助": 7, "者": 8, "焉": 11, "哉": 9, "乎": 5, "也": 3,
})
STROKES.pop("九州", None)
# 补：工地/日常高频字
STROKES.update({"拆": 8, "除": 9, "钻": 10, "眼": 11, "塔": 12, "砖": 9, "屋": 9, "桥": 10, "泥": 8, "钢": 9, "筋": 12, "混": 11, "凝": 16})
LUCKY_NUMBERS = {1, 3, 5, 6, 7, 8, 11, 13, 15, 16, 17, 18, 21, 23, 24, 25, 29,
                 31, 32, 33, 35, 37, 39, 41, 45, 47, 48, 52, 57, 61, 63, 65,
                 67, 68, 81}
GRID_COMMENT = {
    True: ["吉数：如塔吊稳吊，好运稳稳落地。", "吉数：地基扎实，楼起得高。",
           "吉数：钢筋绑扎牢，贵人扶持。", "吉数：封顶大吉，收获满满。"],
    False: ["平数：水泥未干，耐心养护也能成器。", "平数：脚手架略晃，靠自己稳住。",
            "平数：先拆后建，磨一磨更亮。", "平数：搬砖命，越搬越有劲。"],
}


def name_fortune(name):
    n = re.sub(r"\s+", "", (name or "").strip())[:6]
    if len(n) < 2:
        return {"error": "名字至少两个字，姓+名，工地花名册才好登记。"}
    strokes, approx = [], []
    for c in n:
        if c in STROKES:
            strokes.append(STROKES[c])
        else:
            strokes.append(ord(c) % 20 + 1)
            approx.append(c)
    surname, given = strokes[0], strokes[1:]
    tian = surname + 1
    ren = surname + given[0]
    di = sum(given) + (1 if len(given) == 1 else 0)
    zong = sum(strokes)
    wai = tian + di - ren
    grids = {}
    lucky_count = 0
    for label, val in [("天格", tian), ("人格", ren), ("地格", di),
                       ("外格", wai), ("总格", zong)]:
        lucky = ((val - 1) % 81 + 1) in LUCKY_NUMBERS
        lucky_count += lucky
        grids[label] = {"value": val, "lucky": lucky,
                        "comment": _pick(GRID_COMMENT[lucky], _seed(n, label))}
    score = 55 + lucky_count * 9
    comment = (f"五格{lucky_count}吉，"
               + ("这名字如封顶大吉，挂工地大门都气派。" if lucky_count >= 4
                  else "这名字地基扎实，靠自己搬砖也能盖高楼。" if lucky_count >= 2
                  else "这名字先拆后建，磨砺出真金，别灰心。"))
    if approx:
        comment += f"（{'、'.join(approx)} 字笔画字典未收，按 Unicode 码点近似估算。）"
    return {"name": n, "strokes": strokes, "grids": grids, "score": score,
            "comment": comment, "approximated": approx}


# ================= 合婚配对 =================
LIUHE = {(0, 1), (2, 11), (3, 10), (4, 9), (5, 8), (6, 7)}


def match_fortune(a_zodiac="", b_zodiac="", a_sign="", b_sign=""):
    score, notes = 62, []
    az = ZODIAC.index(a_zodiac) if a_zodiac in ZODIAC else None
    bz = ZODIAC.index(b_zodiac) if b_zodiac in ZODIAC else None
    if az is not None and bz is not None:
        pair = tuple(sorted((az, bz)))
        if az == bz:
            score += 8; notes.append("同生肖如同一班组，默契但别抢同一把扳手")
        elif pair in LIUHE:
            score += 22; notes.append("生肖六合，钢筋水泥天生一对")
        elif (az - bz) % 4 == 0:
            score += 18; notes.append("生肖三合，组队盖楼事半功倍")
        elif abs(az - bz) == 6:
            score -= 18; notes.append("生肖相冲，墙对墙，要多留伸缩缝")
        elif abs(az - bz) in (3, 9):
            score -= 6; notes.append("生肖相刑，小摩擦如砂纸，磨合后更光滑")
        else:
            score += 4; notes.append("生肖平稳，细水长流")
    sign_elem = {n: e for n, e, _ in CONSTELLATIONS}
    ae = sign_elem.get((a_sign or "").rstrip("座"))
    be = sign_elem.get((b_sign or "").rstrip("座"))
    if ae and be:
        if ae == be:
            score += 12; notes.append(f"星座同为{ae}象，频道一致")
        elif {ae, be} in ({"火", "风"}, {"土", "水"}):
            score += 10; notes.append("星座元素相生，风助火势/水润土")
        elif {ae, be} in ({"火", "水"}, {"土", "风"}):
            score -= 8; notes.append("星座元素相克，水火要调配比")
        else:
            score += 3; notes.append("星座元素中性，靠经营")
    if az is None and not ae:
        return {"error": "至少给一对生肖或一对星座，金博士才好拉红线。"}
    seed = _seed("match", a_zodiac, b_zodiac, a_sign, b_sign)
    score = max(35, min(99, score + seed % 7 - 3))
    comment = ("；".join(notes) + "。"
               + ("天作之合，封顶宴席可以订了。" if score >= 85
                  else "地基不错，慢慢盖，楼会高的。" if score >= 70
                  else "配比要调整，水泥砂浆重新拌一拌。" if score >= 55
                  else "两面墙有点顶牛，多沟通少拆墙。"))
    advice = _pick(["宜：一起请工友吃食堂，感情在饭桌上升温。",
                    "宜：共同攒钱定目标，一砖一瓦垒小家。",
                    "宜：吵架不过夜，水泥未干别踩脚印。",
                    "宜：互相系安全带，平安就是浪漫。"], seed)
    return {"a_zodiac": a_zodiac, "b_zodiac": b_zodiac,
            "a_sign": a_sign, "b_sign": b_sign,
            "score": score, "comment": comment, "advice": advice}


# ================= 工地塔罗 =================
TAROT = [
    ("愚人", "新来的学徒", "初生牛犊不怕虎，新开始，胆大心细。"),
    ("魔术师", "安全帽", "装备齐全，化腐朽为神奇，手艺就是魔法。"),
    ("女祭司", "预算员", "账本里藏着真相，静观其变，数字会说话。"),
    ("女皇", "食堂大姐", "丰盛与滋养，吃饱喝足，好运管够。"),
    ("皇帝", "项目经理", "规矩与权威，听指挥，打胜仗。"),
    ("教皇", "监理", "按规范施工，传统经验保平安。"),
    ("恋人", "工友搭档", "选择与结合，搭档默契，红线牵起。"),
    ("战车", "推土机", "一往无前，推平障碍，方向要握稳。"),
    ("力量", "力工", "柔能克刚，扛得起大梁，也放得下脾气。"),
    ("隐者", "夜班门卫", "独处与沉淀，灯下想清楚再出发。"),
    ("命运之轮", "搅拌机", "时来运转，混凝土在转，好运在拌。"),
    ("正义", "水平尺", "公正无偏，气泡居中，因果分明。"),
    ("倒吊人", "高空作业者", "换个角度看世界，等待也是施工。"),
    ("死神", "拆除队长", "旧的不去新的不来，拆是为了盖。"),
    ("节制", "脚手架", "平衡与调配，一步一稳，配比恰当。"),
    ("恶魔", "赶工令", "诱惑与束缚，赶工伤身，量力而行。"),
    ("高塔", "塔吊", "突变与惊醒，塔吊高悬，检查钢索。"),
    ("星星", "工地探照灯", "希望与指引，夜再黑也有光。"),
    ("月亮", "工棚夜话", "心事与迷雾，睡一觉天就亮了。"),
    ("太阳", "竣工横幅", "成功与喜悦，红横幅挂起来。"),
    ("审判", "验收报告", "清算与重生，验收通过，尾款到账。"),
    ("世界", "封顶大吉", "圆满完成，登高望远，下一座楼在等你。"),
]


def tarot_fortune():
    picked = random.sample(TAROT, 3)
    cards = []
    for pos, (original, name, meaning) in zip(["过去", "现在", "未来"], picked):
        reversed_ = random.random() < 0.3
        cards.append({
            "position": pos, "name": name, "original": original,
            "meaning": ("逆位：" + meaning + "（此事要反着看，慢一点。）"
                        if reversed_ else meaning),
            "reversed": reversed_,
        })
    return {"cards": cards,
            "note": "工地塔罗 22 张大牌全工地化，金博士亲手洗牌。"}


# ================= 掷筊 =================
def jiaobei_fortune():
    r = random.random()
    if r < 0.5:
        result, meaning = "圣筊", "一阴一阳，神明点头：此事可为，放手去干，安全帽戴好。"
    elif r < 0.75:
        result, meaning = "笑筊", "双阳朝上，神明在笑：问题没问清，或时机未到，换个问法再掷。"
    else:
        result, meaning = "阴筊", "双阴朝上，神明摇头：此事不宜，拆掉重来，另寻他路。"
    return {"result": result, "meaning": meaning}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            data = (STATIC / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif path in ("/static/jinboshi.webp", "/static/trio.webp", "/static/yanlaosan.webp", "/static/jinboshi-solo.webp", "/static/xiaoyanjing.webp"):
            data = (STATIC / path.rsplit("/", 1)[-1]).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/webp")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif path == "/api/messages":
            self.send_json({"messages": list(reversed(MESSAGES))})
        elif path == "/api/quote":
            self.send_json({"date": datetime.date.today().isoformat(),
                            "quote": daily_quote()})
        elif path == "/api/github":
            repo = (parse_qs(parsed.query).get("repo") or [""])[0].strip()
            try:
                issues = github_issues(repo)
                self.send_json({"repo": repo, "count": len(issues), "issues": issues})
            except urllib.error.HTTPError as e:
                hint = ("没带 token 被限流了，配 GITHUB_TOKEN 或用 Sprite 的 GitHub connector 就好"
                        if e.code == 403 else "仓库不存在或是私有的？私有仓库要配 GITHUB_TOKEN")
                self.send_json({"error": f"GitHub 说不行：HTTP {e.code}（{hint}）"}, 502)
            except Exception as e:
                self.send_json({"error": f"钻眼失败：{e}"}, 400)
        elif path == "/api/whoami":
            fwd = self.headers.get("X-Forwarded-For") or ""
            ip = fwd.split(",")[0].strip() or self.client_address[0]
            self.send_json({"ip": ip,
                            "user_agent": self.headers.get("User-Agent", "")})
        elif path == "/api/sign":
            self.send_json(draw_sign())
        elif path == "/api/almanac":
            date_str = (parse_qs(parsed.query).get("date") or [""])[0].strip()
            try:
                d = datetime.date.fromisoformat(date_str) if date_str else None
            except Exception:
                self.send_json({"error": "日期格式不对，要 YYYY-MM-DD"}, 400)
                return
            self.send_json(almanac(d))
        elif path == "/api/daily":
            self.send_json(daily_fortune((parse_qs(parsed.query).get("name") or [""])[0]))
        elif path == "/healthz":
            self.send_json({"ok": True, "boss": "金博士在工地算命摊", "messages": len(MESSAGES)})
        else:
            self.send_json({"error": "这面墙后面没东西"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/api/messages", "/api/chat", "/api/fortune"):
            self.send_json({"error": "这面墙后面没东西"}, 404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            payload = {}
        text = (payload.get("text") or "").strip()[:500]
        if path == "/api/fortune":
            kind = payload.get("type")
            if kind == "birth":
                out = fortune_birth(payload.get("year"), payload.get("month"),
                                    payload.get("day"), payload.get("hour"),
                                    (payload.get("name") or "").strip()[:30],
                                    payload.get("gender") or "male")
            elif kind == "sign":
                out = draw_sign()
            elif kind == "daily":
                out = daily_fortune((payload.get("name") or "").strip()[:30])
            elif kind == "ask":
                out = ask_fortune(text or payload.get("question"),
                                  (payload.get("name") or "").strip()[:30])
            elif kind == "almanac":
                try:
                    d = (datetime.date.fromisoformat(str(payload["date"]))
                         if payload.get("date") else None)
                    out = almanac(d)
                except Exception:
                    out = {"error": "日期格式不对，要 YYYY-MM-DD"}
            elif kind == "constellation":
                out = constellation_fortune(payload.get("sign") or "")
            elif kind == "zodiac_year":
                out = zodiac_year_fortune()
            elif kind == "dream":
                out = dream_fortune(text or payload.get("text") or "")
            elif kind == "name":
                out = name_fortune(payload.get("name") or text)
            elif kind == "match":
                out = match_fortune(payload.get("a_zodiac") or "",
                                    payload.get("b_zodiac") or "",
                                    payload.get("a_sign") or "",
                                    payload.get("b_sign") or "")
            elif kind == "tarot":
                out = tarot_fortune()
            elif kind == "jiaobei":
                out = jiaobei_fortune()
            else:
                out = {"error": "算命摊有这些：birth/sign/daily/ask/almanac/"
                                "constellation/zodiac_year/dream/name/match/tarot/jiaobei"}
            self.send_json(out, 400 if "error" in out else 200)
            return
        if path == "/api/chat":
            self.send_json(chat_reply(text, (payload.get("name") or "").strip()))
            return
        if not text:
            self.send_json({"error": "留言不能为空，写两句再贴墙上"}, 400)
            return
        self.send_json({"message": add_message(payload.get("name"), text)}, 201)


if __name__ == "__main__":
    print(f"金博士工地开工：http://0.0.0.0:{PORT}  力工·拆除·钻眼，安全第一！")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
