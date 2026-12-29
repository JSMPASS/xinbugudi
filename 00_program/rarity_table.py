# -*- coding: utf-8 -*-
"""物品品质表：按名字查 白 / 紫 / 金。

数据来源（2026-12-10 抓取）：
  18183《星布谷地全鱼类图鉴一览》——原文：稀有度从白到紫再到金
  https://www.18183.com/gonglue/202612/o7392vef.html
品质不写在钓上来的卡片上（卡片图标是米白圆），所以按名字查最可靠。
未收录的名字返回"未知"，可在运行中补录。
"""
# 白色（常见）
WHITE = [
    # 河鱼
    '草鱼', '食蚊鱼', '罗非鱼', '水虎鱼', '马口鱼', '鲫鱼',
    # 海鱼
    '红衫鱼', '银鲳', '沙丁鱼', '蓝带荷包鱼', '鲑鱼', '鳀鱼', '遮目鱼',
    '大牙斑鲆', '黄脚立',
    # 用户实拍确认的白档（2026-12-11）：丑招潮蟹是灰卡
    '丑招潮蟹',
    # 通用名单独收录：不靠「斑蘑海胆」这类专名做包含匹配（专名优先，见 _match）
    '海胆',
]

# 紫色
PURPLE = [
    # 河鱼
    '大马哈鱼', '太阳鱼', '青鳉', '阴影钝鲈', '帝王三间鱼', '彩石鳑鲏',
    '红纹鳜', '花鳅', '七彩水晶旗', '池沼公鱼', '翡翠斑马鱼', '彩虹鱥',
    '闪光银板',
    # 海鱼
    '蓝唐王鱼', '黑带软棘鱼', '主刺盖鱼', '大黄鱼', '四线拉隆鱼',
    '红点石斑鱼', '小丑鱼', '双带狐狸鱼', '鳕鱼', '小鳞犬牙鱼',
    '云纹蛇鳝', '东星斑',
]

# 金色
GOLD = [
    # 河湖系
    '金鳟', '红鲑', '鳇鱼', '巨骨舌鱼', '鳄雀鳝', '哲罗鲑', '暗雷龙',
    '亚东鲑', '彩虹雷龙', '费氏舌鳎', '蓝翼蓝珍珠', '银龙鱼',
    # 近海系
    '青衣鱼', '花尾燕魟', '月亮鱼', '翻车鲀', '彩虹仙女龙鱼', '皇帝星斑',
    '黄鳍金枪鱼', '鞭尾魟', '老虎斑',
]

TIERS = {'white': WHITE, 'purple': PURPLE, 'gold': GOLD}

NAME2TIER = {}
for _t, _names in TIERS.items():
    for _n in _names:
        NAME2TIER[_n] = _t

# 原始手写表（不含下面自动生成的条目）—— 重算切档时只拿它当锚点。
# 上一轮把自动生成的结果又拿回来当锚点，错一次就固化一次（丑招潮蟹就是这样变金的）。
BASE = {t: tuple(v) for t, v in TIERS.items()}
BASE2TIER = {}
for _t, _names in BASE.items():
    for _n in _names:
        BASE2TIER[_n] = _t

# 显示用颜色（GDI COLORREF）
COLORREF = {
    'white': 0xF0F0F0,
    'purple': 0xC86496,   # BGR(150,100,200) -> R=200,G=100,B=150
    'gold': 0x2FB6FF,     # 金色
    'unknown': 0x909090,
}
LABEL = {'white': '白', 'purple': '紫', 'gold': '金', 'unknown': '?'}
# 白档＝游戏里的灰档（同一档）
ALIAS = {'grey': 'white', 'gray': 'white', '普通': 'white', '稀有': 'purple', 'Stellar 品级': 'gold'}


def _match(name, mapping):
    """先精确、再**最长**包含匹配。

    原来按字典顺序取第一个包含匹配，「斑蘑海胆」会先命中「海胆」→ 判成白。
    最长匹配才让专名压过通用名。
    """
    if not name:
        return None
    n = name.strip()
    if n in mapping:
        return mapping[n]
    best = None
    for key, tier in mapping.items():
        if key and key in n and (best is None or len(key) > len(best[0])):
            best = (key, tier)
    return best[1] if best else None



def _edit_distance(a, b):
    """Levenshtein 距离（纯 Python，表只有 300 多条，只在没查到时才算）。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0 or lb == 0:
        return la or lb
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * lb
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return prev[lb]


def fuzzy_name(name, mapping=None):
    """把 OCR 读错一两个字的名字纠回表里的写法。

    OCR 实测会把「胜利黎明蟹」读成「川黎明蟹」、「碎贝壳」读成「辛贝壳/卒贝壳」。
    规则（保守，宁可认不回也不要认错）：
      - 只差 1 个字（4 字以内的名字）或 2 个字（5 字以上）
      - 必须有**唯一**最像的候选；出现并列就当没认出
    返回 (纠正后的名字 或 None, 距离)
    """
    n = (name or '').strip()
    if len(n) < 2:
        return None, -1
    table = mapping or NAME2TIER
    best, best_d, tie = None, 99, False
    # 两字以内不做"编辑距离"纠错：「洁蟹」「明蟹」能同时像好几个名字，
    # 硬纠会出现「洁蟹→青蟹」这种错配。三字以上才有足够辨识度。
    for key in (table if len(n) >= 3 else ()):
        if abs(len(key) - len(n)) > 2:
            continue
        d = _edit_distance(n, key)
        limit = 1 if max(len(n), len(key)) <= 4 else 2
        if d > limit:
            continue
        if d < best_d:
            best, best_d, tie = key, d, False
        elif d == best_d:
            tie = True
    if best is not None and not tie:
        return best, best_d

    # 编辑距离还不够时，再看"后缀命中"：OCR 常把名字开头吃掉
    # （「爱洁蟹」其实来自「正直爱浩蟹」、「贝壳」来自「碎贝壳」）。
    # 仍然要求：只命中一个候选，且重合部分至少 2 个字。
    if len(n) >= 2:
        suff = [k for k in table if k.endswith(n) and len(k) > len(n)]
        if len(suff) == 1:
            return suff[0], len(suff[0]) - len(n)
    return None, -1


_CANON_ALIAS = {
    '彩石劈皱': '彩石鳑鲏', '彩石皱': '彩石鳑鲏',
    '赤惠': '赤魟', '赤虹': '赤魟', '赤紅': '赤魟', '赤魚': '赤魟',
}


def canonical(name):
    """返回表里的标准写法；认不出就原样返回。"""
    n = (name or '').strip()
    if not n:
        return n
    n = _CANON_ALIAS.get(n, n)
    if '丰硕' in n or '奇异' in n:
        return n
    exact = _match(n, NAME2TIER)
    if exact is not None:
        return n
    hit, _ = fuzzy_name(n)
    return hit or n


def tier_of(name):
    """按名字查品质（含自动生成条目；查不到时用编辑距离兜底）。"""
    n = _CANON_ALIAS.get((name or '').strip(), (name or '').strip())
    # 2026-12-28 用户口径：名字里带「丰硕」「奇异」的作物一律紫色。
    if '丰硕' in n or '奇异' in n:
        return 'purple'
    hit = _match(n, NAME2TIER)
    if hit:
        return hit
    alt, _ = fuzzy_name(n)
    return NAME2TIER.get(alt, 'unknown') if alt else 'unknown'


def base_tier_of(name):
    """只按原始手写表查（重算切档用）。"""
    return _match(name, BASE2TIER) or 'unknown'


def colorref(tier):
    return COLORREF.get(tier, COLORREF['unknown'])


def label(tier):
    return LABEL.get(tier, '?')

# ===== 以下由星布工坊截图聚类生成（锚点=50 条手写表，2026-12-11 重算；白 S=0 / 紫 H137 S24 / 金 H22 S64） =====
GOLD += ['亮朽木甲', '光明女神闪蝶', '兰花螳螂', '博比特虫', '嘉翠峡蝶', '多鳞沙粒红', '大头蚓鳗', '大王具足虫', '姬蓝星天牛', '孔雀鲆', '宝绿灰蝶', '密刺盲龙虾', '密毛龙虾', '小盾鐘', '彩虹螳螂虾', '招潮蟹', '斑马蝗螂虾', '断沟龙虾', '暴君银板', '暴风雪豹纹守宫', '曙凤蝶', '杂色龙虾', '椰子螺', '步甲虫', '汉堡贝', '海神后海虾', '海草龙鱼', '深海珊瑚蟹', '猫头鹰环蝶', '电光毒药灯', '电峡蝶', '疆星步甲', '白斑狗鱼', '白玉蜗牛', '眼斑龙虾', '筋熊猫海鞘', '紫礁螯虾', '红斑新岩瓷蟹', '红星蓝弄蝶', '红月雷龙', '红翡翠球马陆', '红蒲荷神仙山鱼', '纱钩蛾', '绿岩龙虾', '美丽月蝶鱼', '翻车', '肥胖秃头蟹', '臭巨山蚁', '花尾燕', '草绳恐龙鱼', '萨维奇锯锹', '蓝巨海菊蛤', '蓝鳍金枪鱼', '虹彩臀嘴鱼', '蜂鸟鹰蛾', '蝗鱼', '豹纹', '豹纹守宫', '金黄突额隆头鱼', '锦绣龙虾', '长尾大蚕蛾', '雀尾螳螂虾', '鞭尾', '香拟花脂', '黄金蝶鱼', '黑斑条尾', '黑斑狗鱼', '黑紫蝶']
PURPLE += ['一眉道人鱼', '三色锦鲤', '两点赤锯', '伯氏妊丽鱼', '六星步甲', '六腕辐射海星', '写鲤', '医生虾', '十三齿琴虾', '半光密光鲤鱼', '咖啡透翅天蛾', '地图鱼', '大王花金龟', '天使红虾', '天蓝豆娘', '太阳海星', '太阳蛾', '夹竹桃天蛾', '宅泥鱼', '宽缘窗萤', '小丑鼠妇', '帝王彩吉丁', '帝王鲑', '带纹狗鱼', '幽灵蛾', '康鹿鬼艳秋', '彩石劈皱', '彩艳吉丁虫', '彩虹', '扁趾寄居蟹', '拟海螯虾', '拥剑梭子蟹', '握猩海菊蛤', '斑腰单孔', '晓褐蜻', '普通黄道蟹', '月亮蛾', '木星鼠妇', '机械虾', '松毯鱼', '染雪毒蛾', '横带唇鱼', '樱鳟', '水晶蟹', '油画海扇蛤', '波纹扁角叶甲', '海仙人掌', '海英岩虾', '海螯虾', '清白招潮蟹', '烛光鱼', '熊蜂', '独角仙', '玉带蜻', '玫瑰', '玫瑰龙虾', '琉璃小灰蝶', '甘薯龟花金虫', '甲尻鱼', '白云金丝鱼', '皇金鲍', '真多棘鳞', '矮酸臭蚁', '秀丽硬壳寄居蜜', '糖果斑点鳅', '糖果条纹虾', '紫海扇蛤', '红天蛾', '红星梭子蟹', '红石蟹', '红纹刺鳅', '红纹寄居蟹', '红纹鳅', '红绿灯鱼', '红裙伪珍峡蝶', '红钻吸鳅', '细黄胡蜂', '绿缘扁角叶甲', '美人虾', '脊尾齿指虾', '花斑箱蟹', '蓝刺尾鱼', '蓝大角花金龟', '蓝额疏脉蜻', '蓝龙虾', '薄荷炫彩灯鱼', '藤豹大蚕蛾', '虎河', '虎纹剑尾凤蝶', '虹鳟', '蛛蜂', '蜜蜂', '蜜蜂虾', '螯龙虾', '血红环飘虫', '行军蚁', '裸掌盾牌蟹', '角鳎', '豆形拳蟹', '豹鳎', '金斑黑花金龟', '金球', '银目天蚕蛾', '锯角雪萤', '长矛龙虾', '雪丽旗', '雪人鼠妇', '霸王叶春蜓', '青山蜗牛', '青带凤蝶', '青点鹦嘴鱼', '青竹鱼', '鹿斑浅黄锦鲤', '黄身海猪鱼', '黄金', '黑丽翅靖', '黑珍珠', '黑鱼']
WHITE += ['碎贝壳', '珊瑚枝', '升天剑凤蝶', '多宝鱼', '大黑鳃金龟', '女神鸟尾蛤', '寄居蟹', '尊麻蝶', '小黄鱼', '弓纹刺盖鱼', '弧丽金龟', '彩虹鲷', '心乌蛤', '报喜斑粉蝶', '掌头海葵', '收获蚁', '暗纹东方', '桃红颈天牛', '梭子蟹', '正直爱洁蟹', '波纹龙虾', '海燕海星', '海菠萝', '海角蜜蜂', '淡红墨头鱼', '淡黑镊丽鱼', '猩红蜻蜓', '猴灰蝶', '珠贝', '疙瘩拳蟹', '白对虾', '白金龟', '皮皮虾', '盘鲍', '直升机豆娘', '竹蛏', '绿罗花金龟', '网丝蝶', '美味优游蟹', '肥角锹甲', '胜利黎明蟹', '花园葱蜗牛', '茴香凤蝶', '草莓蟹', '萤火虫', '蓝刀鱼', '虎头蜂', '虎斑蝶', '虎纹对虾', '蚕蛾', '蛇仔鱼', '蝗螂', '角扳机', '金翅雀鲷', '银鱼', '长喙天蛾', '雪虫', '青蟹', '青鱼', '香鱼', '鹤顶粉蝶', '黄蜻', '黑蜂']

PURPLE.append('赤魟')   # 2026-12-28：GameNavi 海鱼 Rare·3；之前表里漏了，记成 ?
PURPLE.append('气步甲')  # 2026-12-30：GameNavi 虫·地面甲虫 Rare·3（紫色），旧表误放 gold

for _t, _names in (("gold", GOLD), ("purple", PURPLE), ("white", WHITE)):
    for _n in _names:
        NAME2TIER.setdefault(_n, _t)
