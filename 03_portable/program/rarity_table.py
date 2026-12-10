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


def tier_of(name):
    """按名字查品质。名字里带数量/后缀时做包含匹配。"""
    if not name:
        return 'unknown'
    n = name.strip()
    if n in NAME2TIER:
        return NAME2TIER[n]
    for key, tier in NAME2TIER.items():
        if key and key in n:
            return tier
    return 'unknown'


def colorref(tier):
    return COLORREF.get(tier, COLORREF['unknown'])


def label(tier):
    return LABEL.get(tier, '?')
